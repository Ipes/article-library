# Training videos

Four short videos (about a minute each) for colleagues, filmed in the real app on a phone-sized screen,
with a narrator's voice (Kokoro, voice `af_heart`: American English, female) and subtitles.

| # | Video | What it explains |
|---|-------|------------------|
| 1 | My library and shared projects | Your private library vs. shared projects; folders, highlights, notes; copying papers into a project |
| 2 | Search by meaning | Plain-language questions, "exact phrases", notes in search, searching a project |
| 3 | Ask Claude about your papers | Connecting Claude, cited answers, letting Claude tidy up, History and undo, projects |
| 4 | Save web pages to your library | Paste a link; the iPhone Shortcut (Share → Save to library); the bookmark on a computer |

The finished videos are in `training/out/` (`01-library-and-projects.mp4` …, each with an `.srt`
subtitle file next to it). Share the MP4s as they are; the subtitles are burned into the right-hand panel,
and the `.srt` is there for players and platforms that show captions.

## Making them

You need [uv](https://docs.astral.sh/uv/), ffmpeg (`brew install ffmpeg`) and Ollama with `bge-m3`
(the same as for the app itself), then:

    uv run training/make_videos.py              # record and render all four (about 10 minutes)
    uv run training/make_videos.py 2 3          # only videos 2 and 3

The first run downloads what it needs into `training/.cache/` (about 400 MB: Chromium for Playwright,
12 papers from arXiv, the Kokoro voice model, the Inter font) and builds the demo library (a few
minutes). Later runs start straight away.

Other options:

    uv run training/make_videos.py --render 2       # render the last recording of video 2 again (no browser)
    uv run training/make_videos.py --still 2 14.5   # one frame of video 2 at 14.5 s, as a PNG in out/stills/
    uv run training/make_videos.py --headed 1       # watch the browser while it records

To rebuild the demo library from scratch (after a change to the demo content, or to the app's database),
delete `training/.cache/demo-built` and run again.

## How it works

- **The demo library** (`demo_library.py`, `demo_content.py`): two people, *alex* (who the videos follow)
  and *maya*, ten papers in alex's library, a project "RAG assistant" with both of them, highlights and
  notes. It is made through the app's own web API and, for Claude's part, through the real sign-in and
  connector (MCP) flow, so the History page shows "Claude for alex". Every recording runs on a fresh
  copy, so recording again always starts from the same state.
- **The browser** (`stage.py`): Playwright's Chromium, sized and set up like an iPhone (390 × 720), or a
  laptop (1280 × 800) where that is the point. Pages are opened under the team's real address
  (`https://library.qualified-ai.com`) so the address bar, the connector address and the Shortcut look
  as they will for colleagues, but every request to that address is answered by the local demo server.
  Nothing reaches the real server.
- **The script of each video** (`videos/v1_….py` …): what the narrator says, sentence by sentence
  (`v.say(...)`), with what happens on screen during each sentence (`v.tap`, `v.type`, `v.spot` to
  highlight something, `v.zoom` to move in). See `recorder.py` for all of them.
- **Recording** (`recorder.py`) is stop-motion: each change on screen becomes a screenshot, placed on a
  timeline next to the narration. A slow page never makes a slow video, and the pace is set in one place
  (top of `recorder.py`): a tap takes 0.8 s, typing goes at 13 characters a second, the next sentence
  follows 0.35 s after the previous one. `v.cue(0.6)` makes the next action wait until 60% of the
  sentence has been spoken.
- **The voice** (`voice.py`): Kokoro (`kokoro-onnx`), voice `af_heart` at 1.12× speed. Each sentence is
  cached by its text, so changing one sentence only re-speaks that one. Words it says wrongly
  (LoRA, arXiv, PDF, …) are respelled in `SAY_AS`.
- **Rendering** (`render.py`): 1920 × 1080 at 30 fps; the phone (or laptop window) on the left, the
  step's caption and the spoken sentence on the right; crossfades, tap ripples, spotlight and zoom.
  ffmpeg makes the MP4 (H.264, AAC, loudness-normalised).

## Changing a video

Edit the sentences and steps in `videos/v*.py` and record that video again, e.g.
`uv run training/make_videos.py 3`. Use `--headed` to watch what the browser does, and `--still` to
check single frames. When the app's screens change (a button renamed or moved), the recording stops
with the selector that no longer matches; fix it in the video's script.

To add a video, add `videos/v5_something.py` with `NUMBER`, `SLUG`, `TITLE` and `script(v)` (the
"TRAINING 2 OF 4" labels count the scripts, so record the others again too).

## What is real and what is an illustration

Everything in the library app is real: pages, searches, highlights, the connector address, the sign-in
page Claude opens, the History page and its Undo, capture tokens, the bookmark's window, and every saved
page (the phone's goes through `/api/capture` with a real token, as the Shortcut sends it).

Drawn over the real pages, because a browser can't film them:

- the Claude chat and its "Add custom connector" sheet (`mockups/chat.html`; the answers are written to
  match what the connector returns for the demo library);
- Safari's share button, share sheet and the Shortcut's notification (video 4);
- the laptop's bookmarks bar (video 4);
- the phone's status bar, address bar and the picker for drop-down menus.

These could be swapped for real screen recordings of Claude and iOS, but then re-recording is no longer
one command.
