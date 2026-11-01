"""Narrated-scene orchestration: narration on the recorder's timeline, captions, cursor, highlights and cuts."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Union

from playwright.async_api import Locator, Page

from .narration import Clip, Line
from .recorder import ScreencastRecorder

Target = Union[Locator, tuple[float, float]]  # noqa: UP007 - runtime alias
Condition = Union[str, Locator, Callable[[], Awaitable[object]]]  # noqa: UP007 - runtime alias


class Director:
    """Drives the page while narration lines play on the recorder's timeline.

    * :meth:`scene` schedules narration lines back to back; actions inside the ``async with`` block run while the
      lines play, and leaving the block waits until the narration has finished.
    * :meth:`wait_for` waits for the app (a backend run, a model call). Waiting that is not covered by narration is
      cut from the video after ``cut_after`` seconds, and a "time skipped" badge marks the cut.
    """

    def __init__(
        self,
        page: Page,
        recorder: ScreencastRecorder,
        clips: dict[Line, Clip],
        captions: bool = True,
        lead: float = 0.25,
        gap: float = 0.4,
        tail: float = 0.5,
    ):
        self.page = page
        self.rec = recorder
        self.clips = clips
        self.captions = captions
        self.lead, self.gap, self.tail = lead, gap, tail
        self.placements: list[tuple[Path, float]] = []
        self.cues: list[tuple[float, float, str]] = []
        self.chapters: list[tuple[float, str]] = []
        self.skips: list[tuple[float, float, str]] = []
        self.narration_end = 0.0
        self.cursor = (-200.0, -200.0)
        self._caption = ""
        self._chapter = ""
        self._band = 0

    # -- page helpers --------------------------------------------------------------------------------------------
    async def js(self, expression: str, arg=None):
        try:
            return await self.page.evaluate(expression, arg)
        except Exception as exc:
            # A navigation in flight destroys the context; the overlay state is restored by cut().
            if "context was destroyed" in str(exc) or "navigat" in str(exc):
                return None
            raise

    async def restore_overlay(self) -> None:
        await self.js(
            "([x, y, band, chapter, caption]) => { const d = window.__demo; d.mount(); d.setBand(band);"
            " d.chapter(chapter); d.caption(caption); d.setCursor(x, y); }",
            [*self.cursor, self._band, self._chapter, self._caption],
        )

    async def set_band(self, px: int) -> None:
        """Reserves a caption band of ``px`` CSS pixels at the bottom of the viewport."""
        self._band = px
        await self.js("px => window.__demo.setBand(px)", px)

    async def chapter(self, title: str, label: str | None = None) -> None:
        """Starts a chapter: recorded for the chapter list and shown as ``label`` (default: title) in the band."""
        self.chapters.append((self.rec.now(), title))
        self._chapter = label if label is not None else title
        await self.js("t => window.__demo.chapter(t)", self._chapter)

    async def set_caption(self, text: str) -> None:
        self._caption = text if self.captions else ""
        await self.js("t => window.__demo && window.__demo.caption(t)", self._caption)

    async def badge(self, text: str, seconds: float = 2.0) -> None:
        await self.js("([t, ms]) => window.__demo.badge(t, ms)", [text, int(seconds * 1000)])

    async def _point(self, target: Target, at: tuple[float, float]) -> tuple[float, float]:
        if isinstance(target, tuple):
            return target
        box = await target.bounding_box()
        if box is None:
            raise RuntimeError(f"Element is not visible: {target}")
        return box["x"] + box["width"] * at[0], box["y"] + box["height"] * at[1]

    async def move(self, target: Target, duration: float = 0.7, at: tuple[float, float] = (0.5, 0.5)) -> None:
        x, y = await self._point(target, at)
        await self.js("([x, y, ms]) => window.__demo.moveCursor(x, y, ms)", [x, y, int(duration * 1000)])
        await self.page.mouse.move(x, y)
        self.cursor = (x, y)

    async def press(self, settle: float = 0.3) -> None:
        """Clicks at the current cursor position with a visible ripple."""
        await self.js("() => window.__demo.ripple()")
        await asyncio.sleep(0.12)
        await self.page.mouse.down()
        await asyncio.sleep(0.06)
        await self.page.mouse.up()
        await asyncio.sleep(settle)

    async def click(
        self,
        target: Target,
        duration: float = 0.7,
        at: tuple[float, float] = (0.5, 0.5),
        settle: float = 0.3,
        scroll: bool = True,
    ) -> None:
        if scroll and not isinstance(target, tuple):
            await self.scroll_into_view(target, block="nearest", duration=0.5)
        await self.move(target, duration, at)
        await self.press(settle)

    async def type(self, text: str, delay: float = 0.045) -> None:
        await self.page.keyboard.type(text, delay=delay * 1000)

    async def hide_cursor(self, hidden: bool = True) -> None:
        await self.js("h => window.__demo.hideCursor(h)", hidden)

    async def highlight(self, target: Locator, label: str | None = None, **opts) -> int:
        """Draws a box around ``target`` (follows it while it moves). Options: pad, dim, color, labelPos, group."""
        return await target.evaluate("(el, o) => window.__demo.highlight(el, o)", {"label": label, **opts})

    async def clear(self, group: str | None = None) -> None:
        await self.js("g => window.__demo.clear(g)", group)

    async def scroll_into_view(
        self, target: Locator, block: str = "center", duration: float = 0.9, offset: int = 12
    ) -> None:
        """Smoothly scrolls the nearest scrollable container of ``target`` (start, center, end or nearest)."""
        await target.evaluate(
            "(el, [b, ms, off]) => window.__demo.scrollIntoView(el, b, ms, off)", [block, int(duration * 1000), offset]
        )

    async def show_card(self, html: str, fade: float = 0.8, cls: str = "") -> None:
        await self.js("([h, ms, c]) => window.__demo.showCard(h, ms, c)", [html, int(fade * 1000), cls])

    async def hide_cards(self, fade: float = 0.8) -> None:
        await self.js("ms => window.__demo.hideCards(ms)", int(fade * 1000))

    async def zoom_card(self, scale: float, ox: float = 50, oy: float = 50, duration: float = 6.0) -> None:
        await self.js("([s, x, y, ms]) => window.__demo.zoomCard(s, x, y, ms)", [scale, ox, oy, int(duration * 1000)])

    # -- timeline ------------------------------------------------------------------------------------------------
    def scene(self, lines: list[Line]) -> Scene:
        return Scene(self, [self.clips[ln] for ln in lines])

    async def say(self, lines: list[Line]) -> None:
        async with self.scene(lines):
            pass

    async def hold(self, seconds: float) -> None:
        """Lets ``seconds`` of recorded time pass."""
        await self.rec.wait_until(self.rec.now() + seconds)

    async def cut(self, action: Callable[[], Awaitable[object]], settle: float = 0.8) -> None:
        """Pauses the recording while ``action`` runs (for example a page load) and resumes on the new state."""
        self.rec.pause()
        try:
            await action()
            await asyncio.sleep(settle)
            await self.restore_overlay()
        finally:
            await self.rec.resume()

    async def wait_for(
        self,
        condition: Condition,
        max_wait: float = 300.0,
        cut_after: float = 1.0,
        note: str = "",
        badge_min: float = 3.0,
    ) -> float:
        """Waits until ``condition`` holds; idle time beyond ``cut_after`` seconds after the narration is cut.

        ``condition`` is a JavaScript expression, a Locator (waits until visible) or an async callable.
        Returns the number of real seconds that were cut.
        """
        check = self._condition(condition)
        deadline = time.monotonic() + max_wait
        cut_started: float | None = None
        while True:
            if await check():
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"Timed out after {max_wait:.0f} s waiting for {note or condition}")
            idle_since = max(self.narration_end, 0.0)
            if cut_started is None and not self.rec.paused and self.rec.now() >= idle_since + cut_after:
                self.rec.pause()
                cut_started = time.monotonic()
            await asyncio.sleep(0.25)
        removed = 0.0
        if cut_started is not None:
            await asyncio.sleep(0.4)  # let the page paint the new state before the cut lands
            await self.restore_overlay()
            removed = await self.rec.resume()
            self.skips.append((self.rec.now(), removed, note))
            if removed >= badge_min:
                await self.badge(f"\u23e9  {removed:.0f} s later")
        return removed

    def _condition(self, condition: Condition) -> Callable[[], Awaitable[bool]]:
        if isinstance(condition, str):

            async def js_check() -> bool:
                try:
                    return bool(await self.page.evaluate(condition))
                except Exception:  # noqa: BLE001 - transient while the page updates
                    return False

            return js_check
        if isinstance(condition, Locator):

            async def visible() -> bool:
                try:
                    return await condition.count() > 0 and await condition.first.is_visible()
                except Exception:  # noqa: BLE001
                    return False

            return visible

        async def call() -> bool:
            return bool(await condition())

        return call


class Scene:
    """Schedules a scene's narration lines and captions; exiting waits for the narration to finish."""

    def __init__(self, director: Director, clips: list[Clip]):
        self.d = director
        self.clips = clips
        self.starts: list[float] = []
        self.end = 0.0
        self._task: asyncio.Task | None = None

    async def __aenter__(self) -> Scene:
        d = self.d
        t = max(d.rec.now() + d.lead, d.narration_end + d.gap)
        for clip in self.clips:
            self.starts.append(t)
            d.placements.append((clip.wav, t))
            t += clip.duration + d.gap
        self.end = t - d.gap if self.clips else d.rec.now()
        d.narration_end = max(d.narration_end, self.end)
        for i, clip in enumerate(self.clips):
            cue_end = self.starts[i + 1] if i + 1 < len(self.clips) else self.end + 0.3
            d.cues.append((self.starts[i], cue_end, clip.line.caption))
        self._task = asyncio.create_task(self._run_captions())
        return self

    async def _run_captions(self) -> None:
        for clip, start in zip(self.clips, self.starts, strict=True):
            await self.d.rec.wait_until(start)
            await self.d.set_caption(clip.line.caption)
        await self.d.rec.wait_until(self.end + 0.3)
        await self.d.set_caption("")

    async def at(self, i: int, offset: float = 0.0) -> None:
        """Waits until line ``i`` starts (plus ``offset`` seconds)."""
        await self.d.rec.wait_until(self.starts[i] + offset)

    async def after(self, i: int, offset: float = 0.0) -> None:
        """Waits until line ``i`` has finished (plus ``offset`` seconds)."""
        await self.d.rec.wait_until(self.starts[i] + self.clips[i].duration + offset)

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            await self.d.rec.wait_until(self.end + self.d.tail)
            if self._task:
                await self._task
        elif self._task:
            self._task.cancel()
        return False
