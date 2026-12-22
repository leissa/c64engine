#!/usr/bin/env python3
"""Convert a gridded sprite sheet into a .tiles source, so any pixel art can become a tileset.

This is the third way into the tileset format, next to tools/mktiles.py, which compiles authored text, and
tools/img2area.py, which harvests a scene image.
All three end at the same three .bin files.
It is the one meant for generated art: ask an image model for a top-down tile sheet on a strict grid, and this cuts it.

It emits .tiles text rather than bytes on purpose.
The format is one character per multicolor pixel, which is exactly what a quantized tile is, so the conversion is
lossless from here on -- and what comes out stays editable, mixes with hand-drawn blocks and generated wang sets, and
diffs.
Generated sheets want that: expect to touch the result up by hand.

A 16x16 source tile becomes one 24x16 C64 tile, which is 12 multicolor pixels by 16 rows.
The fit is better than it looks: a 24x16 C64 tile is very close to square on screen, so a square source tile arrives
undistorted, and the 16 -> 12 horizontal squash is a 4:3 resample that blends every contour instead of stepping it.

Two things decide whether the result is any good, and both cut against a literal conversion:

  - **let the contours anti-alias.**  The box filter averages across that 4:3 boundary, and the per-cell solver
    then spends one of its three colours on the intermediate tone.  Nearest-neighbour resampling throws exactly
    that away and is the difference between a readable tile and a stepped one.
  - **do not insist on the source colours.**  The VIC has sixteen and the source was not drawn against them.
    What carries a tile at this size is its value structure, so --chroma below 1 weights lightness over hue and
    generally reads better than a faithful-but-muddy match.  --colors exists for the opposite case and should be
    used sparingly.

A char cell gets the shared %00 plus three colours, so --bg matters more than anything else.
`auto` picks the colour present in the most cells -- normally the field the area is made of -- which is what leaves
room for two terrains to meet in one cell and what makes flat tiles immune to the sprite-pointer glitch.
So a sheet with one dominant field colour per biome converts far better than one without: say so in the prompt.

Transparency becomes '_', which mktiles fills with the block's ground.
So a sheet cut into objects composites onto whatever terrain you place it on, which is what the opaque-tile engine
needs.
An alpha channel is always honoured; a sheet of objects on a flat backdrop wants --key auto, which takes the most
common border colour as the key.

  tools/sheet2tiles.py sheet.png --cell 16x16 -o assets/tiles/village.tiles
  tools/sheet2tiles.py sheet.png --cell 16x16 --chroma 0.7        # favour shape over hue
  tools/sheet2tiles.py sheet.png --cell 16x16 --region 2,3 8x6    # a patch of the sheet, in cells
  tools/sheet2tiles.py sheet.png --cell 16x16 --object 0,0 2x2 house --object 0,2 1x1 bush
  tools/mktiles.py assets/tiles/village.tiles -o .                # then compile it like any other tileset
"""
import argparse
import os
import sys
from collections import Counter

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx

# One character per palette entry, in VIC order, chosen to be mnemonic and visually distinct in a text editor.
CHARS = ".WrcpgbyoNRDKGBL"
TRANSPARENT = "_"
FILTERS = {"box": Image.BOX, "lanczos": Image.LANCZOS,
           "bilinear": Image.BILINEAR, "nearest": Image.NEAREST}


def parse_pair(text, sep="x"):
    a, b = text.split(sep)
    return int(a), int(b)


def load(path, key):
    """Load the sheet as RGB plus an opacity mask, taking the mask from alpha or from a key colour."""
    im = Image.open(path)
    if im.mode in ("RGBA", "LA") or "transparency" in im.info:
        im = im.convert("RGBA")
        rgba = np.asarray(im, dtype=np.uint8)
        return rgba[..., :3], rgba[..., 3] >= 128
    rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
    if key == "none":
        return rgb, np.ones(rgb.shape[:2], dtype=bool)
    if key == "auto":
        # Sheets without alpha use a key colour, and the honest way to find it is the most common colour along the
        # border -- the interior is art, the border is whatever the sheet was drawn on.
        edge = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
        common = Counter(map(tuple, edge)).most_common(1)[0][0]
    else:
        common = tuple(int(v, 0) for v in key.split(","))
    return rgb, ~(rgb == np.array(common, dtype=np.uint8)).all(-1)


def pick_background(blocks, allowed):
    """Choose the shared %00 as the colour present in the most char cells, not the one with the least error.

    Minimising quantization error is the wrong question for flat art: a cell with three colours fits whatever %00
    is, so every candidate scores the same and the choice falls to a tie-break.  What %00 actually buys is a free
    colour in every cell it appears in, so the colour to pick is the most widespread one -- which on a tileset is
    the field the biome is made of.  That is also what makes a flat tile immune to the sprite-pointer glitch.
    """
    seen = Counter()
    for rgb, mask in blocks:
        near = ((gfx.oklab(rgb)[:, :, None, :] - gfx.PALETTE_LAB[None, None, :, :]) ** 2).sum(-1).argmin(-1)
        h, w = near.shape
        cells = (np.where(mask, near, -1)
                 .reshape(h // gfx.ROWS_PER_CHAR, gfx.ROWS_PER_CHAR, w // gfx.MC_PER_CHAR, gfx.MC_PER_CHAR)
                 .transpose(0, 2, 1, 3).reshape(-1, gfx.CELL_PIXELS))
        for cell in cells:
            seen.update(set(int(v) for v in cell if v in allowed))
    return max(allowed, key=lambda c: (seen[c], -c))


def cell_grid(shape, cell, offset, spacing, region):
    """The pixel origin of every grid cell to convert."""
    (cw, ch), (ox, oy), (sx, sy) = cell, offset, spacing
    h, w = shape
    cols = max(0, (w - ox + sx) // (cw + sx))
    rows = max(0, (h - oy + sy) // (ch + sy))
    if region:
        (r0, c0), (rw, rh) = region
        rows_range = range(r0, min(rows, r0 + rh))
        cols_range = range(c0, min(cols, c0 + rw))
    else:
        rows_range, cols_range = range(rows), range(cols)
    return [(r, c, ox + c * (cw + sx), oy + r * (ch + sy)) for r in rows_range for c in cols_range]


def quantize(rgb, opaque, bg, allowed):
    """Quantize one block to multicolor pixel palette indices, ignoring what transparency covers.

    Returns an (h, w) array of palette indices with -1 where the block is transparent.
    """
    cells = gfx.cell_pixels(rgb)
    dist = gfx.cell_distances(cells)

    # A transparent pixel must not pull the cell's three colours towards whatever the sheet has under it, so it
    # costs the same whichever triple is chosen.
    h, w, _ = rgb.shape
    mask = (opaque.reshape(h // gfx.ROWS_PER_CHAR, gfx.ROWS_PER_CHAR, w // gfx.MC_PER_CHAR, gfx.MC_PER_CHAR)
                  .transpose(0, 2, 1, 3)
                  .reshape(-1, gfx.CELL_PIXELS))
    dist = np.where(mask[:, :, None], dist, 0.0)

    best, _ = gfx.solve_cells(dist, bg, allowed)
    colors, codes = gfx.encode_cells(cells, dist, best, bg, w // gfx.MC_PER_CHAR, 0.0)

    quad = np.concatenate([np.full((len(colors), 1), bg), colors], axis=1)
    idx = np.take_along_axis(quad, codes, axis=1)
    idx = np.where(mask, idx, -1)
    return (idx.reshape(h // gfx.ROWS_PER_CHAR, w // gfx.MC_PER_CHAR, gfx.ROWS_PER_CHAR, gfx.MC_PER_CHAR)
               .transpose(0, 2, 1, 3)
               .reshape(h, w))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("sheet")
    p.add_argument("-o", "--out", default=None, help="the .tiles file to write; default stdout")
    p.add_argument("--cell", default="16x16", help="source cell size in pixels, e.g. 16x16")
    p.add_argument("--offset", default="0,0", help="pixel offset of the first cell")
    p.add_argument("--spacing", default="0,0", help="pixel gap between cells")
    p.add_argument("--region", nargs=2, default=None, metavar=("R,C", "WxH"),
                   help="convert only this rectangle of cells")
    p.add_argument("--object", action="append", nargs=3, default=[], metavar=("R,C", "WxH", "NAME"),
                   help="group cells into one object block; repeatable")
    p.add_argument("--key", default="none",
                   help="transparent colour: none (the default -- a terrain sheet is opaque), auto, or R,G,B")
    p.add_argument("--bg", default="auto", help="palette index of the shared %%00, or auto")
    p.add_argument("--colors", default=None, help="comma separated palette indices the tileset may use")
    p.add_argument("--palette", default="colodore", help="colodore, pepto, or a VICE .vpl path")
    p.add_argument("--chroma", type=float, default=1.0,
                   help="weight on Oklab a/b against L; below 1 favours value structure over faithful hue")
    p.add_argument("--filter", default="box", choices=("box", "lanczos", "bilinear", "nearest"),
                   help="resample filter; box anti-aliases contours, nearest steps them")
    p.add_argument("--name", default="t", help="prefix for the generated block names")
    a = p.parse_args()
    gfx.configure(a.palette, a.chroma)

    cell, offset, spacing = parse_pair(a.cell), parse_pair(a.offset, ","), parse_pair(a.spacing, ",")
    region = (parse_pair(a.region[0], ","), parse_pair(a.region[1])) if a.region else None
    allowed = sorted(int(v, 0) for v in a.colors.split(",")) if a.colors else list(range(16))

    rgb, opaque = load(a.sheet, a.key)
    grid = cell_grid(rgb.shape[:2], cell, offset, spacing, region)
    if not grid:
        raise SystemExit(f"{a.sheet}: no cells -- check --cell, --offset and --spacing against the image size")

    # Objects claim their cells first; whatever is left over becomes one 1x1 block each.
    claimed, blocks = {}, []
    for origin, size, name in a.object:
        (r0, c0), (w, h) = parse_pair(origin, ","), parse_pair(size)
        blocks.append((name, r0, c0, w, h))
        for dr in range(h):
            for dc in range(w):
                claimed[(r0 + dr, c0 + dc)] = name
    for r, c, _, _ in grid:
        if (r, c) not in claimed:
            blocks.append((f"{a.name}_{r:02}_{c:02}", r, c, 1, 1))

    origin = {(r, c): (x, y) for r, c, x, y in grid}
    cw, ch = cell

    def block_rgb(r0, c0, w, h):
        """Stitch a block's cells together, then squash onto the multicolor grid."""
        out = np.zeros((h * ch, w * cw, 3), dtype=np.uint8)
        mask = np.zeros((h * ch, w * cw), dtype=bool)
        for dr in range(h):
            for dc in range(w):
                if (r0 + dr, c0 + dc) not in origin:
                    continue
                x, y = origin[(r0 + dr, c0 + dc)]
                out[dr * ch:(dr + 1) * ch, dc * cw:(dc + 1) * cw] = rgb[y:y + ch, x:x + cw]
                mask[dr * ch:(dr + 1) * ch, dc * cw:(dc + 1) * cw] = opaque[y:y + ch, x:x + cw]
        target = (w * gfx.MC_PER_TILE, h * gfx.ROWS_PER_TILE)
        small = np.asarray(Image.fromarray(out).resize(target, FILTERS[a.filter]), dtype=np.uint8)
        # Nearest for the mask: averaging opacity would leave half-transparent pixels there is no way to store.
        smask = np.asarray(Image.fromarray(mask.astype(np.uint8) * 255).resize(target, Image.NEAREST)) >= 128
        return small, smask

    prepared = [(name, r, c, w, h) + block_rgb(r, c, w, h) for name, r, c, w, h in blocks]
    prepared = [b for b in prepared if b[6].any()]          # drop the cells that were entirely transparent
    if not prepared:
        raise SystemExit(f"{a.sheet}: every cell was transparent -- check --key")

    # One background for the whole sheet, because the hardware has one for the whole screen.
    bg = pick_background([(b[5], b[6]) for b in prepared], allowed) if a.bg == "auto" else int(a.bg)

    art = [(name, w, h, quantize(small, smask, bg, allowed)) for name, r, c, w, h, small, smask in prepared]

    used = sorted({int(v) for _, _, _, idx in art for v in np.unique(idx) if v >= 0} | {bg})
    lines = [f"# Generated by tools/sheet2tiles.py from {os.path.basename(a.sheet)}.",
             "# Transparency became '_', so a block composites onto the ground it is placed on; add 'on <ground>'",
             "# to any block that needs one.  Everything here is ordinary .tiles source and meant to be edited.",
             "", "palette"]
    lines += [f"    {CHARS[i]}  {gfx.COLOR_NAMES[i]}" for i in used]
    lines += ["", f"background {CHARS[bg]}", ""]
    for name, w, h, idx in art:
        lines.append(f"object {name} {w}x{h}" if (w, h) != (1, 1) else f"tile {name}")
        for row in idx:
            lines.append("    " + "".join(TRANSPARENT if v < 0 else CHARS[v] for v in row))
        lines.append("")

    text = "\n".join(lines)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
        print(f"{a.out}: {len(art)} blocks, {sum(w * h for _, w, h, _ in art)} tiles, "
              f"background {gfx.COLOR_NAMES[bg]}, {len(used)} colours")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
