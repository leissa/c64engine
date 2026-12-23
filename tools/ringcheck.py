#!/usr/bin/env python3
"""Report which of an area's sprite-pointer cells can actually show the glitch, and which tiles are to blame.

Screen memory is a 1024 byte ring and SPRITE_PTR is inside it, so eight char cells of the map always take their
%01 and %10 colours from pointer bytes the multiplexer rewrites every frame.  tools/ringphase.py picks the phase
that parks as many of those cells as possible where the camera can never show them; this checks the other half of
the problem, which is what the art puts on the ones that remain.

A cell is immune when it uses **at most one colour besides the background**.  Not "background plus an outline" --
one colour.  mktiles puts the most-used colour in %11, so a cell with a single non-background colour puts it there
and never reads a pointer byte; a cell with two has to spend %01 or %10 on the second, and that one blinks.  So a
flat fill is safe, a fill with any second colour in the same 4x8 cell is not.

  tools/ringcheck.py                          # map.bin plus the tileset in the current directory
  tools/ringcheck.py --phase 344 -d assets    # ... another phase, from somewhere else
"""
import argparse
import os
import sys
from collections import Counter

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx

SCREEN_COLS, SCREEN_ROWS, RING = 40, 25, 1024
MAP_COLS, MAP_ROWS = gfx.AREA_COLS * gfx.TILE_COLS, gfx.AREA_ROWS * gfx.TILE_ROWS



def spoiled_cells(phase):
    """The map char cells whose %01/%10 come from a sprite pointer byte."""
    return [(mc, mr) for mr in range(MAP_ROWS) for mc in range(MAP_COLS)
            if (phase + mc + SCREEN_COLS * mr) % RING >= RING - 8]


def visible(mc, mr):
    """Can this char cell ever be seen?  Every cell of the map can: the camera clamp reaches each edge exactly."""
    return 0 <= mc < MAP_COLS and 0 <= mr < MAP_ROWS


def cell_codes(pixels, tile, char):
    """The set of colour numbers a tile's char actually uses."""
    codes = set()
    for b in pixels[tile, char * 8:(char + 1) * 8]:
        for shift in (6, 4, 2, 0):
            codes.add((int(b) >> shift) & 3)
    return codes


def main():
    p = argparse.ArgumentParser()
    p.add_argument("-d", "--dir", default=".", help="directory holding map.bin and the tileset")
    p.add_argument("--phase", type=int, default=None, help="default: RING_PHASE from src/config.acme")
    p.add_argument("--all", action="store_true", help="also list cells outside the map (there are none)")
    a = p.parse_args()
    if a.phase is None:
        import re
        text = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "config.acme")).read()
        a.phase = int(re.search(r"^RING_PHASE\s*=\s*(\d+)", text, re.M).group(1))

    amap = np.fromfile(os.path.join(a.dir, "map.bin"), dtype=np.uint8).reshape(gfx.AREA_ROWS, gfx.AREA_COLS)
    pixels = np.fromfile(os.path.join(a.dir, "pixels.bin"),
                         dtype=np.uint8).reshape(gfx.TILE_CHARS * 8, gfx.TILES).T

    cells = spoiled_cells(a.phase)
    shown, immune, blame, worst = 0, 0, Counter(), []
    for mc, mr in cells:
        if not (visible(mc, mr) or a.all):
            continue
        tile = int(amap[mr // gfx.TILE_ROWS, mc // gfx.TILE_COLS])
        char = (mr % gfx.TILE_ROWS) * gfx.TILE_COLS + (mc % gfx.TILE_COLS)
        shown += 1
        if cell_codes(pixels, tile, char) & {1, 2}:
            blame[tile] += 1
            worst.append((mc, mr, tile, char))
        else:
            immune += 1

    print(f"RING_PHASE {a.phase}: {len(cells)} spoiled char cells, {shown} considered")
    print(f"  immune (at most one colour besides the background): {immune}")
    print(f"  can blink:                                          {shown - immune}")
    if blame:
        print("  tiles to blame, worst first:")
        for tile, n in blame.most_common():
            where = ", ".join(f"({mc},{mr})" for mc, mr, t, _ in worst if t == tile)
            print(f"    tile {tile:3}  {n} cell{'s' if n > 1 else ''}  at char {where}")
    return 0 if shown == immune else 1


if __name__ == "__main__":
    sys.exit(main())
