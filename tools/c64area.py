#!/usr/bin/env python3
"""Tilesets and areas in the editor's own format, and the export that turns one area into what the engine !bin's.

This is the model behind tools/tatort.py and has no GUI in it, so everything the editor enforces is checkable here.

A tileset is `assets/tilesets/<name>.tileset`, JSON: the shared %00 by name, and per used slot sixteen rows of twelve
hex digits, one VIC colour per multicolor pixel.
Storing colours rather than bit pairs is what makes it editable: which colour lands in %01, %10 or %11 is not the
author's decision but the encoder's, and it is made at export exactly as tools/mktiles.py makes it -- most-used in
%11, so a cell a sprite pointer spoils loses its least important colour.
A tile's `ground` says where actors cannot simply walk: two rows of three characters, one per char cell, `.` for free and
`#` wall, `~` water or `!` hurts for the marked ones.  A tile without it is free, and one tile has one kind of mark, which
is what fits a byte: see ground_byte.
A slot is a sheet position, 8 across like mktiles' sheet, and never moves unless the editor moves it.

An area is `assets/areas/<name>.map`, the 1024 bytes of map.bin as they stand, plus `<name>.area`, JSON naming its
tileset and listing its actors: a type out of assets/actors.types, the sprite's top left corner in units of 2 pixels, and
the direction it starts in, `` to stand still.
The map bytes are slots, so they are only meaningful against that one tileset.

The engine still loads exactly one area from the repo root, so `export` is how an area gets into the build.
Besides the .bin files it writes two that src/engine.acme sources: area.acme, the tileset's %00 as AREA_BACKGROUND, and
placed.acme, the actors.

  tools/c64area.py import-tiles assets/tiles/forest.tiles --name forest   # a .tiles source becomes a tileset
  tools/c64area.py import-map map.bin --name demo --tileset forest        # a map.bin becomes an area
  tools/c64area.py export demo                                            # the area -> *.bin, area.acme, placed.acme
  tools/c64area.py check                                                  # every tileset and area, constraints only
"""
import argparse
import json
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx
from c64gfx import (AREA_COLS, AREA_ROWS, TILE_COLS, TILE_ROWS, TILE_CHARS, TILES,
                    MC_PER_CHAR, ROWS_PER_CHAR, MC_PER_TILE, ROWS_PER_TILE)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TILESET_DIR = os.path.join(ROOT, "assets", "tilesets")
AREA_DIR = os.path.join(ROOT, "assets", "areas")

FORMAT = 1
SHEET_COLS = 8                      # mktiles' SHEET_COLS: a slot is row*8 + col of the sheet
SHEET_ROWS = TILES // SHEET_COLS
FREE_COLORS = 3                     # a char cell's own colours besides the shared %00

# What can be marked on a tile's chars: the letter in the .tileset, and the name.  The position is the engine's GROUND_*
# in src/config.acme, the top two bits of the byte.
GROUND_KINDS = (("#", "wall"), ("~", "water"), ("!", "hurts"))
GROUND_FREE = "."
GROUND_KIND_SHIFT = TILE_CHARS      # below it a bit per char

# The sprite-pointer cells and the visible part of the map, from the tool that already computes them.
import ringcheck                    # noqa: E402  (needs the sys.path above)

MAP_COLS, MAP_ROWS = ringcheck.MAP_COLS, ringcheck.MAP_ROWS


# Where an actor can be, in units: ACTOR_X_LIMIT and ACTOR_Y_* in src/actors.acme, which refuses an export beyond them.
ACTOR_UNIT = 2                      # pixels
ACTOR_X_RANGE, ACTOR_Y_RANGE = (0, 372), (4, 245)
ACTORS_MAX = 128                    # PLACED_MAX in src/lib/mem.acme
# clockwise, "" standing still
DIRECTIONS = {"": "0", "U": "DIR_U", "UR": "DIR_U + DIR_R", "R": "DIR_R", "DR": "DIR_D + DIR_R", "D": "DIR_D",
              "DL": "DIR_D + DIR_L", "L": "DIR_L", "UL": "DIR_U + DIR_L"}


class FormatError(Exception):
    pass


# -------------------------------------------------------------------------------------------------------------
# the engine's sources
# -------------------------------------------------------------------------------------------------------------

def _constant(text, name):
    m = re.search(rf"^{name}\s*=\s*([^;\s]+)", text, re.M)
    return m.group(1) if m else None


def engine_constants(root=ROOT):
    """RING_PHASE from src/config.acme, plus every disagreement with the sizes the tools assume."""
    text = open(os.path.join(root, "src", "config.acme")).read()
    phase = int(_constant(text, "RING_PHASE"), 0)
    mismatches = []
    for name, want in (("TILES", TILES), ("AREA_COLS", AREA_COLS), ("TILE_COLS", TILE_COLS),
                       ("TILE_ROWS", TILE_ROWS)):
        got = _constant(text, name)
        if got is not None and got.isdigit() and int(got) != want:
            mismatches.append(f"{name} is {got} in src/config.acme, the tools assume {want}")
    return {"phase": phase, "mismatches": mismatches}


def engine_color(name, root=ROOT):
    """The VIC colour the constant `name` has in the build, from whichever file src/engine.acme sources; or None.

    The colours come out of exports, area.acme and spr/<set>.acme, so this is what is in the build now, not what an
    open tileset or sprite set says.
    """
    main = open(os.path.join(root, "src", "engine.acme")).read()
    for path in re.findall(r'^\s*!source\s+"([^"]+)"', main, re.M):
        path = os.path.join(root, path)
        value = _constant(open(path).read(), name) if os.path.exists(path) else None
        if value in gfx.COLOR_NAMES:
            return gfx.COLOR_NAMES.index(value)
    return None


# -------------------------------------------------------------------------------------------------------------
# geometry
# -------------------------------------------------------------------------------------------------------------

def char_box(char):
    """The (rows, cols) slices of a tile's char `char`, in the engine's order: char = tile_row*3 + tile_col."""
    cr, cc = divmod(char, TILE_COLS)
    return (slice(cr * ROWS_PER_CHAR, (cr + 1) * ROWS_PER_CHAR), slice(cc * MC_PER_CHAR, (cc + 1) * MC_PER_CHAR))


def char_of(row, col):
    """Which char of a tile a multicolor pixel (row, col) of it lies in."""
    return (row // ROWS_PER_CHAR) * TILE_COLS + col // MC_PER_CHAR


def spoiled_cells(phase):
    """The map char cells (mc, mr) whose %01/%10 come from a sprite pointer byte, with each one's sprite number."""
    out = {}
    for mc, mr in ringcheck.spoiled_cells(phase):
        out[(mc, mr)] = (phase + mc + ringcheck.SCREEN_COLS * mr) % ringcheck.RING - (ringcheck.RING - 8)
    return out


def char_visible(mc, mr):
    """Can map char (mc, mr) ever be on screen, at any camera position the clamp allows?"""
    return ringcheck.visible(mc, mr)


# -------------------------------------------------------------------------------------------------------------
# tilesets
# -------------------------------------------------------------------------------------------------------------

def cell_colors(cell, bg):
    """A char cell's colours besides the background, in order of first appearance -- the order mktiles uses."""
    return [c for c in dict.fromkeys(np.asarray(cell).reshape(-1).tolist()) if c != bg]


def ground_byte(kind, chars):
    """The engine's byte for a tile with GROUND_KINDS[kind] on `chars`: bit n is char n, the kind is above them.

    A tile with nothing marked is 0, whatever the kind.
    """
    bits = sum(1 << c for c in set(chars))
    return bits and bits | kind << GROUND_KIND_SHIFT


def ground_parts(byte):
    """ground_byte backwards: (kind, chars)."""
    return int(byte) >> GROUND_KIND_SHIFT, [c for c in range(TILE_CHARS) if int(byte) >> c & 1]


def ground_rows(byte):
    """The byte as the .tileset spells it."""
    kind, chars = ground_parts(byte)
    text = "".join(GROUND_KINDS[kind][0] if c in chars else GROUND_FREE for c in range(TILE_CHARS))
    return [text[i:i + TILE_COLS] for i in range(0, TILE_CHARS, TILE_COLS)]


def parse_ground(rows, where):
    letters = [k for k, _ in GROUND_KINDS]
    if (not isinstance(rows, list) or len(rows) != TILE_ROWS
            or any(not isinstance(r, str) or len(r) != TILE_COLS for r in rows)
            or not set("".join(rows)) <= {GROUND_FREE, *letters}):
        raise FormatError(f"{where}: ground must be {TILE_ROWS} rows of {TILE_COLS} out of {GROUND_FREE}{''.join(letters)}")
    text = "".join(rows)
    used = set(text) - {GROUND_FREE}
    if len(used) > 1:
        raise FormatError(f"{where}: ground mixes {' and '.join(sorted(used))}, a tile has one kind")
    return ground_byte(letters.index(used.pop()), [c for c, k in enumerate(text) if k != GROUND_FREE]) if used else 0


class Tileset:
    def __init__(self, name, bg, px=None, names=None, ground=None):
        self.name = name
        self.bg = bg
        self.px = (np.full((TILES, ROWS_PER_TILE, MC_PER_TILE), bg, dtype=np.uint8) if px is None
                   else np.asarray(px, dtype=np.uint8).copy())
        self.names = dict(names or {})
        self.ground = (np.zeros(TILES, dtype=np.uint8) if ground is None      # ground_byte per slot
                       else np.asarray(ground, dtype=np.uint8).copy())

    @property
    def path(self):
        return os.path.join(TILESET_DIR, self.name + ".tileset")

    # --- persistence ---------------------------------------------------------------------------------------

    @classmethod
    def load(cls, path):
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            d = json.load(open(path))
        except (OSError, ValueError) as e:
            raise FormatError(f"{path}: {e}")
        if d.get("format") != FORMAT:
            raise FormatError(f"{path}: format {d.get('format')!r}, this tool reads {FORMAT}")
        if d.get("background") not in gfx.COLOR_NAMES:
            raise FormatError(f"{path}: unknown background {d.get('background')!r}")
        ts = cls(name, gfx.COLOR_NAMES.index(d["background"]))
        for key, tile in d.get("tiles", {}).items():
            slot = int(key)
            if not 0 <= slot < TILES:
                raise FormatError(f"{path}: slot {slot} is outside 0..{TILES - 1}")
            rows = tile.get("rows")
            if rows is not None:
                if len(rows) != ROWS_PER_TILE or any(len(r) != MC_PER_TILE for r in rows):
                    raise FormatError(f"{path}: slot {slot} must be {ROWS_PER_TILE} rows of {MC_PER_TILE} hex digits")
                try:
                    ts.px[slot] = [[int(ch, 16) for ch in r] for r in rows]
                except ValueError:
                    raise FormatError(f"{path}: slot {slot} has a character that is not a hex digit")
            if tile.get("name"):
                ts.names[slot] = tile["name"]
            if "ground" in tile:
                ts.ground[slot] = parse_ground(tile["ground"], f"{path}: slot {slot}")
        bad = ts.violations()
        if bad:
            raise FormatError(f"{path}: " + "; ".join(describe_violation(*v) for v in bad[:5]))
        return ts

    def save(self, path=None):
        path = path or self.path
        tiles = {}
        for slot in range(TILES):
            if not self.empty(slot):
                entry = {}
                if slot in self.names:
                    entry["name"] = self.names[slot]
                if self.ground[slot]:
                    entry["ground"] = ground_rows(self.ground[slot])
                entry["rows"] = ["".join(f"{v:x}" for v in row) for row in self.px[slot]]
                tiles[str(slot)] = entry
        doc = {"format": FORMAT, "background": gfx.COLOR_NAMES[self.bg], "tiles": tiles}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(doc, f, indent=1)
            f.write("\n")

    # --- queries -------------------------------------------------------------------------------------------

    def used(self, slot):
        return bool((self.px[slot] != self.bg).any())

    def empty(self, slot):
        """Is there nothing in this slot worth keeping?"""
        return not self.used(slot) and slot not in self.names and not self.ground[slot]

    def cell(self, slot, char):
        return self.px[slot][char_box(char)]

    def violations(self, px=None, bg=None):
        """Every (slot, char, colours) whose cell wants more than three colours besides the background."""
        px = self.px if px is None else px
        bg = self.bg if bg is None else bg
        out = []
        for slot in range(TILES):
            for char in range(TILE_CHARS):
                used = cell_colors(px[slot][char_box(char)], bg)
                if len(used) > FREE_COLORS:
                    out.append((slot, char, used))
        return out

    def cells(self, px=None):
        """(TILES, TILE_CHARS, 32): every char cell's pixels, in the engine's char order."""
        px = self.px if px is None else px
        return (px.reshape(TILES, TILE_ROWS, ROWS_PER_CHAR, TILE_COLS, MC_PER_CHAR)
                  .transpose(0, 1, 3, 2, 4).reshape(TILES, TILE_CHARS, gfx.CELL_PIXELS))

    def immune(self):
        """(TILES, TILE_CHARS): a cell with at most one colour besides %00 puts it in %11 and cannot be spoiled."""
        cells = self.cells().astype(np.int16)
        fg = cells != self.bg
        hi = np.where(fg, cells, -1).max(-1)
        lo = np.where(fg, cells, 99).min(-1)
        return ~fg.any(-1) | (hi == lo)

    # --- encoding ------------------------------------------------------------------------------------------

    def encode(self):
        """The three planes as mktiles writes them, plus the bit pair of every pixel: (pixels, screen, color, codes).

        Byte for byte what mktiles produces from the same pixels: colours in order of first appearance, then
        reordered by use so the most-used sits in %11.  A slot holding nothing but %00 is written as zeros, as
        mktiles leaves the slots it packs nothing into.
        """
        bad = self.violations()
        if bad:
            raise FormatError(f"tileset {self.name}: " + "; ".join(describe_violation(*v) for v in bad[:5]))
        h, w = SHEET_ROWS * ROWS_PER_TILE, SHEET_COLS * MC_PER_TILE
        sheet = self.px.reshape(SHEET_ROWS, SHEET_COLS, ROWS_PER_TILE, MC_PER_TILE).transpose(0, 2, 1, 3).reshape(h, w)
        cells = (sheet.reshape(h // ROWS_PER_CHAR, ROWS_PER_CHAR, w // MC_PER_CHAR, MC_PER_CHAR)
                      .transpose(0, 2, 1, 3).reshape(-1, gfx.CELL_PIXELS).astype(np.int64))
        idx = np.full((len(cells), 3), self.bg, dtype=np.int64)
        codes = np.zeros_like(cells)
        for i, cell in enumerate(cells):
            for k, c in enumerate(cell_colors(cell, self.bg)):
                idx[i, k] = c
                codes[i][cell == c] = k + 1
        colors, codes = gfx.order_by_use(idx, codes, self.bg)
        pixels, screen, color = gfx.cut_tiles(colors, codes, SHEET_COLS, SHEET_ROWS)
        for slot in range(TILES):
            if not self.used(slot):
                pixels[slot] = screen[slot] = color[slot] = 0
        code_sheet = (codes.reshape(h // ROWS_PER_CHAR, w // MC_PER_CHAR, ROWS_PER_CHAR, MC_PER_CHAR)
                           .transpose(0, 2, 1, 3).reshape(h, w))
        tile_codes = (code_sheet.reshape(SHEET_ROWS, ROWS_PER_TILE, SHEET_COLS, MC_PER_TILE)
                                .transpose(0, 2, 1, 3).reshape(TILES, ROWS_PER_TILE, MC_PER_TILE))
        return pixels, screen, color, tile_codes


def describe_violation(slot, char, used):
    names = ", ".join(gfx.COLOR_NAMES[c] for c in used)
    return f"slot {slot} char {char} uses {len(used)} colours besides the background ({names})"


def permutation_for_move(src, dst, slots=TILES):
    """The slot permutation that moves the slots `src` onto `dst` (equal-length lists) and refills what they vacate.

    The tiles displaced from `dst` go to the `src` slots the move left empty, in order, so overlapping rectangles
    work and the result is always a bijection.
    """
    perm = list(range(slots))
    srcset, dstset = set(src), set(dst)
    for s, d in zip(src, dst):
        perm[s] = d
    for d, s in zip([d for d in dst if d not in srcset], [s for s in src if s not in dstset]):
        perm[d] = s
    return perm


# -------------------------------------------------------------------------------------------------------------
# areas
# -------------------------------------------------------------------------------------------------------------

def type_symbol(name):
    """What the engine calls an actor type's number."""
    return "ACTOR_TYPE_" + name.upper()


def check_actor(d, where):
    """An actor's entry, if it is a good one.  Whether its type exists is for tools/c64actor.py to say."""
    if not isinstance(d, dict) or set(d) != {"type", "x", "y", "dir"} or not isinstance(d["type"], str):
        raise FormatError(f"{where}: an actor has a type, x, y and dir")
    for axis, (lo, hi) in (("x", ACTOR_X_RANGE), ("y", ACTOR_Y_RANGE)):
        if type(d[axis]) is not int or not lo <= d[axis] <= hi:
            raise FormatError(f"{where}: {axis} is {d[axis]!r}, not {lo}..{hi}")
    if d["dir"] not in DIRECTIONS:
        raise FormatError(f"{where}: dir is {d['dir']!r}, not one of {', '.join(map(repr, DIRECTIONS))}")
    return d


class Area:
    def __init__(self, name, tileset, tiles=None, actors=()):
        self.name = name
        self.tileset = tileset
        self.actors = [dict(a) for a in actors]     # {"type", "x", "y", "dir"}, in the order of the engine's table
        self.map = (np.zeros((AREA_ROWS, AREA_COLS), dtype=np.uint8) if tiles is None
                    else np.asarray(tiles, dtype=np.uint8).reshape(AREA_ROWS, AREA_COLS).copy())

    @property
    def path(self):
        return os.path.join(AREA_DIR, self.name + ".area")

    @property
    def map_path(self):
        return os.path.join(AREA_DIR, self.name + ".map")

    @classmethod
    def load(cls, path):
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            d = json.load(open(path))
        except (OSError, ValueError) as e:
            raise FormatError(f"{path}: {e}")
        if d.get("format") != FORMAT:
            raise FormatError(f"{path}: format {d.get('format')!r}, this tool reads {FORMAT}")
        map_path = os.path.splitext(path)[0] + ".map"
        data = np.fromfile(map_path, dtype=np.uint8)
        if data.size != AREA_ROWS * AREA_COLS:
            raise FormatError(f"{map_path}: {data.size} bytes, an area is {AREA_ROWS * AREA_COLS}")
        if data.max() >= TILES:
            raise FormatError(f"{map_path}: tile {data.max()} is past the tileset's {TILES} slots")
        actors = d.get("actors", [])
        if not isinstance(actors, list) or len(actors) > ACTORS_MAX:
            raise FormatError(f"{path}: actors must be a list of at most {ACTORS_MAX}")
        return cls(name, d["tileset"], data, [check_actor(a, f"{path}: actor {i}") for i, a in enumerate(actors)])

    def save(self):
        os.makedirs(AREA_DIR, exist_ok=True)
        with open(self.path, "w") as f:
            # an actor a line, which json.dump cannot do
            f.write(f'{{\n "format": {FORMAT},\n "tileset": {json.dumps(self.tileset)}')
            if self.actors:
                f.write(',\n "actors": [\n  ' + ",\n  ".join(map(json.dumps, self.actors)) + "\n ]")
            f.write("\n}\n")
        self.map.tofile(self.map_path)

    def source(self):
        """placed.acme."""
        lines = ["; Generated with map.bin: edit the area in tools/tatort.py and export it.", "; The area's actors.",
                 f"PLACED = {len(self.actors)}", "!macro placed_table .field {"]
        lines += [f"    +placed .field, {a['x']}, {a['y']}, {type_symbol(a['type'])}, {DIRECTIONS[a['dir']]}"
                  for a in self.actors]
        return "\n".join(lines + ["}"]) + "\n"

    def blinking(self, tileset, phase):
        """{(mc, mr): (sprite, visible, blinks)} for every sprite-pointer cell of this area."""
        immune = tileset.immune()
        out = {}
        for (mc, mr), sprite in spoiled_cells(phase).items():
            tile = int(self.map[mr // TILE_ROWS, mc // TILE_COLS])
            char = (mr % TILE_ROWS) * TILE_COLS + mc % TILE_COLS
            out[(mc, mr)] = (sprite, char_visible(mc, mr), not immune[tile, char])
        return out


def list_names(directory, ext):
    if not os.path.isdir(directory):
        return []
    return sorted(os.path.splitext(f)[0] for f in os.listdir(directory) if f.endswith(ext))


# -------------------------------------------------------------------------------------------------------------
# import / export
# -------------------------------------------------------------------------------------------------------------

def import_tiles(source, name):
    """Compile a .tiles source with mktiles and decode it back to colours, keeping mktiles' slots and block names."""
    import mktiles
    pixels, screen, color, bg, blocks, places, _ = mktiles.compile_tiles(source)
    ts = Tileset(name, bg, gfx.tile_colors(pixels, screen, color, bg))
    for b, (py, px) in zip(blocks, places):
        for r in range(b.h):
            for c in range(b.w):
                slot = (py + r) * mktiles.SHEET_COLS + px + c
                ts.names[slot] = b.name if b.w * b.h == 1 else f"{b.name}.{r}{c}"
    return ts


def read_planes(directory):
    """The three tileset planes from .bin files, as (pixels, screen, color) indexed by tile."""
    pixels = np.fromfile(os.path.join(directory, "pixels.bin"), dtype=np.uint8)
    screen = np.fromfile(os.path.join(directory, "screen.bin"), dtype=np.uint8)
    color = np.fromfile(os.path.join(directory, "colors.bin"), dtype=np.uint8)
    return (pixels.reshape(TILE_CHARS * ROWS_PER_CHAR, TILES).T.reshape(TILES, TILE_CHARS, ROWS_PER_CHAR),
            screen.reshape(TILE_CHARS, TILES).T, color.reshape(TILE_CHARS, TILES).T & 15)


def import_bins(directory, name, bg):
    pixels, screen, color = read_planes(directory)
    path = os.path.join(directory, "ground.bin")
    ground = np.fromfile(path, dtype=np.uint8) if os.path.exists(path) else None
    return Tileset(name, bg, gfx.tile_colors(pixels, screen, color, bg), ground=ground)


def export(area, tileset, root=ROOT):
    """Write the area and its tileset as the files the build takes.  Returns warnings, does not refuse."""
    pixels, screen, color, _ = tileset.encode()
    gfx.write_tileset(root, pixels, screen, color, tileset.bg, tileset.ground)
    area.map.tofile(os.path.join(root, "map.bin"))
    with open(os.path.join(root, "placed.acme"), "w") as f:
        f.write(area.source())
    return engine_constants()["mismatches"]       # the repo's, wherever the files went


# -------------------------------------------------------------------------------------------------------------
# command line
# -------------------------------------------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("import-tiles", help="a .tiles source becomes assets/tilesets/<name>.tileset")
    s.add_argument("source")
    s.add_argument("--name", required=True)
    s = sub.add_parser("import-bins", help="colors/screen/pixels.bin, and ground.bin if there is one, in a directory become a tileset")
    s.add_argument("directory")
    s.add_argument("--name", required=True)
    s.add_argument("--bg", help="the %%00 the bins were drawn against; default the AREA_BACKGROUND in the build")
    s = sub.add_parser("import-map", help="a 1024 byte map.bin becomes assets/areas/<name>")
    s.add_argument("map")
    s.add_argument("--name", required=True)
    s.add_argument("--tileset", required=True)
    s = sub.add_parser("export", help="write an area into map/colors/screen/pixels/ground.bin, area.acme and placed.acme")
    s.add_argument("area")
    s.add_argument("-o", "--out", default=ROOT)
    sub.add_parser("check", help="load every tileset and area and report the sprite-pointer cells that blink")
    a = p.parse_args()

    try:
        if a.cmd == "import-tiles":
            ts = import_tiles(a.source, a.name)
            ts.save()
            print(f"{ts.path}: {sum(ts.used(s) for s in range(TILES))} tiles")
        elif a.cmd == "import-bins":
            bg = gfx.COLOR_NAMES.index(a.bg) if a.bg else engine_color("AREA_BACKGROUND")
            ts = import_bins(a.directory, a.name, bg)
            ts.save()
            print(f"{ts.path}: {sum(ts.used(s) for s in range(TILES))} tiles")
        elif a.cmd == "import-map":
            data = np.fromfile(a.map, dtype=np.uint8)
            if data.size != AREA_ROWS * AREA_COLS:
                raise FormatError(f"{a.map}: {data.size} bytes, an area is {AREA_ROWS * AREA_COLS}")
            area = Area(a.name, a.tileset, data)
            area.save()
            print(f"{area.path}, {area.map_path}")
        elif a.cmd == "export":
            area = Area.load(os.path.join(AREA_DIR, a.area + ".area"))
            ts = Tileset.load(os.path.join(TILESET_DIR, area.tileset + ".tileset"))
            for w in export(area, ts, a.out):
                print("warning:", w)
            print(f"{a.out}: map.bin, colors.bin, screen.bin, pixels.bin, ground.bin, area.acme, placed.acme from area {area.name}")
        elif a.cmd == "check":
            phase = engine_constants()["phase"]
            tilesets = {n: Tileset.load(os.path.join(TILESET_DIR, n + ".tileset"))
                        for n in list_names(TILESET_DIR, ".tileset")}
            status = 0
            for n in list_names(AREA_DIR, ".area"):
                area = Area.load(os.path.join(AREA_DIR, n + ".area"))
                if area.tileset not in tilesets:
                    print(f"area {n}: tileset {area.tileset!r} does not exist")
                    status = 1
                    continue
                cells = area.blinking(tilesets[area.tileset], phase)
                bad = sorted(k for k, (_, vis, blinks) in cells.items() if vis and blinks)
                print(f"area {n} ({area.tileset}): {len(bad)} visible sprite-pointer cells blink"
                      + (": " + " ".join(f"({mc},{mr})" for mc, mr in bad) if bad else ""))
            print(f"{len(tilesets)} tilesets ok")
            return status
    except FormatError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
