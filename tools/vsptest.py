#!/usr/bin/env python3
"""Checks vsptest.prg, the start-up test for the VSP bug (src/test/vsptest.acme), without a C64 that has the bug.

1. Nothing in its code pages is at a fragile address, one that ends in 7 or f, but nops: the program has to survive the
   bug it looks for.
2. Under x64sc with -VICIIvspbug, which emulates the bug, it reports it, and it is still running a good while later.
3. Under x64sc without, it does not.

The verdict is read off the exit screenshots: the border is red or green.
"""
import argparse
import os
import subprocess
import sys
import tempfile

from PIL import Image

NOP = 0xEA
CODE = 0x0900
SEED = "1"      # VICE draws at power-on whether the bug shows, as a C64 does: with 4 of the seeds 1-24 it does not
RED, GREEN = "red", "green"


def fragile(prg):
    data = open(prg, "rb").read()
    start = data[0] | data[1] << 8
    memory = data[2:]
    return [a for a in range(CODE, start + len(memory)) if a & 7 == 7 and memory[a - start] != NOP]


def border(x64sc, prg, png, bug, cycles):
    subprocess.run(
        [x64sc, "-default", "-warp", "-sounddev", "dummy", "-jamaction", "5", "-seed", SEED, "-autostartprgmode", "1", "+drive8truedrive",
         "-VICIIvspbug" if bug else "+VICIIvspbug", "-limitcycles", str(cycles), "-exitscreenshot", png, "-autostart", prg],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not os.path.exists(png):
        return "no screenshot"
    r, g, b = Image.open(png).convert("RGB").getpixel((4, 4))
    if r > g + 40 and r > b + 20:
        return RED
    if g > r + 40 and g > b + 40:
        return GREEN
    return f"border {r:02x}{g:02x}{b:02x}"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("prg")
    parser.add_argument("--x64sc", default="x64sc")
    parser.add_argument("--cycles", type=int, default=100, help="how long to run, in millions")
    parser.add_argument("--out", help="keep the screenshots here")
    args = parser.parse_args()

    os.makedirs(os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "vice"), exist_ok=True)
    failed = False
    bad = fragile(args.prg)
    if bad:
        print("FAIL in use at fragile addresses:", " ".join(f"${a:04x}" for a in bad))
        failed = True
    else:
        print("ok   nothing but nops at fragile addresses")
    with tempfile.TemporaryDirectory() as tmp:
        out = args.out or tmp
        os.makedirs(out, exist_ok=True)
        for bug, want in (True, RED), (False, GREEN):
            png = os.path.join(out, "bug.png" if bug else "nobug.png")
            if os.path.exists(png):
                os.remove(png)
            got = border(args.x64sc, args.prg, png, bug, args.cycles * 1000000)
            print("ok  " if got == want else "FAIL", "with the bug:   " if bug else "without the bug:", got)
            failed |= got != want
    sys.exit(failed)


if __name__ == "__main__":
    main()
