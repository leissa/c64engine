#!/usr/bin/env python3
"""Boot a cartridge headless in VICE and check that the engine came up.

Every cartridge bug so far was boot state -- CIA2 DDRA, RSEL, $d016 -- rather than engine code, and x64 is the
emulator that shows them (see CLAUDE.md, "Cartridge boot").  This boots the .crt under x64 for a few million cycles
and checks the exit screenshot: the engine paints the border black, and the frame must have a picture in it.
A stall shows as the boot stub's marker colour or VICE's light blue in the border, a dead VIC bank as no picture.

usage: tools/cartboot.py [--x64 x64] [--cycles N] [--shot out.png] engine.crt
"""
import argparse
import os
import subprocess
import sys
import tempfile

from PIL import Image


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("crt")
    ap.add_argument("--x64", default=os.environ.get("X64", "x64"))
    ap.add_argument("--cycles", type=int, default=22_000_000)
    ap.add_argument("--shot", help="keep the screenshot here")
    args = ap.parse_args()

    # VICE 3.10 segfaults on start-up when it cannot open its default log file, which it puts here without creating
    # the directory -- a fresh machine, such as a CI runner, does not have it
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    os.makedirs(os.path.join(state, "vice"), exist_ok=True)

    shot = args.shot or os.path.join(tempfile.mkdtemp(), "cartboot.png")
    # +easyflashcrtwrite: VICE would otherwise write the image back on exit, see Makefile, 'run'
    cmd = [args.x64, "-default", "-warp", "-jamaction", "5", "-sounddev", "dummy", "+easyflashcrtwrite",
           "-limitcycles", str(args.cycles), "-exitscreenshot", shot, "-cartcrt", args.crt]
    log = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout
    if "Main CPU: JAM" in log:
        sys.exit("FAIL: the CPU jammed")
    if not os.path.exists(shot):
        sys.exit("FAIL: no screenshot written, VICE said:\n" + "\n".join(log.splitlines()[-20:]))

    img = Image.open(shot).convert("RGB")
    w, h = img.size
    border = img.getpixel((2, 2))
    if border != (0, 0, 0):
        sys.exit(f"FAIL: border is #{bytes(border).hex()}, not the engine's black -- the boot stalled")
    # the middle of the screen is map; it has to be more than one colour
    middle = img.crop((w // 4, h // 3, 3 * w // 4, 2 * h // 3))
    colours = len(middle.getcolors(maxcolors=256) or range(257))
    if colours < 3:
        sys.exit(f"FAIL: only {colours} colour(s) where the map should be")
    print(f"ok   {args.crt} boots under {os.path.basename(args.x64)} ({colours} colours on the map)")


if __name__ == "__main__":
    main()
