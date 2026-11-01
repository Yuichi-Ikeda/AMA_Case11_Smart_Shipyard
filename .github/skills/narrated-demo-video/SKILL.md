---
name: narrated-demo-video
description: 'Record a narrated demo video (MP4 with English voice-over, burned-in captions, SRT, chapters) of a web app by driving Microsoft Edge with Playwright, neural text-to-speech and ffmpeg. Use when asked to create, record or re-record a demo video, screen recording, walkthrough, product tour, narrated tutorial or explainer video of a web UI, including the Smart Shipyard control tower demo (azd deployment, Microsoft Entra ID sign-in with an existing Edge profile such as FY27-Azure).'
argument-hint: 'Scenario to record (default: smart_shipyard), app URL, Edge profile name, voice'
---

# Narrated demo videos

Produces a 1080p MP4 with neural voice-over, captions in a band below the app, an SRT file, a chapter list, a JSON
report and a contact sheet. The toolkit lives in [`.github/demo-video`](../../demo-video/README.md); scenarios are
Python modules in [`.github/demo-video/scenarios`](../../demo-video/scenarios/).

## When to use

- Record or refresh the Smart Shipyard demo video after a UI, data or narration change.
- Record a narrated walkthrough of another web app (write a new scenario module).
- Produce captions or a narration script for a demo.

## Procedure

1. **Prepare the toolkit** (once per machine): run [`setup.ps1`](../../demo-video/setup.ps1). It installs a Python 3.13
   environment (Playwright, edge-tts) and ffmpeg into gitignored folders. Behind a proxy that blocks
   `files.pythonhosted.org`, it reuses the `index-url` from `pip.ini` (or pass `-IndexUrl`).
2. **Find the app URL.** For this repository: `azd env get-value UI_URL`, or the URL the user gives you.
3. **Sign in once** with an automation profile seeded from the user's Edge profile:
   `.\.github\demo-video\make-video.ps1 -Login -EdgeProfile <profile name> -Url <URL>`.
   - The account of that Edge profile is pre-selected on the Microsoft Entra ID pages.
   - If Entra asks for a passkey (Windows Hello), password or MFA, **ask the user** to complete it in the window that
     opened; never ask for or type credentials yourself. The window closes when the app has loaded.
   - Check the printed app roles (Smart Shipyard needs `Planner` and `SafetyOfficer`).
4. **Review the narration** with `make-video.ps1 -Script`. Every number must come from the system's deterministic
   output (for Smart Shipyard: the golden numbers in `Specification/05-data-model-and-mock-data.md` §8). Edit the
   `SCRIPT` dictionary of the scenario if the UI or data changed. See [storyboard guide](./references/storyboard-guide.md).
5. **Record**: `.\.github\demo-video\make-video.ps1` (add `-Headed` to watch). It runs a pre-flight off camera
   (sign-in, warm-up, reset), records, resets the demo data again, and renders into `.github/demo-video/output/`.
   A full Smart Shipyard take takes about 15 minutes; run it in the background and poll its output.
6. **Quality check** before reporting success:
   - Open `<name>.json`: `durationSeconds`, `cuts`, `chapterList` and an empty `warnings` list (no narration overlap).
   - View `<name>-contact-sheet.jpg`, and extract stills at the chapter times with ffmpeg
     (`ffmpeg -ss <t> -i <video> -frames:v 1 still.png`) to confirm highlights, captions and dialogs look right.
   - Confirm the streams with `ffprobe`: H.264 1920×1080 and AAC 48 kHz.
7. **Iterate** on timing (`scene.at(i, offset)`, `d.hold()`), highlights or wording and record again. TTS clips are
   cached, so only changed lines are synthesized again.
8. **Report** the MP4 path, duration, chapters, the account used and any cut waiting time. Do not commit
   `output/`, `work/`, `.venv/`, `tools/` or the automation profile.

## Rules

- Narrate only what is on screen and what the system computed; never invent numbers or outcomes.
- Keep captions to one idea and at most about 220 characters; use `[shown|spoken]` for identifiers and currency.
- Leave shared environments as you found them (the Smart Shipyard scenario resets the demo data after recording).
- The automation profile holds session cookies: keep it outside the repository (default
  `%LOCALAPPDATA%\demo-video-kit\profiles`) and never copy it into the workspace.

## References

- [Storyboard guide](./references/storyboard-guide.md): scenario structure, narration style, waits and cuts.
- [Director and overlay API](./references/director-api.md): every helper available to a storyboard.
- [Kit README](../../demo-video/README.md): outputs, options, TTS engines and troubleshooting.
