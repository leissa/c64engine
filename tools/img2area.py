#!/usr/bin/env python3
"""Convert a generated scene image into an area: map.bin plus the colors/screen/pixels tileset it indexes.

The engine's four area files are authored assets with no generator behind them, and this is the on-ramp that makes
generated art into one: an image goes in, the four files and a preview PNG come out.

Three lossy steps happen in a row and each one is worth seeing separately, which is what the previews are for:

  1. resample     the image to the area's multicolor grid -- TILE_COLS*4 = 12 multicolor pixels by TILE_ROWS*8 = 16
                  rows per tile.  A multicolor pixel is two C64 pixels wide, so the grid is anisotropic and the
                  resample has to squash by two horizontally or the result comes out stretched on the C64.
  2. quantize     each 4x8 multicolor pixel char cell to the shared background color plus three of the VIC's 16.
                  Solved exactly, by trying all C(16,3) = 560 triples against the cell's 32 pixels in Oklab.
  3. reduce       the cut tiles to TILES = 128 distinct ones, by k-means over the rendered tiles.  This is the step
                  that hurts on organic art, because a scene that never repeats has no tiles to share.

The %11 preference from README.md is free here, so it is applied: within a cell the most-used color goes to %11, so
the cells a sprite pointer can spoil lose their least-used color rather than their dominant one.

  tools/img2area.py assets/forest.jpg --cols 32          # the image is the whole area
  tools/img2area.py assets/forest.jpg --cols 13          # ... one screen wide, wrapped to fill the area
  tools/img2area.py assets/ice.jpg --bg auto             # let it pick the shared background color
  tools/img2area.py assets/forest.jpg -o /tmp/forest     # write the four files somewhere other than the tree
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx
from c64gfx import (AREA_COLS, AREA_ROWS, TILE_COLS, TILE_CHARS, TILES,
                    MC_PER_CHAR, ROWS_PER_CHAR, MC_PER_TILE, ROWS_PER_TILE)



def resample(path, cols, rows, resample_filter):
    """Load the image and squash it onto the area's multicolor grid, preserving the picture's aspect on screen."""
    im = Image.open(path).convert("RGB")
    return np.asarray(im.resize((cols * MC_PER_TILE, rows * ROWS_PER_TILE), resample_filter), dtype=np.uint8)


def pick_background(cells, allowed, sample=8):
    """Try every allowed palette entry as the shared %00 and keep the cheapest, on every `sample`-th cell."""
    dist = gfx.cell_distances(cells[::sample])
    costs = {bg: gfx.solve_cells(dist, bg, allowed)[1] for bg in allowed}
    return min(costs, key=costs.get), costs


def tile_features(pixels, screen, color, bg):
    """Render each tile to Oklab, so tiles are clustered by how they look rather than by their bytes."""
    n = len(pixels)
    bgs = np.full((n, TILE_CHARS), bg)
    lut = np.stack([bgs, screen >> 4, screen & 15, color & 15], axis=-1).astype(np.int64)   # (n, chars, 4)
    code = np.stack([(pixels >> (6 - 2 * mc)) & 3 for mc in range(MC_PER_CHAR)], axis=-1)  # (n, chars, rows, mc)
    idx = np.take_along_axis(lut[:, :, None, :], code.reshape(n, TILE_CHARS, -1)[:, :, None, :], axis=3)
    return gfx.PALETTE_LAB[idx.reshape(n, -1)].reshape(n, -1)


def reduce_tiles(feat, limit):
    """k-means the tiles down to `limit`, deterministically: farthest-point init, then Lloyd, then snap to medoids.

    Returns the index of the representative tile for every input tile.
    """
    n = len(feat)
    if n <= limit:
        return np.arange(n)

    seeds = [int(np.argmax((feat ** 2).sum(1)))]        # deterministic start: the most extreme tile
    d = ((feat - feat[seeds[0]]) ** 2).sum(1)
    while len(seeds) < limit:
        seeds.append(int(np.argmax(d)))
        d = np.minimum(d, ((feat - feat[seeds[-1]]) ** 2).sum(1))
    centers = feat[seeds].copy()

    for _ in range(12):
        assign = np.argmin(((feat[:, None, :] - centers[None, :, :]) ** 2).sum(-1), axis=1)
        for k in range(limit):
            members = feat[assign == k]
            if len(members):
                centers[k] = members.mean(0)

    # A centroid is an average and not a real tile, so snap each cluster to the member closest to it.
    rep = np.zeros(limit, dtype=np.int64)
    for k in range(limit):
        members = np.flatnonzero(assign == k)
        if not len(members):
            members = np.arange(n)
        rep[k] = members[np.argmin(((feat[members] - centers[k]) ** 2).sum(1))]
    return rep[assign]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("image")
    p.add_argument("-o", "--out", default=".", help="directory for map.bin and the three tileset files")
    p.add_argument("--cols", type=int, default=AREA_COLS, help="how many tiles wide the image maps to")
    p.add_argument("--rows", type=int, default=None, help="... and tall; default keeps the picture's aspect")
    p.add_argument("--bg", default="0", help="palette index of the shared %%00 color, or 'auto'")
    p.add_argument("--filter", default="box", choices=("box", "lanczos", "bilinear"),
                   help="resample filter; box averages and so costs a cell fewer colors")
    p.add_argument("--palette", default="colodore",
                   help="colodore, pepto, or the path to a VICE .vpl -- match whatever VICE displays")
    p.add_argument("--colors", default=None,
                   help="comma separated palette indices the area may use, e.g. a biome's palette; default all 16")
    p.add_argument("--chroma", type=float, default=1.0,
                   help="weight on Oklab a/b against L; above 1 keeps hue, below 1 keeps shape")
    p.add_argument("--dither", type=float, default=0.0,
                   help="0 to 1, ordered dithering between the two nearest of a cell's four colors")
    p.add_argument("--preview", default=None, help="prefix for the preview PNGs; default alongside the image")
    a = p.parse_args()

    gfx.configure(a.palette, a.chroma)
    filt = {"box": Image.BOX, "lanczos": Image.LANCZOS, "bilinear": Image.BILINEAR}[a.filter]
    src = Image.open(a.image)
    # A multicolor pixel is two C64 pixels wide, so equal-area on screen means half as many columns as rows per tile.
    rows = a.rows or max(1, round(a.cols * MC_PER_TILE * 2 * src.height / src.width / ROWS_PER_TILE))
    grid = resample(a.image, a.cols, rows, filt)
    print(f"{a.image}: {src.width}x{src.height} -> {a.cols}x{rows} tiles "
          f"({grid.shape[1]}x{grid.shape[0]} multicolor pixels)")

    allowed = sorted(int(v, 0) for v in a.colors.split(",")) if a.colors else list(range(len(gfx.PALETTE)))
    if len(allowed) < 4:
        raise SystemExit("--colors needs at least four entries: the background plus a cell's three")

    cells = gfx.cell_pixels(grid)
    if a.bg == "auto":
        bg, costs = pick_background(cells, allowed)
        lo = min(costs.values())
        ranked = ", ".join(f"{i}:{c / lo:.2f}" for i, c in sorted(costs.items(), key=lambda t: t[1])[:4])
        print(f"background: {bg} (relative cost of the best four -- {ranked})")
    else:
        bg = int(a.bg)

    dist = gfx.cell_distances(cells)
    best, _ = gfx.solve_cells(dist, bg, allowed)
    colors, codes = gfx.encode_cells(cells, dist, best, bg, a.cols * TILE_COLS, a.dither)
    pixels, screen, color = gfx.cut_tiles(colors, codes, a.cols, rows)

    feat = tile_features(pixels, screen, color, bg)
    keys = [bytes(pixels[i]) + bytes(screen[i]) + bytes(color[i]) for i in range(len(pixels))]
    print(f"tiles: {a.cols * rows} cut, {len(set(keys))} distinct")

    rep = reduce_tiles(feat, TILES)
    used = sorted(set(int(r) for r in rep))
    remap = {t: i for i, t in enumerate(used)}
    index = np.array([remap[int(r)] for r in rep], dtype=np.uint8).reshape(rows, a.cols)
    err = np.sqrt(((feat - feat[rep]) ** 2).sum(1) / (MC_PER_TILE * ROWS_PER_TILE)).mean()
    print(f"tileset: {len(used)} of {TILES} slots used, mean Oklab error from the reduction {err:.4f}")

    # The engine's map is always AREA_COLS x AREA_ROWS, so an image that covers less of it is wrapped to fill.
    area = index[np.arange(AREA_ROWS)[:, None] % rows, np.arange(AREA_COLS)[None, :] % a.cols]
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "map.bin"), "wb") as f:
        f.write(area.tobytes())
    gfx.write_tileset(a.out, pixels[used], screen[used], color[used])
    print(f"{a.out}/: map.bin ({area.size} bytes) + colors/screen/pixels.bin")

    prefix = a.preview or os.path.splitext(a.image)[0]
    identity = np.arange(a.cols * rows).reshape(rows, a.cols)
    gfx.render(identity, pixels, screen, color, bg).save(f"{prefix}-quant.png")
    gfx.render(area, pixels[used], screen[used], color[used], bg).save(f"{prefix}-area.png")
    print(f"{prefix}-quant.png: the image quantized, before the tile budget")
    print(f"{prefix}-area.png: the {AREA_COLS}x{AREA_ROWS} area as the engine would show it")


if __name__ == "__main__":
    main()
