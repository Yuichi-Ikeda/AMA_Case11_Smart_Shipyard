"""Browser session: Microsoft Edge with a persistent profile, a fixed 16:9 viewport and Microsoft Entra ID sign-in."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import BrowserContext, CDPSession, Page, Playwright

OVERLAY_JS = Path(__file__).with_name("overlay.js")
ENTRA_HOST = re.compile(r"^https://login\.(microsoftonline\.com|microsoft\.com|live\.com)/")


@dataclass(frozen=True)
class Screen:
    """CSS viewport and device scale factor; frames are ``width*scale`` x ``height*scale`` pixels."""

    width: int = 1600
    height: int = 900
    scale: float = 1.2

    @property
    def frame_size(self) -> tuple[int, int]:
        return round(self.width * self.scale), round(self.height * self.scale)


async def launch(
    pw: Playwright,
    user_data_dir: Path,
    screen: Screen,
    profile_directory: str | None = None,
    headed: bool = False,
    channel: str = "msedge",
    locale: str = "en-US",
    timezone_id: str = "Asia/Tokyo",
    overlay: bool = True,
    css: str = "",
) -> tuple[BrowserContext, Page, CDPSession]:
    """Launches Edge with a persistent user data directory, so sign-in sessions survive between runs.

    A native device scale factor (instead of viewport emulation) makes the screencast deliver full-resolution
    frames, e.g. 1920x1080 pixels for a 1600x900 CSS viewport at scale 1.2. ``css`` is added to every page, for
    example to keep the app above the caption band: ``.app { height: calc(100vh - var(--demo-band, 0px)) }``.
    """
    await asyncio.to_thread(user_data_dir.mkdir, parents=True, exist_ok=True)
    args = [
        f"--force-device-scale-factor={screen.scale}",
        f"--window-size={screen.width + 40},{screen.height + 160}",
        f"--lang={locale}",
        "--hide-scrollbars",
        "--mute-audio",
        "--disable-features=Translate",
    ]
    if profile_directory:
        args.append(f"--profile-directory={profile_directory}")
    ctx = await pw.chromium.launch_persistent_context(
        str(user_data_dir),
        channel=channel,
        headless=not headed,
        no_viewport=True,
        locale=locale,
        timezone_id=timezone_id,
        # Apps often send a strict Content-Security-Policy that blocks the overlay's inline styles.
        bypass_csp=True,
        args=args,
    )
    if overlay:
        await ctx.add_init_script(path=str(OVERLAY_JS))
    if css:
        await ctx.add_init_script(script=_STYLE_SCRIPT % json.dumps(css))
    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
    for extra in ctx.pages[1:]:
        await extra.close()
    cdp = await attach(page, screen)
    return ctx, page, cdp


async def attach(page: Page, screen: Screen) -> CDPSession:
    """Opens a CDP session for ``page`` (screencast) and pins its viewport to ``screen``."""
    cdp = await page.context.new_cdp_session(page)
    # deviceScaleFactor 0 keeps the native scale factor; the override lives as long as this CDP session.
    await cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": screen.width, "height": screen.height, "deviceScaleFactor": 0, "mobile": False},
    )
    return cdp


_STYLE_SCRIPT = """(() => {
  if (window.top !== window) return;
  const add = () => {
    if (document.getElementById("demo-page-style")) return;
    const style = document.createElement("style");
    style.id = "demo-page-style";
    style.textContent = %s;
    (document.head || document.documentElement).appendChild(style);
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", add, { once: true });
  else add();
})();"""


class SignInRequired(RuntimeError):
    """The automation profile has no usable session: run the login command and complete the sign-in once."""


# Entra pages that wait for a person (password, passkey / Windows Hello, MFA, e-mail entry).
_PERSON_PATTERNS = re.compile(
    r"Enter password|Face, fingerprint, PIN or security key|Approve sign in request|Verify your identity|"
    r"Enter code|Email, phone, or Skype|More information required",
    re.I,
)


@dataclass
class EntraSignIn:
    """Signs in to a single-page app that uses MSAL.js redirects (``loginRedirect``).

    ``is_ready`` resolves to True once the app shows its signed-in UI, ``needs_sign_in`` to True while it shows
    its own sign-in button, and ``start_sign_in`` presses that button. On the Microsoft Entra ID pages the
    ``account`` tile is picked automatically and "Stay signed in?" is answered with Yes, so the session persists
    in the automation profile.
    """

    is_ready: Callable[[Page], Awaitable[bool]]
    needs_sign_in: Callable[[Page], Awaitable[bool]]
    start_sign_in: Callable[[Page], Awaitable[None]]
    account: str = ""

    async def ensure(self, page: Page, url: str, interactive_timeout: float = 0.0, max_wait: float = 90.0) -> None:
        """Opens ``url`` and returns once the app is signed in.

        With ``interactive_timeout`` > 0 a person may complete the Entra pages (passkey, password, MFA) in the
        visible window; otherwise :class:`SignInRequired` is raised as soon as Entra asks for a credential.
        """
        await page.goto(url, wait_until="domcontentloaded")
        await self.complete(page, interactive_timeout, max_wait)

    async def complete(self, page: Page, interactive_timeout: float = 0.0, max_wait: float = 90.0) -> None:
        """Finishes a sign-in that is in progress (or presses the app's sign-in button) on the current page."""
        limit = max(max_wait, interactive_timeout)
        deadline = time.monotonic() + limit
        pressed = picked = kmsi = announced = False
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            try:
                if ENTRA_HOST.match(page.url):
                    if not picked and self.account and await self._pick_account(page):
                        picked = True
                        continue
                    if not kmsi and await self._stay_signed_in(page):
                        kmsi = True
                        continue
                    if await self._needs_person(page):
                        if interactive_timeout <= 0:
                            raise SignInRequired(
                                "Microsoft Entra ID asks for a credential (passkey, password or MFA). Run the login "
                                "command once and complete the sign-in in its window, then record again."
                            )
                        if not announced:
                            print("  Microsoft Entra ID is waiting for you: complete the sign-in in the Edge window.")
                            announced = True
                    continue
                if await self.is_ready(page):
                    return
                if not pressed and await self.needs_sign_in(page):
                    await self.start_sign_in(page)
                    pressed = True
            except SignInRequired:
                raise
            except Exception:  # noqa: BLE001, S112 - a navigation in flight destroys the execution context
                continue
        raise SignInRequired(f"The app did not finish signing in within {limit:.0f} s.")

    async def _pick_account(self, page: Page) -> bool:
        tile = page.locator(f'[data-test-id="{self.account}"]')
        if await tile.count() and await tile.first.is_visible():
            await tile.first.click()
            return True
        return False

    @staticmethod
    async def _stay_signed_in(page: Page) -> bool:
        if not await page.get_by_text("Stay signed in?", exact=False).count():
            return False
        checkbox = page.locator("#KmsiCheckboxField")
        if await checkbox.count() and await checkbox.is_visible() and not await checkbox.is_checked():
            await checkbox.check()
        yes = page.locator("#idSIButton9")
        if not await yes.count():
            yes = page.get_by_role("button", name=re.compile(r"^Yes$", re.I))
        if await yes.count() and await yes.first.is_visible():
            await yes.first.click()
            return True
        return False

    @staticmethod
    async def _needs_person(page: Page) -> bool:
        try:
            text = await page.locator("body").inner_text(timeout=1000)
        except Exception:  # noqa: BLE001 - the page navigated
            return False
        return bool(_PERSON_PATTERNS.search(text))
