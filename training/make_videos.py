# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = [
#   "playwright>=1.50",
#   "httpx>=0.27",
#   "pillow>=11",
#   "numpy>=1.26",
#   "kokoro-onnx>=0.4",
#   "soundfile>=0.12",
# ]
# ///
"""Record the training videos.

    uv run training/make_videos.py              # all videos
    uv run training/make_videos.py 2 3          # only videos 2 and 3
    uv run training/make_videos.py --render 2   # render the last recording of video 2 again (no browser)
    uv run training/make_videos.py --still 2 14.5   # one frame of video 2 at 14.5 s, as a PNG, to check
    uv run training/make_videos.py --headed 1   # watch the browser while it records

The finished videos (MP4 with subtitles as .srt) go to training/out/. See training/README.md.
"""

from __future__ import annotations

import argparse
import importlib
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TAKES = HERE / ".cache" / "takes"
OUT = HERE / "out"


def videos() -> dict[int, object]:
    found = {}
    for f in sorted((HERE / "videos").glob("v[0-9]*.py")):
        mod = importlib.import_module(f"videos.{f.stem}")
        found[mod.NUMBER] = mod
    return found


def ensure_browser() -> None:
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True,
                   stdout=subprocess.DEVNULL)


def ensure_demo_library() -> None:
    from demo_library import BUILT

    if not (BUILT / "data").exists():
        print("Building the demo library (first time only; a few minutes)…")
        subprocess.run(["uv", "run", "python", str(HERE / "demo_library.py"), "build"], cwd=HERE.parent, check=True)


def record(mod, headed: bool) -> Path:
    from recorder import Video
    from stage import DemoServer, Stage

    folder = TAKES / f"{mod.NUMBER:02d}-{mod.SLUG}"
    with DemoServer() as server:  # a fresh copy of the demo library for every video
        stage = Stage(server, headless=not headed)
        try:
            video = Video(stage, folder, mod.NUMBER, mod.TITLE, mod.SLUG)
            mod.script(video)
            video.save()
        finally:
            stage.close()
    return folder


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("numbers", nargs="*", type=float)
    ap.add_argument("--render", action="store_true", help="only render the last recording again")
    ap.add_argument("--still", action="store_true", help="NUMBER SECONDS: write one frame as a PNG")
    ap.add_argument("--headed", action="store_true", help="show the browser while recording")
    args = ap.parse_args()

    from render import render

    all_videos = videos()
    if args.still:
        number, seconds = int(args.numbers[0]), args.numbers[1]
        mod = all_videos[number]
        print(render(TAKES / f"{number:02d}-{mod.SLUG}", OUT / "stills", preview=seconds))
        return
    chosen = [all_videos[int(n)] for n in args.numbers] or list(all_videos.values())
    if not args.render:
        ensure_browser()
        ensure_demo_library()
    for mod in chosen:
        started = time.time()
        folder = TAKES / f"{mod.NUMBER:02d}-{mod.SLUG}"
        if not args.render:
            print(f"Recording {mod.NUMBER}: {mod.TITLE}")
            record(mod, args.headed)
        print(f"Rendering {mod.NUMBER}")
        path = render(folder, OUT)
        print(f"  {path} ({time.time() - started:.0f} s)")


if __name__ == "__main__":
    main()
