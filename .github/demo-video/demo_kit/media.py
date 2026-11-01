"""ffmpeg helpers: frames to H.264, the narration track, the final mux, SRT captions and QA images."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import wave
from array import array
from pathlib import Path

from .narration import SAMPLE_RATE


def find_ffmpeg(kit_root: Path) -> tuple[str, str]:
    """ffmpeg/ffprobe from tools/ffmpeg (setup.ps1) or PATH."""
    local = kit_root / "tools" / "ffmpeg" / "bin"
    candidates = [(local / "ffmpeg.exe", local / "ffprobe.exe"), (local / "ffmpeg", local / "ffprobe")]
    for ffmpeg, ffprobe in candidates:
        if ffmpeg.exists() and ffprobe.exists():
            return str(ffmpeg), str(ffprobe)
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ffmpeg and ffprobe:
        return ffmpeg, ffprobe
    raise FileNotFoundError("ffmpeg not found. Run .github/demo-video/setup.ps1 or put ffmpeg and ffprobe on PATH.")


def _run(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-4000:]}")
    return proc.stderr


def encode_frames(
    ffmpeg: str,
    frames: list[tuple[Path, float]],
    end_time: float,
    out: Path,
    size: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    crf: int = 18,
) -> None:
    """Turns timestamped screencast frames into a constant-frame-rate H.264 video."""
    if not frames:
        raise ValueError("No frames were captured")
    lines = ["ffconcat version 1.0"]
    for i, (path, t) in enumerate(frames):
        start = 0.0 if i == 0 else t
        nxt = frames[i + 1][1] if i + 1 < len(frames) else end_time
        lines += [f"file '{path.resolve().as_posix()}'", f"duration {max(nxt - start, 0.001):.6f}"]
    lines.append(f"file '{frames[-1][0].resolve().as_posix()}'")
    concat = out.with_suffix(".ffconcat")
    concat.write_text("\n".join(lines) + "\n", encoding="utf-8")
    w, h = size
    _run(
        [
            ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat),
            "-vf", f"scale={w}:{h}:flags=lanczos,fps={fps},format=yuv420p",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-tune", "stillimage",
            "-movflags", "+faststart", "-an", str(out),
        ]
    )  # fmt: skip


def build_narration(placements: list[tuple[Path, float]], total: float, out: Path) -> list[str]:
    """Places each clip at its timeline position on a silent 48 kHz mono track. Returns overlap warnings."""
    n = int(math.ceil(total * SAMPLE_RATE))
    buf = array("h", bytes(2 * n))
    warnings: list[str] = []
    last_end = 0
    for wav_path, t in sorted(placements, key=lambda p: p[1]):
        with wave.open(str(wav_path)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, 1, 2):
                raise ValueError(f"Unexpected WAV format: {wav_path}")
            data = array("h")
            data.frombytes(w.readframes(w.getnframes()))
        start = int(round(t * SAMPLE_RATE))
        if start < last_end:
            warnings.append(f"narration overlap of {(last_end - start) / SAMPLE_RATE:.2f} s at {t:.2f} s")
        end = min(n, start + len(data))
        if end > start:
            buf[start:end] = data[: end - start]
        last_end = max(last_end, end)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(buf.tobytes())
    return warnings


def mux(ffmpeg: str, video: Path, narration: Path, out: Path, target_lufs: float = -16.0) -> dict:
    """Two-pass loudness normalisation of the narration, then mux with the video (AAC 192k)."""
    log = _run(
        [
            ffmpeg, "-hide_banner", "-i", str(narration),
            "-af", f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-",
        ]
    )  # fmt: skip
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", log, re.S)
    stats = json.loads(m.group(0)) if m else {}
    af = f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11"
    if stats:
        af += (
            f":measured_I={stats['input_i']}:measured_TP={stats['input_tp']}:measured_LRA={stats['input_lra']}"
            f":measured_thresh={stats['input_thresh']}:offset={stats['target_offset']}:linear=true"
        )
    _run(
        [
            ffmpeg, "-y", "-v", "error", "-i", str(video), "-i", str(narration),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
            "-af", f"{af},aresample={SAMPLE_RATE}", "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
            "-shortest", "-movflags", "+faststart", str(out),
        ]
    )  # fmt: skip
    return stats


def write_srt(cues: list[tuple[float, float, str]], path: Path) -> None:
    def ts(t: float) -> str:
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"

    blocks = [f"{i}\n{ts(a)} --> {ts(b)}\n{text}\n" for i, (a, b, text) in enumerate(cues, 1)]
    path.write_text("\n".join(blocks), encoding="utf-8")


def probe(ffprobe: str, path: Path) -> dict:
    out = subprocess.run(
        [
            ffprobe, "-v", "error", "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return json.loads(out.stdout)


def contact_sheet(
    ffmpeg: str, ffprobe: str, video: Path, out: Path, every: float = 15.0, columns: int = 4, width: int = 480
) -> None:
    """One thumbnail every ``every`` seconds, tiled into a single JPEG for a quick visual check."""
    duration = float(probe(ffprobe, video)["format"]["duration"])
    count = max(1, int(duration // every) + 1)
    rows = math.ceil(count / columns)
    _run(
        [
            ffmpeg, "-y", "-v", "error", "-i", str(video),
            "-vf", f"fps=1/{every},scale={width}:-2,tile={columns}x{rows}:padding=4:margin=4",
            "-frames:v", "1", "-q:v", "3", str(out),
        ]
    )  # fmt: skip


def still(ffmpeg: str, video: Path, at: float, out: Path) -> None:
    """Extracts the frame at ``at`` seconds as a full-size PNG."""
    _run([ffmpeg, "-y", "-v", "error", "-ss", f"{at:.3f}", "-i", str(video), "-frames:v", "1", str(out)])
