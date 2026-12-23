#!/usr/bin/env python3
"""Check the camera clamp against the hardware: does the picture reach each edge of the area, and never past it?

VISIBLE_W/VISIBLE_H and CAMERA_*_INIT in src/config.acme are measured, and this is the measurement.

`build DIR` writes a calibration area into DIR -- map.bin plus the three tileset files -- whose border ring is a
different solid colour on each side: left RED, right CYAN, top YELLOW, bottom PURPLE, the interior LIGHT_GREY.
Reads past an edge wrap to the opposite side (the guard band after TILE_MAP makes them), so any overshoot shows up as
the wrong colour, and how much of the right colour shows says how much of the edge tile is visible.

`measure PNG...` reads VICE exit screenshots taken with the camera parked in a corner and prints, per edge, the colour
runs from the border inwards.

  tools/camcheck.py build /tmp/cal            # in a copy of the tree, so the real map.bin stays put
  # in that copy: sed the joystick's `lda CIA1_DATA_PORT_A` to `lda #$fa` (up+left), build, run headless to the clamp
  x64sc -default -warp -sounddev dummy -autostartprgmode 1 +drive8truedrive -limitcycles 14000000 \\
        -exitscreenshot ul.png -autostart cal.prg
  # ... and again with `lda #$f5` (down+right) for dr.png
  tools/camcheck.py measure ul.png dr.png

Read it like this, with a tile 24 px wide and 16 tall: up-left should start RED then grey on the left and YELLOW then
grey at the top, down-right CYAN on the right and PURPLE at the bottom.
A wrapped colour first (CYAN on the left, RED on the right, PURPLE on top, YELLOW at the bottom) is the camera going
past the map: the bound is too generous by that many pixels.
An edge run shorter than the tile is map the clamp hides: at SCROLL_SPEED 2 one pixel of that is parity, not error --
see the note at VISIBLE_W in src/config.acme.
The picture size is the left run plus the interior plus the right run on any one line.
"""
import argparse
import os
import sys
from collections import Counter

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx
import c64area as ca

SIDES = ["LIGHT_GREY", "RED", "CYAN", "YELLOW", "PURPLE"]      # slot = index: interior, left, right, top, bottom
NAMES = ["BLACK"] + SIDES


def build(out):
    ts = ca.Tileset("camcheck", gfx.COLOR_NAMES.index("GREEN"))
    for slot, name in enumerate(SIDES):
        ts.px[slot] = gfx.COLOR_NAMES.index(name)
    m = np.zeros((gfx.AREA_ROWS, gfx.AREA_COLS), np.uint8)
    m[0, :], m[-1, :] = 3, 4
    m[:, 0], m[:, -1] = 1, 2
    pixels, screen, color, _ = ts.encode()
    gfx.write_tileset(out, pixels, screen, color)
    m.tofile(os.path.join(out, "map.bin"))
    print(f"{out}: map.bin, colors.bin, screen.bin, pixels.bin -- AREA_BACKGROUND must stay GREEN for this")


def classify(path):
    """Nearest of NAMES per pixel, under either palette VICE may be using."""
    a = np.asarray(Image.open(path).convert("RGB")).astype(int)
    best = np.full(a.shape[:2], np.inf)
    cls = np.zeros(a.shape[:2], int)
    for k, name in enumerate(NAMES):
        for pal in gfx.PALETTES.values():
            d = ((a - np.array(pal[gfx.COLOR_NAMES.index(name)])) ** 2).sum(2)
            hit = d < best
            best[hit], cls[hit] = d[hit], k
    return cls


def runs(line, n=3):
    out = []
    for v in line:
        if out and out[-1][0] == v:
            out[-1][1] += 1
        else:
            out.append([v, 1])
    return tuple((NAMES[v], k) for v, k in out[:n])


def measure(paths):
    for path in paths:
        c = classify(path)
        h, w = c.shape
        print(path)
        # Sample the middle of each edge, and take the commonest reading: sprites cover some lines.
        for edge, lines in (("left", [c[y, :] for y in range(h * 3 // 8, h * 6 // 8)]),
                            ("right", [c[y, ::-1] for y in range(h * 3 // 8, h * 6 // 8)]),
                            ("top", [c[:, x] for x in range(w // 5, w // 2)]),
                            ("bottom", [c[::-1, x] for x in range(w // 5, w // 2)])):
            reading, n = Counter(runs(line) for line in lines).most_common(1)[0]
            print(f"  {edge:6} " + "  ".join(f"{name} {k}" for name, k in reading) + f"   ({n}/{len(lines)} lines)")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build").add_argument("dir")
    sub.add_parser("measure").add_argument("png", nargs="+")
    a = p.parse_args()
    if a.cmd == "build":
        build(a.dir)
    else:
        measure(a.png)


if __name__ == "__main__":
    main()
