"""Start a build of VEIM on the screen and look at it.

    python tools/look_at_build.py <folder for the pictures> [--drive PATH] -- <command>

VEIM walks through its screens (src/ui/walkthrough.py) and leaves a picture of
each, as it painted it. For every one this takes a picture of the whole screen
too, and compares the two: what VEIM painted has to be what is to be seen. Ends
with 1 when that is not so, or when VEIM itself found something wrong.

It opens windows and needs the screen for itself, so it is for the runners of
release.yml. Needs Pillow; on Linux also an X server, such as Xvfb.
"""
import glob
import json
import os
import subprocess
import sys
import time

from PIL import Image, ImageChops, ImageGrab, ImageStat

SECONDS = 600
# How far apart the two may be on average, of 255. Colours change a little on
# their way to a screen; another window in front is far above it.
MOST = 20
COMPARED_AT = (320, 240)


def difference(painted: Image.Image, seen: Image.Image) -> float:
    a, b = (image.convert("RGB").resize(COMPARED_AT, Image.Resampling.BOX)
            for image in (painted, seen))
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3


def look(ready: str) -> str:
    """Take the picture asked for by this file. Returns what is wrong, or ""."""
    base = ready[:-len(".ready")]
    with open(ready, encoding="utf-8") as f:
        place = json.load(f)
    name, screen = os.path.basename(base), ImageGrab.grab()
    screen.convert("RGB").save(base + "-screen.png")
    scale = screen.width / place["screen"][0]       # 2 on a Retina screen
    (x, y), (width, height) = place["at"], place["size"]
    seen = screen.crop([round(v * scale) for v in (x, y, x + width, y + height)])
    far = difference(Image.open(base + ".png"), seen)
    print(f"{name}: {far:.1f} from what is on the screen, {screen.width}x{screen.height}",
          flush=True)
    return f"{name} is not what is on the screen ({far:.1f})" if far > MOST else ""


def main() -> int:
    at = sys.argv.index("--")
    options, command = sys.argv[1:at], sys.argv[at + 1:]
    folder = os.path.abspath(options[0])
    os.makedirs(folder, exist_ok=True)
    process = subprocess.Popen([*command, "--self-test", "--pictures", folder, *options[1:]])
    problems, until = [], time.monotonic() + SECONDS
    while process.poll() is None:
        for ready in glob.glob(os.path.join(folder, "*.ready")):
            try:
                problems.append(look(ready))
            except Exception as e:
                problems.append(f"{os.path.basename(ready)}: {type(e).__name__}: {e}")
            os.remove(ready)
        if time.monotonic() > until:
            process.kill()
            problems.append("VEIM did not come to an end")
        time.sleep(0.05)
    problems = [p for p in problems if p]
    if process.returncode:
        problems.append(f"VEIM ended with {process.returncode}")
    if not glob.glob(os.path.join(folder, "*-screen.png")):
        problems.append("there are no pictures")
    print("\n".join(problems) or "Everything was to be seen.", flush=True)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
