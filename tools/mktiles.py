#!/usr/bin/env python3
"""Compile a .tiles text source into the engine's tileset files, plus a sheet to look at.

Scene images only suit field-like terrain.  Object-like biomes -- forest, village, castle -- are discrete things
whose content is internal texture, and at 12x16 multicolor pixels that texture is noise; they have to be authored.
This is the authoring path: one character per multicolor pixel, colors named the way src/lib/vic.acme names them, and
the tool works out the color planes.

  tools/mktiles.py assets/tiles/forest.tiles -o . --sheet /tmp/forest.png

What the format buys over writing the bytes by hand:

  - the %01 / %10 / %11 assignment is solved per char cell, with the most-used color put in %11.  That is the
    "give priority to colour %11" advice in README.md, applied without the author thinking about it.
  - a cell wanting more than three colors besides the background is an error naming the object and the cell,
    rather than a tile that renders wrong.
  - multi-tile objects are drawn as one picture and cut up, so a big tree is authored as a tree.
  - the transition tiles between two terrains are derived from the two fills, not drawn sixteen times.

Directives, all at column zero, with their bodies indented:

  palette              one "<char> <COLOR_NAME>" per line; '_' is reserved and means "show the ground here"
  background <char>    the shared %00, which is one color for the whole screen -- the hardware allows no other
  ground <name>        a 1x1 fill, usable as the ground of a tile/object and as a wang terrain
  tile <name> [on G]   a single tile
  object <name> WxH [on G]    W*12 by H*16 characters, cut into W*H tiles
  wang <a> <b> [edge COLOR] [jitter F]    sixteen corner-transition tiles between two grounds, generated

Objects keep their rectangle in the sheet, because that is how Tiled stamps a multi-tile object: you rubber-band
the block in the tileset panel.  So slots are allocated by shelf-packing rectangles, not by counting tiles, and
nothing is deduplicated -- a gap costs one of 128 slots and keeps the stamping honest.
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx
from c64gfx import MC_PER_TILE, ROWS_PER_TILE, MC_PER_CHAR, ROWS_PER_CHAR, TILE_COLS, TILE_ROWS, TILES

# Tiles across the sheet.  This is not just a picture width: a slot index is the sheet position, so a gap at the
# right-hand end costs one of the 128 slots.  Eight keeps the loss small while still taking any object worth
# drawing, and makes the full tileset a tidy 8 by 16.
SHEET_COLS = 8
GROUND = -1             # the pixel value '_' takes before an object is composited over its ground


class TilesError(SystemExit):
    pass


def fail(path, line, message):
    raise TilesError(f"{path}:{line}: {message}")


# -------------------------------------------------------------------------------------------------------------
# parsing
# -------------------------------------------------------------------------------------------------------------

class Block:
    def __init__(self, kind, name, w, h, ground, line):
        self.kind, self.name, self.w, self.h, self.ground, self.line = kind, name, w, h, ground, line
        self.art = []           # the raw character rows, before the ground is composited in
        self.wang = None        # (a, b, edge, jitter) for a generated transition set


def parse(path):
    """Read a .tiles file into a palette, a background index and a list of blocks."""
    palette, background, blocks = {}, None, []
    section = None
    text = open(path).read().splitlines()

    for n, raw in enumerate(text, 1):
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        indented = raw[0].isspace()
        line = raw.strip()

        if not indented:
            word = line.split()
            section = word[0]
            if section == "palette":
                continue
            if section == "background":
                if len(word) != 2 or len(word[1]) != 1:
                    fail(path, n, "background takes one palette character")
                background = word[1]
                continue
            if section == "wang":
                if len(word) < 3:
                    fail(path, n, "wang takes two ground names")
                edge, jitter = None, 0.10
                rest = word[3:]
                while rest:
                    if rest[0] == "edge" and len(rest) > 1:
                        edge, rest = rest[1], rest[2:]
                    elif rest[0] == "jitter" and len(rest) > 1:
                        jitter, rest = float(rest[1]), rest[2:]
                    else:
                        fail(path, n, f"unknown wang option {rest[0]!r}")
                b = Block("wang", f"{word[1]}_{word[2]}", 4, 4, None, n)
                b.wang = (word[1], word[2], edge, jitter)
                blocks.append(b)
                continue
            if section in ("ground", "tile", "object"):
                name, rest = word[1], word[2:]
                w = h = 1
                if section == "object":
                    if not rest or "x" not in rest[0]:
                        fail(path, n, "object takes a WxH size")
                    w, h = (int(v) for v in rest[0].split("x"))
                    rest = rest[1:]
                ground = None
                if rest:
                    if rest[0] != "on" or len(rest) != 2:
                        fail(path, n, f"expected 'on <ground>', got {' '.join(rest)!r}")
                    ground = rest[1]
                blocks.append(Block(section, name, w, h, ground, n))
                continue
            fail(path, n, f"unknown directive {section!r}")

        # An indented line belongs to whatever directive is open.
        if section == "palette":
            word = line.split()
            if len(word) != 2 or len(word[0]) != 1:
                fail(path, n, "a palette entry is one character then one color name")
            if word[0] == "_":
                fail(path, n, "'_' is reserved: it means 'show the ground here'")
            if word[1] not in gfx.COLOR_NAMES:
                fail(path, n, f"unknown color {word[1]!r}; src/lib/vic.acme names them {', '.join(gfx.COLOR_NAMES)}")
            palette[word[0]] = gfx.COLOR_NAMES.index(word[1])
        elif blocks and blocks[-1].kind != "wang":
            blocks[-1].art.append((n, line))
        else:
            fail(path, n, "indented line outside a block")

    if background is None:
        fail(path, len(text), "no background directive")
    if background not in palette:
        fail(path, len(text), f"background {background!r} is not in the palette")
    return palette, palette[background], blocks


def block_pixels(path, block, palette):
    """Turn a block's character art into a (h*16, w*12) array of palette indices, with GROUND where '_' was."""
    want_rows, want_cols = block.h * ROWS_PER_TILE, block.w * MC_PER_TILE
    if len(block.art) != want_rows:
        fail(path, block.line,
             f"{block.kind} {block.name!r} has {len(block.art)} rows of art, expected {want_rows}")
    out = np.zeros((want_rows, want_cols), dtype=np.int64)
    for r, (n, row) in enumerate(block.art):
        if len(row) != want_cols:
            fail(path, n, f"{block.kind} {block.name!r} row {r} is {len(row)} characters, expected {want_cols}")
        for c, ch in enumerate(row):
            if ch == "_":
                out[r, c] = GROUND
            elif ch in palette:
                out[r, c] = palette[ch]
            else:
                fail(path, n, f"{ch!r} is not in the palette")
    return out


# -------------------------------------------------------------------------------------------------------------
# compositing, wang generation, encoding
# -------------------------------------------------------------------------------------------------------------

def composite(path, block, pixels, grounds):
    """Replace every '_' with the pixel the block's ground has there, tiling the ground across the block."""
    if not (pixels == GROUND).any():
        return pixels
    if block.ground is None:
        fail(path, block.line, f"{block.kind} {block.name!r} uses '_' but has no 'on <ground>'")
    if block.ground not in grounds:
        fail(path, block.line, f"{block.kind} {block.name!r} stands on unknown ground {block.ground!r}")
    fill = grounds[block.ground]
    h, w = pixels.shape
    tiled = fill[np.arange(h)[:, None] % ROWS_PER_TILE, np.arange(w)[None, :] % MC_PER_TILE]
    return np.where(pixels == GROUND, tiled, pixels)


def wang_pixels(path, block, grounds):
    """Generate the sixteen corner-transition tiles between two grounds, as one 4x4 block.

    Tile (r, c) has index r*4 + c, whose four bits are the corners in NW, NE, SW, SE order: bit set means the
    corner belongs to terrain b.  A pixel takes b's fill where the bilinear field over those corners is past
    half, so the sixteen cases and the curve between them fall out of one expression instead of sixteen drawings.
    """
    a_name, b_name, edge, jitter = block.wang
    for name in (a_name, b_name):
        if name not in grounds:
            fail(path, block.line, f"wang uses unknown ground {name!r}")
    if edge is not None:
        if edge not in gfx.COLOR_NAMES:
            fail(path, block.line, f"unknown edge color {edge!r}")
        edge = gfx.COLOR_NAMES.index(edge)
    a, b = grounds[a_name], grounds[b_name]

    out = np.zeros((4 * ROWS_PER_TILE, 4 * MC_PER_TILE), dtype=np.int64)
    # Evaluated one pixel beyond the tile on every side.  The outline below asks whether a neighbouring pixel is on
    # the other side of the boundary, and at the tile's own edge that neighbour belongs to the next tile: rolling
    # within the tile instead wraps around to the far side and draws an outline straight down every tile border.
    y, x = np.mgrid[-1:ROWS_PER_TILE + 1, -1:MC_PER_TILE + 1]
    u, v = (x + 0.5) / MC_PER_TILE, (y + 0.5) / ROWS_PER_TILE
    # A fixed integer hash rather than a random number, so the same source always compiles to the same bytes.
    # Sampled per 2x2 block: per-pixel noise reads as static along the boundary, this reads as an irregular edge.
    noise = ((((x // 2) * 374761393 + (y // 2) * 668265263) ^ 0x5bf03635) >> 4 & 15) / 15.0 - 0.5

    inside = (slice(1, -1), slice(1, -1))
    for index in range(16):
        nw, ne, sw, se = (index >> 3) & 1, (index >> 2) & 1, (index >> 1) & 1, index & 1
        field = (nw * (1 - u) * (1 - v) + ne * u * (1 - v) + sw * (1 - u) * v + se * u * v) + jitter * noise
        pad = field > 0.5
        pick = pad[inside]
        tile = np.where(pick, b, a)
        if edge is not None:
            # One pixel of outline on b's side of the boundary, which is what makes a transition read as a shape.
            inner = (pad[:-2, 1:-1] & pad[2:, 1:-1] & pad[1:-1, :-2] & pad[1:-1, 2:])
            tile = np.where(pick & ~inner, edge, tile)
        r, c = divmod(index, 4)
        out[r * ROWS_PER_TILE:(r + 1) * ROWS_PER_TILE, c * MC_PER_TILE:(c + 1) * MC_PER_TILE] = tile
    return out


def encode(path, block, pixels, bg):
    """Solve every char cell's three free colors, erroring with the exact cell when the art wants a fourth."""
    h, w = pixels.shape
    cells = (pixels.reshape(h // ROWS_PER_CHAR, ROWS_PER_CHAR, w // MC_PER_CHAR, MC_PER_CHAR)
                   .transpose(0, 2, 1, 3)
                   .reshape(-1, gfx.CELL_PIXELS))
    cell_cols = w // MC_PER_CHAR

    idx = np.full((len(cells), 3), bg, dtype=np.int64)
    codes = np.zeros_like(cells)
    for i, cell in enumerate(cells):
        used = [c for c in dict.fromkeys(cell.tolist()) if c != bg]
        if len(used) > 3:
            cr, cc = divmod(i, cell_cols)
            names = ", ".join(gfx.COLOR_NAMES[c] for c in sorted(used))
            fail(path, block.line,
                 f"{block.kind} {block.name!r}: tile ({cr // TILE_ROWS},{cc // TILE_COLS}) "
                 f"char ({cr % TILE_ROWS},{cc % TILE_COLS}) needs {len(used)} colors besides the background: {names}")
        for k, c in enumerate(used):
            idx[i, k] = c
            codes[i][cell == c] = k + 1
    colors, codes = gfx.order_by_use(idx, codes, bg)
    return gfx.cut_tiles(colors, codes, w // MC_PER_TILE, h // ROWS_PER_TILE)


# -------------------------------------------------------------------------------------------------------------
# packing and output
# -------------------------------------------------------------------------------------------------------------

def pack(blocks):
    """Skyline-pack the blocks into a SHEET_COLS wide sheet, keeping every block a rectangle.

    Rectangles rather than a flat run of tiles, because that is how Tiled stamps a multi-tile object: you
    rubber-band the block in the tileset panel.  Each block goes at the leftmost column where it sits lowest,
    which lets 1x1 props fill the space beside a 4x4 wang set instead of each starting a new shelf.

    Returns the sheet height in tiles and, per block, the (row, col) it was placed at.
    """
    places, skyline = [], [0] * SHEET_COLS
    for b in blocks:
        if b.w > SHEET_COLS:
            raise TilesError(f"{b.kind} {b.name!r} is {b.w} tiles wide, the sheet is {SHEET_COLS}")
        x = min(range(SHEET_COLS - b.w + 1), key=lambda i: (max(skyline[i:i + b.w]), i))
        y = max(skyline[x:x + b.w])
        places.append((y, x))
        skyline[x:x + b.w] = [y + b.h] * b.w
    return max(skyline), places


def compile_tiles(source):
    """Compile a .tiles file to the sheet's three planes, as (pixels, screen, color, bg, blocks, places, rows).

    The planes are full TILES-slot arrays indexed by slot; a slot nothing was packed into stays all zero.
    """
    palette, bg, blocks = parse(source)
    rows, places = pack(blocks)
    if rows * SHEET_COLS > TILES:
        raise TilesError(f"{source}: the sheet needs {rows * SHEET_COLS} slots but TILES is {TILES}")

    # Grounds have to be resolved before anything composites over them, and they are 1x1 by construction.
    grounds = {}
    for b in blocks:
        if b.kind == "ground":
            grounds[b.name] = block_pixels(source, b, palette)

    sheet_pixels = np.zeros((TILES, gfx.TILE_CHARS, ROWS_PER_CHAR), dtype=np.uint8)
    sheet_screen = np.zeros((TILES, gfx.TILE_CHARS), dtype=np.uint8)
    sheet_color = np.zeros((TILES, gfx.TILE_CHARS), dtype=np.uint8)

    for b, (py, px) in zip(blocks, places):
        if b.kind == "wang":
            art = wang_pixels(source, b, grounds)
        else:
            art = composite(source, b, block_pixels(source, b, palette), grounds)
        pixels, screen, color = encode(source, b, art, bg)
        for r in range(b.h):
            for c in range(b.w):
                slot = (py + r) * SHEET_COLS + px + c
                sheet_pixels[slot] = pixels[r * b.w + c]
                sheet_screen[slot] = screen[r * b.w + c]
                sheet_color[slot] = color[r * b.w + c]

    return sheet_pixels, sheet_screen, sheet_color, bg, blocks, places, rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("source", help="the .tiles file")
    p.add_argument("-o", "--out", default=".", help="directory for colors/screen/pixels.bin and area.acme")
    p.add_argument("--sheet", default=None, help="where to write the preview PNG; default alongside the source")
    p.add_argument("--zoom", type=int, default=2, help="preview magnification")
    p.add_argument("--palette", default="colodore", help="colodore, pepto, or a VICE .vpl path")
    a = p.parse_args()
    gfx.configure(a.palette)

    sheet_pixels, sheet_screen, sheet_color, bg, blocks, places, rows = compile_tiles(a.source)
    index = np.zeros((rows, SHEET_COLS), dtype=np.int64)
    used = 0
    for b, (py, px) in zip(blocks, places):
        for r in range(b.h):
            for c in range(b.w):
                index[py + r, px + c] = (py + r) * SHEET_COLS + px + c
                used += 1

    gfx.write_tileset(a.out, sheet_pixels, sheet_screen, sheet_color, bg)
    sheet = a.sheet or os.path.splitext(a.source)[0] + "-sheet.png"
    gfx.render(index, sheet_pixels, sheet_screen, sheet_color, bg, zoom=a.zoom).save(sheet)

    slots = rows * SHEET_COLS
    print(f"{a.source}: {len(blocks)} blocks, {used} tiles in {slots} slots of {TILES} "
          f"({slots - used} lost to packing, {TILES - slots} free)")
    for b, (py, px) in zip(blocks, places):
        # Where a block landed, because a map has to name slots and nothing else says which they are.  A block is a
        # rectangle in the sheet, so its tile (r, c) is at base + r*8 + c -- not at consecutive slots.  A wang set's
        # sixteen are in corner order, so the tile for corners nw ne sw se is base + (nw*8+ne*4+sw*2+se as r,c).
        base = py * SHEET_COLS + px
        shape = "" if b.w * b.h == 1 else f" + r*{SHEET_COLS}+c for {b.h}x{b.w}"
        print(f"  {b.kind:7} {b.name:<20} {b.w}x{b.h}  slot {base}{shape}")
    print(f"{a.out}/: colors.bin, screen.bin, pixels.bin, ground.bin, area.acme")
    print(f"{sheet}: the sheet, {SHEET_COLS} tiles across")


if __name__ == "__main__":
    main()
