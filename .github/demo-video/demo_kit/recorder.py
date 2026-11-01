"""Records a Chromium page through the DevTools screencast API on a pausable timeline."""

from __future__ import annotations

import asyncio
import base64
import time
from pathlib import Path

from playwright.async_api import CDPSession


class ScreencastRecorder:
    """Captures compositor frames with timestamps.

    Paused intervals (page loads, long waits for a backend) are cut out of the timeline, so frames, scene timing
    and narration placement all share one clock: :meth:`now`.
    """

    def __init__(self, cdp: CDPSession, frames_dir: Path, size: tuple[int, int], quality: int = 90):
        self.cdp = cdp
        self.frames_dir = frames_dir
        self.width, self.height = size
        self.quality = quality
        self.frames: list[tuple[Path, float]] = []
        self.cuts: list[tuple[float, float]] = []  # (timeline position, seconds removed)
        self._latest: bytes | None = None
        self._fresh: asyncio.Future | None = None
        self._paused = True
        self._stopped = False
        self._t0 = 0.0
        self._pause_started = 0.0
        self._paused_total = 0.0
        self._acks: set[asyncio.Task] = set()

    @property
    def paused(self) -> bool:
        return self._paused

    def now(self) -> float:
        ref = self._pause_started if self._paused else time.perf_counter()
        return max(0.0, ref - self._t0 - self._paused_total)

    async def wait_until(self, t: float) -> None:
        while True:
            remaining = t - self.now()
            if remaining <= 0:
                return
            await asyncio.sleep(min(remaining, 0.05))

    async def start(self) -> None:
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        for old in self.frames_dir.glob("*.jpg"):
            old.unlink()
        self.cdp.on("Page.screencastFrame", self._on_frame)
        self._t0 = self._pause_started = time.perf_counter()
        await self.resume()

    def pause(self) -> None:
        if not self._paused:
            self._pause_started = time.perf_counter()
            self._paused = True

    async def resume(self, max_wait: float = 3.0) -> float:
        """Restarts the cast and waits for a fresh frame so the cut lands on the current page state.

        Returns the number of seconds that were cut.
        """
        if not self._paused:
            return 0.0
        self._fresh = asyncio.get_running_loop().create_future()
        try:
            await self.cdp.send("Page.stopScreencast")
        except Exception:  # noqa: S110 - the cast may not be running
            pass
        await self.cdp.send(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": self.quality,
                "maxWidth": self.width,
                "maxHeight": self.height,
                "everyNthFrame": 1,
            },
        )
        try:
            await asyncio.wait_for(asyncio.shield(self._fresh), max_wait)
        except TimeoutError:
            pass
        removed = time.perf_counter() - self._pause_started
        self._paused_total += removed
        self._paused = False
        position = self.now()
        if self.frames:
            self.cuts.append((position, removed))
        if self._latest is not None:
            self._write(self._latest, position)
        return removed

    async def stop(self) -> float:
        end = self.now()
        self._stopped = True
        try:
            await self.cdp.send("Page.stopScreencast")
        except Exception:  # noqa: S110 - the page may already be closed
            pass
        return end

    def _on_frame(self, params: dict) -> None:
        task = asyncio.ensure_future(self._ack(params["sessionId"]))
        self._acks.add(task)
        task.add_done_callback(self._acks.discard)
        if self._stopped:
            return
        self._latest = base64.b64decode(params["data"])
        if self._fresh is not None and not self._fresh.done():
            self._fresh.set_result(None)
        if not self._paused:
            self._write(self._latest, self.now())

    async def _ack(self, session_id: int) -> None:
        try:
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:  # noqa: S110 - acks after a navigation or close are irrelevant
            pass

    def _write(self, data: bytes, t: float) -> None:
        if self.frames and t - self.frames[-1][1] < 0.004:
            self.frames[-1][0].write_bytes(data)
            return
        path = self.frames_dir / f"{len(self.frames):06d}.jpg"
        path.write_bytes(data)
        self.frames.append((path, t))
