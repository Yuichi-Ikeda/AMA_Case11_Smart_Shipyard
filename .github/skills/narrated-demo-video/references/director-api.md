# Director and overlay API

`demo_kit.director.Director(page, recorder, clips, captions=True, lead=0.25, gap=0.4, tail=0.5)`

| Method | Purpose |
|---|---|
| `scene(lines)` | Async context manager: schedules the lines back to back from now (after any narration still playing). `scene.at(i, offset)` and `scene.after(i, offset)` wait on the recorded timeline. Leaving the block waits for the narration plus `tail`. |
| `say(lines)` | A scene without actions. |
| `hold(seconds)` | Let recorded time pass. |
| `wait_for(condition, max_wait=300, cut_after=1.0, note="", badge_min=3.0)` | Wait for a JavaScript expression, a Locator (visible) or an async callable. Idle time beyond `cut_after` seconds after the narration is cut; cuts of at least `badge_min` seconds show a "⏩ N s later" badge. Returns the seconds cut. |
| `cut(action, settle=0.8)` | Pause the recording while `action` runs (navigation, sign-in), then restore the overlay and resume. |
| `chapter(title, label=None)` | Start a chapter: added to the chapter list; `label` (default `title`) is shown in the band. |
| `set_band(px)` | Reserve a caption band of `px` CSS pixels at the bottom (sets the CSS variable `--demo-band`). |
| `set_caption(text)` | Show a caption now (scenes do this automatically). |
| `move(target, duration=0.7, at=(0.5, 0.5))` | Glide the presenter cursor to a Locator or `(x, y)`. |
| `press(settle=0.3)` | Click at the cursor with a ripple. |
| `click(target, duration=0.7, at=..., settle=0.3, scroll=True)` | Scroll into view (nearest), move and click. |
| `type(text, delay=0.045)` | Type into the focused element. |
| `highlight(locator, label=None, pad=6, dim=False, color=None, labelPos="top", group="hl")` | Box (and label) that follows the element. `labelPos`: `top`, `bottom`, `left`, `right`, `inside`. |
| `clear(group=None)` | Remove highlights. |
| `scroll_into_view(locator, block="center", duration=0.9, offset=12)` | Smoothly scroll the nearest scrollable container (works for nested panels). |
| `show_card(html, fade=0.8, cls="")` / `hide_cards(fade=0.8)` | Full-screen cards above the app (not over the band). Classes: `.bar`, `.kicker`, `h1`, `h2`, `.chips > .chip`, `.grid` (`--cols`) `> .cell > b`, `.foot`; `cls="image"` for a white card with one `<img>`. |
| `zoom_card(scale, cx=50, cy=50, duration=6.0)` | Pan and zoom the image of the top card so that `(cx %, cy %)` of the image moves to the centre. |
| `hide_cursor(hidden=True)`, `badge(text, seconds=2.0)` | Cursor visibility; a badge at the top right. |
| `js(expression, arg=None)` | Evaluate JavaScript; ignores errors from a navigation in flight. |

Collected for rendering: `placements` (WAV, time), `cues` (start, end, caption), `chapters` (time, title) and
`skips` (time, seconds cut, note).

## Other modules

| Module | API |
|---|---|
| `browser` | `Screen(width, height, scale)`; `launch(pw, user_data_dir, screen, profile_directory, headed, channel, locale, timezone_id, overlay, css)`; `attach(page, screen)`; `EntraSignIn(is_ready, needs_sign_in, start_sign_in, account).ensure(page, url, interactive_timeout, max_wait)` / `.complete(page, ...)`; `SignInRequired`. |
| `edge_profile` | `list_profiles()`, `find_profile(name_or_dir_or_email)`, `seed(profile, label=None)`, `automation_profile(label)`. |
| `narration` | `line("caption [shown|spoken]")`; `Narrator(cache_dir, ffmpeg, engine="edge" \| "azure" \| "sapi", voice, rate).synthesize(lines)`. |
| `recorder` | `ScreencastRecorder(cdp, frames_dir, size)`: `start()`, `pause()`, `resume()`, `stop()`, `now()`, `wait_until(t)`; `frames`, `cuts`. |
| `render` / `media` | `render(Timeline(frames, end, placements, cues, chapters, skips), out_mp4, work, ffmpeg, ffprobe, size)`; `remove_intermediates(work, frames_dir)`; `media.find_ffmpeg(kit_root)`, `probe`, `still`, `contact_sheet`. |

## Overlay (`overlay.js`)

Injected into every page with `add_init_script`. It renders inside a shadow root of a `demo-overlay` element that is
a manual popover, so it stays in the browser's top layer above modal `<dialog>` elements (it re-raises itself
whenever `showModal()` is called). All elements ignore pointer events, so real clicks reach the page.
