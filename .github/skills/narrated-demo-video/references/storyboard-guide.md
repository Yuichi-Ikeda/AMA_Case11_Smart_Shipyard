# Storyboard guide

A scenario is a Python module in `.github/demo-video/scenarios/` with a `login`, `record` and `script` command
(copy `smart_shipyard.py`). It has four parts.

## 1. Narration (`SCRIPT`)

```python
SCRIPT = {
    "intro": [line("This is the Smart Shipyard control tower: a live demo of agentic production planning on Azure.")],
    "change": [
        line("Change order [CO-117|C O one-seventeen] arrives from the owner."),
        line("The hull turned red: eleven days late, with an exposure of [USD 7.7–15.4 million|seven point seven to fifteen point four million dollars]."),
    ],
}
```

- One idea per line, at most about 220 characters (two caption lines in the band).
- `[shown|spoken]`: the caption shows the left part, the voice reads the right part. Use it for IDs (`H-2601`,
  `CO-117`), acronyms that TTS mispronounces (`A2A`, `MCP`, `OR-Tools`, `SHA-256`) and currency amounts.
- State only facts that are on screen or produced by deterministic code. If the app can show alternative outcomes,
  add a line for each variant and choose at run time from the page (see `screening_prompt_shields` /
  `screening_heuristic` in `smart_shipyard.py`).
- All lines are synthesized before the browser starts; `record` fails early if TTS fails.

## 2. UI model

A class with the app's locators and JavaScript conditions, for example:

```python
AWAITING = "() => { const r = window.shipyard && window.shipyard.run; return Boolean(r && r.awaitingDecision); }"
self.start_button = page.locator("#start-button")
def event(self, event_type, text=None): ...   # e.g. the activity-feed article of one event type
```

Prefer stable IDs and `data-*` attributes over text. Read app state that the SPA exposes (here `window.shipyard`)
for conditions instead of fixed sleeps.

## 3. Storyboard

```python
await d.chapter("CO-117 · Change lands", "1 · Change lands")   # chapter list + label in the caption band
async with d.scene(SCRIPT["change"][:1]):                      # lines play while the block runs
    await d.click(ui.change_order("CO-117"))
    await d.highlight(ui.change_order("CO-117"), "CO-117", labelPos="right")
await d.clear()
async with d.scene(SCRIPT["change"][1:2]):
    await d.click(ui.start_button)
await d.wait_for(ControlTower.AWAITING, max_wait=600, note="replan")   # idle waiting is cut, badge shown
```

- Leaving a `scene` block waits until its narration has finished; `scene.at(i, offset)` waits for line `i` to start.
- Keep actions inside the scene of the line that describes them, so voice and picture stay in sync.
- `d.wait_for(...)` only cuts once the narration is idle, so a sentence is never cut in half.
- Use `d.cut(action)` for page loads and sign-in redirects (the time disappears without a badge).
- Live systems can be much faster than the narration (the Smart Shipyard replan takes about 12 s): let the run
  finish while one line plays, then walk through the evidence that stays on screen (feed, stage strip, panels).
- Scroll nested panels with `d.scroll_into_view(locator, "start" | "center" | "end" | "nearest")` before
  highlighting; highlights follow their element while it scrolls.
- Clear highlights (`d.clear()`) after each line so only one thing is emphasised at a time.

## 4. Record and render

1. Pre-flight off camera on a first tab: sign in, warm up, reset the data.
2. Open a fresh tab for the recording (`attach(page, SCREEN)`), so the video can show the sign-in screen.
3. `d.set_band(64)` reserves the caption band; the scenario's CSS shrinks the app by `var(--demo-band)`.
4. Show the title card before `rec.start()`, so the video does not open on a half-loaded page.
5. After the storyboard: `rec.stop()`, teardown off camera, then `render(Timeline(...), out, ...)` and
   `remove_intermediates(work, frames_dir)` (frames take about 5 GB per 7-minute take).

## Review checklist

- `warnings` in the JSON report is empty (no overlapping narration).
- Contact sheet: every chapter shows the intended panel; no error toasts; dialogs show the caption band above them.
- The chapter list matches the storyline; cut seconds are plausible (waiting for the system, not missing content).
- Spot-check stills where numbers are narrated and compare them with the caption.
