#!/usr/bin/env python3
"""The C64 multicolor bitmap format the engine's tileset files are in, shared by the tools that write them.

This module owns the byte layout and nothing else owns it, because that is the part that must not drift between
tools/img2area.py (scene images) and tools/mktiles.py (authored text tilesets).  See README.md's Tile-Copying
section for the layout, and src/lib/mem.acme for where the planes land.

The three tileset files are plane-major -- TILE_<what> + char*TILES + tile -- so all TILES bytes for char 0 come
first, then char 1, and so on.  pixels.bin has eight planes per char, one per pixel row.
"""
import itertools

import numpy as np
from PIL import Image

AREA_COLS = AREA_ROWS = 32                  # AREA_COLS / AREA_ROWS in src/config.acme
TILE_COLS, TILE_ROWS = 3, 2                 # TILE_COLS / TILE_ROWS in src/config.acme
TILE_CHARS = TILE_COLS * TILE_ROWS
TILES = 128                                 # TILES in src/config.acme -- the tileset's capacity

MC_PER_CHAR = 4                             # multicolor pixels across one char
ROWS_PER_CHAR = 8
MC_PER_TILE = TILE_COLS * MC_PER_CHAR       # 12
ROWS_PER_TILE = TILE_ROWS * ROWS_PER_CHAR   # 16
CELL_PIXELS = MC_PER_CHAR * ROWS_PER_CHAR   # 32

# Pepto has two palettes and they are not interchangeable: the 1999 one derived on pepto.de/projects/colorvic/, which
# VICE ships as pepto-pal.vpl, and the 2016 revision (colodore.com) with the corrected saturation and gamma.
# Which one to work against is whichever VICE is configured to display, because a preview is only worth anything if
# it can be compared against a -exitscreenshot capture.
PALETTES = {
    "colodore": [(0x00, 0x00, 0x00), (0xff, 0xff, 0xff), (0x81, 0x33, 0x38), (0x75, 0xce, 0xc8),
                 (0x8e, 0x3c, 0x97), (0x56, 0xac, 0x4d), (0x2e, 0x2c, 0x9b), (0xed, 0xf1, 0x71),
                 (0x8e, 0x50, 0x29), (0x55, 0x38, 0x00), (0xc4, 0x6c, 0x71), (0x4a, 0x4a, 0x4a),
                 (0x7b, 0x7b, 0x7b), (0xa9, 0xff, 0x9f), (0x70, 0x6d, 0xeb), (0xb2, 0xb2, 0xb2)],
    "pepto":    [(0x00, 0x00, 0x00), (0xff, 0xff, 0xff), (0x68, 0x37, 0x2b), (0x70, 0xa4, 0xb2),
                 (0x6f, 0x3d, 0x86), (0x58, 0x8d, 0x43), (0x35, 0x28, 0x79), (0xb8, 0xc7, 0x6f),
                 (0x6f, 0x4f, 0x25), (0x43, 0x39, 0x00), (0x9a, 0x67, 0x59), (0x44, 0x44, 0x44),
                 (0x6c, 0x6c, 0x6c), (0x9a, 0xd2, 0x84), (0x6c, 0x5e, 0xb5), (0x95, 0x95, 0x95)],
}

# The sixteen colors as src/lib/vic.acme names them, so a tileset source and the engine share one vocabulary.
COLOR_NAMES = ["BLACK", "WHITE", "RED", "CYAN", "PURPLE", "GREEN", "BLUE", "YELLOW",
               "ORANGE", "BROWN", "LIGHT_RED", "DARK_GREY", "GREY", "LIGHT_GREEN", "LIGHT_BLUE", "LIGHT_GREY"]

# The VIC has only nine brightness steps for its sixteen colors, so seven of them come in equal-luma pairs
# (codebase64's base:luma.gif).  A pair checkerboards into a clean intermediate hue with no brightness flicker,
# which is the cheapest way to widen a cell past its four colors.
LUMA = [0, 8, 2, 6, 3, 5, 1, 7, 3, 1, 5, 2, 4, 7, 4, 6]

PALETTE = np.array(PALETTES["colodore"], dtype=np.float64)
CHROMA = 1.0    # weight on Oklab's a/b against L; above 1 keeps hue at the cost of lightness


def oklab(rgb):
    """sRGB bytes to Oklab, so color distance is roughly perceptual rather than roughly nothing."""
    c = np.asarray(rgb, dtype=np.float64) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    l = np.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m = np.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = np.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    return np.stack([0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
                     CHROMA * (1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s),
                     CHROMA * (0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)], axis=-1)


PALETTE_LAB = oklab(PALETTE)


def read_vpl(path):
    """Read a VICE palette file -- comments, then sixteen lines of hex red/green/blue."""
    rgb = []
    for line in open(path):
        line = line.split("#")[0].split()
        if len(line) >= 3:
            rgb.append(tuple(int(v, 16) for v in line[:3]))
    if len(rgb) < 16:
        raise SystemExit(f"{path}: found {len(rgb)} colors, expected 16")
    return rgb[:16]


def configure(palette="colodore", chroma=1.0):
    """Fix the palette and the chroma weight before anything measures a distance against them."""
    global PALETTE, PALETTE_LAB, CHROMA
    CHROMA = chroma
    PALETTE = np.array(PALETTES.get(palette) or read_vpl(palette), dtype=np.float64)
    PALETTE_LAB = oklab(PALETTE)


def order_by_use(idx, codes, bg):
    """Order a cell's three free colors by use so that the most-used lands in %11.

    A char cell that a sprite pointer can spoil then loses its least important color rather than its main one --
    the "give priority to colour %11" advice in README.md, applied without the author having to think about it.
    Takes and returns codes in 0..3 with 0 = %00 = bg; `idx` is (cells, 3) palette indices for codes 1..3.
    """
    n = len(idx)
    counts = np.stack([(codes == c).sum(1) for c in (1, 2, 3)], axis=1)
    order = np.argsort(-counts, axis=1, kind="stable")          # most-used first
    colors = np.take_along_axis(idx, order, axis=1)[:, ::-1]     # ... so reversed puts it last, i.e. in %11
    remap = np.zeros((n, 4), dtype=np.int64)
    np.put_along_axis(remap[:, 1:], order[:, ::-1], np.arange(1, 4)[None, :].repeat(n, 0), axis=1)
    return colors, remap[np.arange(n)[:, None], codes]


def cut_tiles(colors, codes, cols, rows):
    """Cut solved char cells into tiles, in the engine's char order: char = tile_row*TILE_COLS + tile_col.

    `colors` is (cells, 3) palette indices for %01/%10/%11 and `codes` is (cells, 32) in 0..3, both in row-major
    char order over a cols*TILE_COLS by rows*TILE_ROWS grid of cells.
    """
    cell_cols = cols * TILE_COLS
    colors = colors.reshape(rows * TILE_ROWS, cell_cols, 3)
    codes = codes.reshape(rows * TILE_ROWS, cell_cols, ROWS_PER_CHAR, MC_PER_CHAR)

    pixels = np.zeros((rows, cols, TILE_CHARS, ROWS_PER_CHAR), dtype=np.uint8)
    screen = np.zeros((rows, cols, TILE_CHARS), dtype=np.uint8)
    color = np.zeros((rows, cols, TILE_CHARS), dtype=np.uint8)
    for char in range(TILE_CHARS):
        cr, cc = divmod(char, TILE_COLS)
        c = colors[cr::TILE_ROWS, cc::TILE_COLS]
        k = codes[cr::TILE_ROWS, cc::TILE_COLS]
        pixels[:, :, char, :] = (k[..., 0] << 6) | (k[..., 1] << 4) | (k[..., 2] << 2) | k[..., 3]
        screen[:, :, char] = (c[..., 0] << 4) | c[..., 1]      # %01 in the high nibble, %10 in the low
        color[:, :, char] = c[..., 2]                           # %11, into color RAM
    n = rows * cols
    return pixels.reshape(n, TILE_CHARS, ROWS_PER_CHAR), screen.reshape(n, TILE_CHARS), color.reshape(n, TILE_CHARS)


def tile_colors(pixels, screen, color, bg):
    """Expand tiles back to per-multicolor-pixel palette indices: (tiles, 16, 12)."""
    n = len(pixels)
    lut = np.stack([np.full((n, TILE_CHARS), bg), screen >> 4, screen & 15, color & 15], axis=-1).astype(np.int64)
    code = np.stack([(pixels >> (6 - 2 * mc)) & 3 for mc in range(MC_PER_CHAR)], axis=-1)   # (n, chars, rows, mc)
    idx = np.take_along_axis(lut[:, :, None, :], code.reshape(n, TILE_CHARS, -1)[:, :, None, :], axis=3)
    idx = idx.reshape(n, TILE_CHARS, ROWS_PER_CHAR, MC_PER_CHAR)
    out = np.zeros((n, ROWS_PER_TILE, MC_PER_TILE), dtype=np.int64)
    for char in range(TILE_CHARS):
        cr, cc = divmod(char, TILE_COLS)
        out[:, cr * ROWS_PER_CHAR:(cr + 1) * ROWS_PER_CHAR, cc * MC_PER_CHAR:(cc + 1) * MC_PER_CHAR] = idx[:, char]
    return out


def render(area, pixels, screen, color, bg, zoom=1):
    """Render a (rows, cols) arrangement of tile indices to a PNG at C64 resolution.

    One multicolor pixel is two C64 pixels wide, so the image comes out twice as wide as the multicolor grid.
    """
    area = np.asarray(area)
    rows, cols = area.shape
    flat = tile_colors(pixels, screen, color, bg)[area.reshape(-1)]
    img = (flat.reshape(rows, cols, ROWS_PER_TILE, MC_PER_TILE)
               .transpose(0, 2, 1, 3)
               .reshape(rows * ROWS_PER_TILE, cols * MC_PER_TILE))
    out = Image.fromarray(PALETTE[img].astype(np.uint8))
    return out.resize((cols * MC_PER_TILE * 2 * zoom, rows * ROWS_PER_TILE * zoom), Image.NEAREST)


def write_planes(path, values, planes):
    """Write one of the engine's plane files: plane-major, TILES bytes per plane, padded to the full capacity."""
    if len(values) > TILES:
        raise SystemExit(f"{path}: {len(values)} tiles, but TILES is {TILES}")
    out = bytearray(planes * TILES)
    for plane in range(planes):
        out[plane * TILES:plane * TILES + len(values)] = bytes(int(v) for v in values[:, plane])
    with open(path, "wb") as f:
        f.write(out)


def write_tileset(outdir, pixels, screen, color):
    """Write the three tileset files the engine !bin's, in the plane-major order it reads them."""
    import os
    os.makedirs(outdir, exist_ok=True)
    # pixels.bin is char*8*TILES + row*TILES + tile, so the plane index is char*8 + row -- which is what a plain
    # flatten of (tile, char, row) already gives.
    write_planes(os.path.join(outdir, "pixels.bin"), pixels.reshape(len(pixels), -1), TILE_CHARS * ROWS_PER_CHAR)
    write_planes(os.path.join(outdir, "screen.bin"), screen, TILE_CHARS)
    write_planes(os.path.join(outdir, "colors.bin"), color, TILE_CHARS)


# -------------------------------------------------------------------------------------------------------------
# Quantization: choosing a char cell's three free colours and coding its pixels against them.
# -------------------------------------------------------------------------------------------------------------

# A 4x4 Bayer matrix, as thresholds in (0,1).  Both tile dimensions -- 12 multicolor pixels and 16 rows -- are
# multiples of 4, so every tile sees the same dither phase and ordered dithering costs the tile budget nothing.
# Error diffusion would: its noise never repeats, so every dithered tile comes out distinct.
BAYER = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], dtype=np.float64) + 0.5) / 16

def cell_pixels(grid):
    """Regroup the multicolor grid into char cells: (cells, 32, 3) in Oklab, cells in row-major char order."""
    h, w, _ = grid.shape
    return (oklab(grid).reshape(h // ROWS_PER_CHAR, ROWS_PER_CHAR, w // MC_PER_CHAR, MC_PER_CHAR, 3)
                           .transpose(0, 2, 1, 3, 4)
                           .reshape(-1, ROWS_PER_CHAR * MC_PER_CHAR, 3))


def cell_distances(cells):
    """Squared Oklab distance from every multicolor pixel of every char cell to every palette entry."""
    return ((cells[:, :, None, :] - PALETTE_LAB[None, None, :, :]) ** 2).sum(-1)


def solve_cells(dist, bg, allowed=None):
    """Pick the three free colors of every char cell, exactly, by trying all triples against its 32 pixels."""
    n = dist.shape[0]
    d_bg = dist[:, :, bg]
    best_cost = np.full(n, np.inf)
    best = np.zeros((n, 3), dtype=np.int64)
    for triple in itertools.combinations(allowed if allowed is not None else range(len(PALETTE)), 3):
        d = np.minimum(d_bg, np.minimum(dist[:, :, triple[0]],
                                        np.minimum(dist[:, :, triple[1]], dist[:, :, triple[2]])))
        cost = d.sum(1)
        hit = cost < best_cost
        best_cost[hit] = cost[hit]
        best[hit] = triple
    return best, best_cost.sum()


def bayer_thresholds(cell_cols, n):
    """The dither threshold of every multicolor pixel of every cell, laid out to match cell_pixels' ordering."""
    row = np.arange(ROWS_PER_CHAR)[:, None] + (np.arange(n) // cell_cols * ROWS_PER_CHAR)[:, None, None]
    col = np.arange(MC_PER_CHAR)[None, :] + (np.arange(n) % cell_cols * MC_PER_CHAR)[:, None, None]
    return BAYER[row % 4, col % 4].reshape(n, -1)


def encode_cells(cells, dist, best, bg, cell_cols, dither):
    """Code every pixel against its cell's four colors, optionally dithering between the nearest two.

    Returns (colors, codes): colors is (cells, 3) palette indices ordered so the most-used lands in %11, codes is
    (cells, 32) with 0 = %00 = the shared background and 1..3 indexing colors.
    """
    n = len(best)
    quad = np.concatenate([np.full((n, 1), bg), best], axis=1)          # (cells, 4) palette indices
    d = np.take_along_axis(dist, quad[:, None, :], axis=2)              # (cells, 32, 4)

    if dither <= 0:
        codes = d.argmin(2)
    else:
        # Ordered dithering between the two nearest of the cell's four colors: project the pixel onto the line
        # joining them and let the Bayer threshold, rather than the halfway point, decide which side it lands on.
        two = np.argsort(d, axis=2)[:, :, :2]
        pal = np.take_along_axis(np.broadcast_to(quad[:, None, :], d.shape), two, axis=2)
        p0, p1 = PALETTE_LAB[pal[..., 0]], PALETTE_LAB[pal[..., 1]]
        v = p1 - p0
        t = np.divide(((cells - p0) * v).sum(-1), (v * v).sum(-1), out=np.zeros(d.shape[:2]),
                      where=(v * v).sum(-1) > 1e-12).clip(0, 1)
        thr = 0.5 + dither * (bayer_thresholds(cell_cols, n) - 0.5)
        codes = np.take_along_axis(two, (t > thr).astype(np.int64)[..., None], axis=2)[..., 0]

    # Reorder the three free colors by use so that %11 is the dominant one -- a cell whose sprite-pointer byte gets
    # rewritten then loses its least important color rather than its main one.
    counts = np.stack([(codes == c).sum(1) for c in (1, 2, 3)], axis=1)
    order = np.argsort(-counts, axis=1, kind="stable")         # most-used first
    colors = np.take_along_axis(best, order, axis=1)[:, ::-1]   # ... so reversed puts it last, i.e. in %11
    remap = np.zeros((n, 4), dtype=np.int64)
    np.put_along_axis(remap[:, 1:], order[:, ::-1], np.arange(1, 4)[None, :].repeat(n, 0), axis=1)
    return colors, remap[np.arange(n)[:, None], codes]
