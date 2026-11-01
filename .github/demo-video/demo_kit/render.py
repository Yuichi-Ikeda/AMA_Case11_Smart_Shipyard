"""Final assembly: frames + narration placements -> MP4 (H.264/AAC), SRT captions, chapters and QA images."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import media

INTERMEDIATES = ("video.mp4", "video.ffconcat", "narration.wav")


def remove_intermediates(work: Path, frames_dir: Path) -> None:
    """Deletes the screencast frames (about 5 GB for a 7-minute take) and the intermediate video and audio."""
    shutil.rmtree(frames_dir, ignore_errors=True)
    for name in INTERMEDIATES:
        (work / name).unlink(missing_ok=True)


@dataclass
class Timeline:
    frames: list[tuple[Path, float]]
    end: float
    placements: list[tuple[Path, float]]
    cues: list[tuple[float, float, str]]
    chapters: list[tuple[float, str]] = field(default_factory=list)
    skips: list[tuple[float, float, str]] = field(default_factory=list)


def _stamp(t: float) -> str:
    total = int(round(t))
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def render(
    timeline: Timeline,
    out_mp4: Path,
    work: Path,
    ffmpeg: str,
    ffprobe: str,
    size: tuple[int, int],
    fps: int = 30,
    extra: dict | None = None,
) -> dict:
    """Encodes the video, places the narration, muxes, and writes ``.srt``, ``.chapters.txt`` and ``.json`` files."""
    work.mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    video = work / "video.mp4"
    narration = work / "narration.wav"
    print(f"Encoding {len(timeline.frames)} frames ({timeline.end:.1f} s) ...")
    media.encode_frames(ffmpeg, timeline.frames, timeline.end, video, size=size, fps=fps)
    warnings = media.build_narration(timeline.placements, timeline.end, narration)
    print("Mixing the narration ...")
    loudness = media.mux(ffmpeg, video, narration, out_mp4)
    srt = out_mp4.with_suffix(".srt")
    media.write_srt(timeline.cues, srt)
    chapters = out_mp4.with_suffix(".chapters.txt")
    chapters.write_text("".join(f"{_stamp(t)} {title}\n" for t, title in timeline.chapters), encoding="utf-8")
    sheet = out_mp4.with_name(out_mp4.stem + "-contact-sheet.jpg")
    media.contact_sheet(ffmpeg, ffprobe, out_mp4, sheet, every=max(5.0, timeline.end / 24))
    probe = media.probe(ffprobe, out_mp4)
    report = {
        "video": str(out_mp4),
        "captions": str(srt),
        "chapters": str(chapters),
        "contactSheet": str(sheet),
        "durationSeconds": round(float(probe["format"]["duration"]), 2),
        "sizeBytes": int(probe["format"]["size"]),
        "streams": probe.get("streams", []),
        "narrationLines": len(timeline.placements),
        "cutSeconds": round(sum(s for _, s, _ in timeline.skips), 1),
        "cuts": [{"at": round(t, 2), "removedSeconds": round(s, 1), "waitingFor": n} for t, s, n in timeline.skips],
        "chapterList": [{"at": _stamp(t), "title": title} for t, title in timeline.chapters],
        "loudness": loudness,
        "warnings": warnings,
        **(extra or {}),
    }
    out_mp4.with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
