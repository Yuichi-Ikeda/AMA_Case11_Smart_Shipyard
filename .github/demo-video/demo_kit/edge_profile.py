"""Automation profiles seeded from an installed Microsoft Edge profile.

Chromium refuses remote debugging on the default user data directory, and a running Edge locks its profile. The
kit therefore records with a separate, persistent *automation profile* that is seeded from an existing Edge profile
(for example ``FY27-Azure``). Seeding copies only the files that carry the profile's identity (``Local State``,
``Preferences``, ``Secure Preferences``), plus the cookie store when Edge is closed. The account of the profile is
then pre-selected on the Microsoft Entra ID pages; if Entra still asks for a credential (for example a passkey with
Windows Hello), a person completes it once in the ``login`` window and later recordings reuse that session.

Passwords, history, caches and extensions are never copied. Automation profiles live outside the repository in
``%LOCALAPPDATA%\\demo-video-kit\\profiles`` (override with ``DEMO_VIDEO_PROFILES``); delete the folder to sign out.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

IDENTITY_FILES = ("Preferences", "Secure Preferences")
# Copied only when readable: a running Edge holds an exclusive lock on its cookie store.
COOKIE_FILES = ("Network/Cookies", "Network/Cookies-journal")


def edge_user_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "User Data"


def profiles_root() -> Path:
    custom = os.environ.get("DEMO_VIDEO_PROFILES")
    if custom:
        return Path(custom)
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "demo-video-kit" / "profiles"


@dataclass(frozen=True)
class EdgeProfile:
    directory: str
    name: str
    user_name: str
    user_data: Path

    @property
    def path(self) -> Path:
        return self.user_data / self.directory


def list_profiles(user_data: Path | None = None) -> list[EdgeProfile]:
    root = user_data or edge_user_data()
    try:
        state = json.loads((root / "Local State").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FileNotFoundError(f"No Microsoft Edge profiles found in {root}") from exc
    cache = state.get("profile", {}).get("info_cache", {})
    return [
        EdgeProfile(directory, info.get("name", directory), info.get("user_name", ""), root)
        for directory, info in sorted(cache.items())
    ]


def find_profile(key: str, user_data: Path | None = None) -> EdgeProfile:
    """Finds a profile by display name (``FY27-Azure``), directory (``Profile 1``) or account e-mail."""
    profiles = list_profiles(user_data)
    wanted = key.strip().casefold()
    for profile in profiles:
        if wanted in {profile.name.casefold(), profile.directory.casefold(), profile.user_name.casefold()}:
            return profile
    names = ", ".join(f"{p.name!r} ({p.directory}, {p.user_name or 'no account'})" for p in profiles)
    raise LookupError(f"No Microsoft Edge profile matches {key!r}. Profiles: {names}")


@dataclass(frozen=True)
class AutomationProfile:
    """A persistent user data directory for Playwright plus the profile directory inside it."""

    user_data: Path
    directory: str
    account: str

    @property
    def meta_file(self) -> Path:
        return self.user_data / "demo-video-kit.json"

    def exists(self) -> bool:
        return (self.user_data / self.directory).is_dir()


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "default"


def automation_profile(label: str, root: Path | None = None) -> AutomationProfile:
    """The automation profile stored under ``label``; its metadata says which profile directory and account it has."""
    user_data = (root or profiles_root()) / slug(label)
    try:
        meta = json.loads((user_data / "demo-video-kit.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    return AutomationProfile(user_data, meta.get("directory", "Default"), meta.get("account", ""))


def seed(
    source: EdgeProfile, label: str | None = None, root: Path | None = None
) -> tuple[AutomationProfile, list[str]]:
    """Creates or refreshes an automation profile from ``source``. Returns it and the files that were skipped."""
    user_data = (root or profiles_root()) / slug(label or source.name)
    target = AutomationProfile(user_data, source.directory, source.user_name)
    profile_dir = target.user_data / source.directory
    profile_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source.user_data / "Local State", target.user_data / "Local State")
    for name in IDENTITY_FILES:
        shutil.copy2(source.path / name, profile_dir / name)
    skipped: list[str] = []
    for name in COOKIE_FILES:
        origin = source.path / name
        if not origin.exists():
            continue
        destination = profile_dir / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(origin, destination)
        except OSError:
            skipped.append(name)
    target.meta_file.write_text(
        json.dumps({"source": source.name, "directory": source.directory, "account": source.user_name}, indent=2),
        encoding="utf-8",
    )
    return target, skipped
