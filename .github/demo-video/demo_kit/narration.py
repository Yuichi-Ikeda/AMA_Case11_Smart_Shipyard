"""Narration audio: neural text-to-speech with caching.

Engines:
    edge   Microsoft Edge neural voices through the ``edge-tts`` package (default, no Azure resource needed).
    azure  Azure AI Speech REST API: AZURE_SPEECH_KEY + AZURE_SPEECH_REGION (or AZURE_SPEECH_ENDPOINT), or a
           pre-acquired AZURE_SPEECH_TOKEN (Authorization: Bearer). Same voice names, e.g. en-US-AndrewNeural.
    sapi   Windows desktop voices (System.Speech), offline. Also the fallback when ``edge`` fails.

Every clip is normalised to 48 kHz mono PCM with leading and trailing silence trimmed, so pauses are controlled
by the scene timing, and cached by engine, voice, rate and text.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import subprocess
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

SAMPLE_RATE = 48000
_ALT = re.compile(r"\[([^\[\]|]*)\|([^\[\]]*)\]")


@dataclass(frozen=True)
class Line:
    caption: str
    speech: str


def line(text: str) -> Line:
    """Builds a narration line. ``[shown|spoken]`` lets the caption and the speech differ, e.g. ``[CO-117|C O 117]``."""
    return Line(_ALT.sub(r"\1", text).strip(), _ALT.sub(r"\2", text).strip())


@dataclass(frozen=True)
class Clip:
    line: Line
    wav: Path
    duration: float


def wav_duration(path: Path) -> float:
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


class Narrator:
    def __init__(
        self,
        cache_dir: Path,
        ffmpeg: str,
        engine: str = "edge",
        voice: str = "en-US-AndrewNeural",
        rate: str = "+0%",
        sapi_voice: str = "Microsoft David Desktop",
        allow_fallback: bool = True,
    ):
        if engine not in {"edge", "azure", "sapi"}:
            raise ValueError(f"Unknown TTS engine: {engine}")
        self.cache_dir = cache_dir
        self.ffmpeg = ffmpeg
        self.engine = engine
        self.voice = voice
        self.rate = rate
        self.sapi_voice = sapi_voice
        self.allow_fallback = allow_fallback
        self.engines_used: set[str] = set()

    async def synthesize(self, lines: list[Line], concurrency: int = 4) -> dict[Line, Clip]:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        sem = asyncio.Semaphore(concurrency)

        async def one(ln: Line) -> Clip:
            async with sem:
                return await self._clip(ln)

        clips = await asyncio.gather(*(one(ln) for ln in dict.fromkeys(lines)))
        return {c.line: c for c in clips}

    def _path(self, engine: str, voice: str, text: str) -> Path:
        key = hashlib.sha256(f"{engine}|{voice}|{self.rate}|{text}".encode()).hexdigest()[:16]
        return self.cache_dir / f"{engine}-{key}.wav"

    async def _clip(self, ln: Line) -> Clip:
        if self.engine == "sapi":
            return await self._sapi_clip(ln)
        wav = self._path(self.engine, self.voice, ln.speech)
        if not wav.exists():
            raw = wav.with_suffix(".mp3" if self.engine == "edge" else ".raw.wav")
            try:
                if self.engine == "edge":
                    await self._edge(ln.speech, raw)
                else:
                    await asyncio.to_thread(self._azure, ln.speech, raw)
            except Exception as exc:
                if not (self.allow_fallback and self.engine == "edge"):
                    raise
                print(f"  ! edge-tts failed ({exc!r}); falling back to the Windows voice '{self.sapi_voice}'")
                return await self._sapi_clip(ln)
            await asyncio.to_thread(self._normalize, raw, wav)
            raw.unlink(missing_ok=True)
        self.engines_used.add(f"{self.engine}:{self.voice}")
        return Clip(ln, wav, wav_duration(wav))

    async def _edge(self, text: str, mp3: Path, attempts: int = 3) -> None:
        import edge_tts

        for attempt in range(1, attempts + 1):
            try:
                await edge_tts.Communicate(text, self.voice, rate=self.rate).save(str(mp3))
                if (await asyncio.to_thread(mp3.stat)).st_size > 0:
                    return
            except Exception:
                if attempt == attempts:
                    raise
            await asyncio.sleep(1.5 * attempt)
        raise RuntimeError("edge-tts returned no audio")

    def _azure(self, text: str, out: Path) -> None:
        key = os.environ.get("AZURE_SPEECH_KEY")
        token = os.environ.get("AZURE_SPEECH_TOKEN")
        endpoint = os.environ.get("AZURE_SPEECH_ENDPOINT")
        region = os.environ.get("AZURE_SPEECH_REGION")
        if not endpoint:
            if not region:
                raise RuntimeError("Set AZURE_SPEECH_REGION or AZURE_SPEECH_ENDPOINT for the azure TTS engine.")
            endpoint = f"https://{region}.tts.speech.microsoft.com"
        if not (key or token):
            raise RuntimeError("Set AZURE_SPEECH_KEY or AZURE_SPEECH_TOKEN for the azure TTS engine.")
        lang = "-".join(self.voice.split("-")[:2])
        ssml = (
            f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{lang}'>"
            f"<voice name='{self.voice}'><prosody rate='{self.rate}'>{escape(text)}</prosody></voice></speak>"
        )
        headers = {
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "riff-48khz-16bit-mono-pcm",
            "User-Agent": "shipyard-demo-video",
        }
        if key:
            headers["Ocp-Apim-Subscription-Key"] = key
        else:
            headers["Authorization"] = f"Bearer {token}"
        url = endpoint.rstrip("/") + "/cognitiveservices/v1"
        if not url.startswith("https://"):
            raise RuntimeError(f"The Azure AI Speech endpoint must use https: {url}")
        request = urllib.request.Request(url, data=ssml.encode("utf-8"), headers=headers, method="POST")  # noqa: S310
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 - https only, checked above
            out.write_bytes(response.read())

    async def _sapi_clip(self, ln: Line) -> Clip:
        wav = self._path("sapi", self.sapi_voice, ln.speech)
        if not wav.exists():
            raw = wav.with_suffix(".raw.wav")
            await asyncio.to_thread(self._sapi, ln.speech, raw)
            await asyncio.to_thread(self._normalize, raw, wav)
            raw.unlink(missing_ok=True)
        self.engines_used.add(f"sapi:{self.sapi_voice}")
        return Clip(ln, wav, wav_duration(wav))

    def _sapi(self, text: str, out: Path) -> None:
        txt = out.with_suffix(".txt")
        txt.write_text(text, encoding="utf-8")
        voice = self.sapi_voice.replace("'", "''")
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"try {{ $s.SelectVoice('{voice}') }} catch {{ }}; "
            f"$s.SetOutputToWaveFile('{out}'); "
            f"$s.Speak((Get-Content -Raw -Encoding UTF8 '{txt}')); $s.Dispose()"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], check=True, capture_output=True
        )
        txt.unlink(missing_ok=True)

    def _normalize(self, src: Path, dst: Path) -> None:
        """48 kHz mono PCM; leading and trailing silence trimmed."""
        trim = "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.03"
        subprocess.run(
            [
                self.ffmpeg, "-y", "-v", "error", "-i", str(src),
                "-af", f"{trim},areverse,{trim},areverse",
                "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(dst),
            ],
            check=True,
        )  # fmt: skip
