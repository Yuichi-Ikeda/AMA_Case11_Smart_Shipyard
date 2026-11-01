# Narrated demo-video kit

Records a narrated, captioned demo video of a web app by driving Microsoft Edge with Playwright. The default
scenario records the Smart Shipyard control tower end to end ("From change order to commit", see
[`Specification/01-overview-and-scope.md`](../../Specification/01-overview-and-scope.md)).

| Output (in `output/`) | Contents |
|---|---|
| `smart-shipyard-demo.mp4` | 1920×1080, 30 fps, H.264 + AAC; English neural voice-over, loudness-normalised to −16 LUFS; captions burned into a band below the app |
| `smart-shipyard-demo.srt` | The same captions as a subtitle file |
| `smart-shipyard-demo.chapters.txt` | Chapter list (`mm:ss Title`), for example for a video description |
| `smart-shipyard-demo.json` | Report: duration, cuts (waiting time removed), chapters, loudness, warnings |
| `smart-shipyard-demo-contact-sheet.jpg` | Thumbnails across the video for a quick visual check |
| `smart-shipyard-demo-script.md` | The narration script |

Everything except the source files is gitignored: `.venv/`, `tools/`, `work/` and `output/`.

## Quick start (Windows)

```powershell
# 1. Install the toolkit (Python environment, ffmpeg); also runs automatically on first use.
.\.github\demo-video\setup.ps1

# 2. Sign in once, with an automation profile seeded from your Edge profile (here: FY27-Azure).
.\.github\demo-video\make-video.ps1 -Login -EdgeProfile FY27-Azure -Url "$(azd env get-value UI_URL)"

# 3. Record and render (about 15 minutes: pre-flight, 7.5 minutes of recording, encoding).
.\.github\demo-video\make-video.ps1
```

Useful options: `-Voice en-US-AvaNeural` (any Edge neural voice), `-Tts azure` (Azure AI Speech, see below),
`-Headed` (watch the browser), `-NoCaptions`, `-KeepState` (skip the final Reset demo), `-KeepFrames` (keep the
screencast frames), `-Out <file.mp4>` and `-Script` (print the narration only).

A take needs about 5 GB of free disk space for the screencast frames in `work/`; they are deleted after rendering.

## How it works

```text
make-video.ps1 ─► scenarios/<name>.py ─► demo_kit
                       │                    ├─ edge_profile.py   automation profile seeded from an Edge profile
                       │                    ├─ browser.py        Edge launch, 1600×900 CSS viewport at 1.2× = 1080p, Entra sign-in
                       │                    ├─ overlay.js        cursor, highlights, caption band, chapter label, cards, "time skipped" badge
                       │                    ├─ narration.py      neural TTS (edge-tts / Azure AI Speech / Windows SAPI), cached WAV clips
                       │                    ├─ director.py       scenes: narration on the recorder's timeline; waits that cut idle time
                       │                    ├─ recorder.py       DevTools screencast frames on a pausable timeline
                       │                    └─ render.py/media.py ffmpeg: frames → H.264, narration track, loudnorm mux, SRT, contact sheet
                       └─ storyboard: narration lines + UI actions + waits for the live app
```

* **Sign-in.** Chromium refuses automation of the default Edge data directory, and a running Edge locks its cookie
  store. `login` therefore seeds a separate automation profile (in `%LOCALAPPDATA%\demo-video-kit\profiles`, outside
  the repository) with the identity files of the chosen Edge profile, so Microsoft Entra ID pre-selects the account.
  If Entra asks for a passkey (Windows Hello), password or MFA, complete it once in the window; "Stay signed in?" is
  answered automatically. Recordings then sign in silently. Delete the profile folder to sign out.
* **Honest timing.** Narration lines are placed on the recorder's timeline. When the scenario waits for the live
  system and no narration is playing, the idle time is cut from the video and a `⏩ N s later` badge marks the cut.
  The Microsoft Entra ID redirect is cut as well. Numbers in the narration are the deterministic golden values of
  [`Specification/05-data-model-and-mock-data.md` §8](../../Specification/05-data-model-and-mock-data.md).
* **State.** The pre-flight presses Warm up and Reset demo off camera; the teardown presses Reset demo again, so the
  deployment is left at the seed. Every recording appends ledger rows for its runs (by design, ledger rows are never
  deleted).

## Smart Shipyard storyline

Intro and architecture → Entra sign-in and roles → tour of the control tower → Warm up → **CO-117**: change lands
(impact delta, hull red) → agents replan (A2A negotiation, prompt injection quarantined, off-contract offer rejected,
hot-work hold) → ranked recovery (CP-SAT, three options with evidence) → planner commits OPT-1 with an on-behalf-of
token (Azure SQL ledger, hull amber) → the safety officer issues the hot-work permit → Reset demo → **CO-119** (no
recovery needed) → **CO-118** (backup storyline, hull green) → summary.

## Writing another scenario

Copy `scenarios/smart_shipyard.py` and keep its structure:

1. `SCRIPT`: narration lines grouped by chapter. Use `line("...[shown|spoken]...")` when the caption and the speech
   should differ (identifiers, currency). Keep one idea per line and at most about 220 characters (two caption lines).
2. A UI class with the app's locators and JavaScript conditions for "loaded", "run finished" and similar states.
3. `storyboard()`: `async with d.scene([...]):` plays lines while actions run; `d.wait_for(condition)` waits for the
   app and cuts idle time; `d.highlight()`, `d.scroll_into_view()`, `d.click()`, `d.type()` show what is happening;
   `d.show_card()` and `d.zoom_card()` present title, image and summary cards.
4. `record()`: pre-flight off camera, then a fresh tab for the recording, then `render()`.

Then run `python -m scenarios.<name> record` from this folder (or `make-video.ps1 -Scenario <name>`).

## Text-to-speech engines

| `--tts` | Engine | Notes |
|---|---|---|
| `edge` (default) | Microsoft Edge neural voices via [`edge-tts`](https://pypi.org/project/edge-tts/) | No Azure resource needed. Falls back to `sapi` if the service is unreachable. |
| `azure` | Azure AI Speech REST API | Set `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` (or `AZURE_SPEECH_ENDPOINT`), or a bearer token in `AZURE_SPEECH_TOKEN`. Same voice names. |
| `sapi` | Windows desktop voices | Offline; robotic. |

Clips are cached in `work/<scenario>/tts`, keyed by engine, voice, rate and text.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `uv pip install` fails with a TLS handshake error for `files.pythonhosted.org` | The network allows only an internal package feed. `setup.ps1` reuses `PIP_INDEX_URL` or the `index-url` of `pip.ini`; or pass `-IndexUrl`. |
| `SignInRequired` during `record` | The session expired or was never created: run `make-video.ps1 -Login -EdgeProfile <name>` again. |
| The login window shows "Selected user account does not exist in tenant" | The seeded Edge profile belongs to another tenant; use the profile whose account has the app roles. |
| `UnicodeEncodeError: 'cp932'` | Run through `make-video.ps1`, or set `PYTHONIOENCODING=utf-8`. |
| Warm-up reports failures | Fix the component first (root `README.md`, Troubleshooting); the recording stops instead of narrating a failed warm-up. |
| Highlights or captions are hidden behind a dialog | The overlay is a top-layer popover and re-raises itself above modal dialogs; keep Edge up to date. |
