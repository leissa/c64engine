#!/usr/bin/env python3
"""Sprite sets in the editor's own format, and the export that turns one into the frames the engine !bin's.

This is the model behind tools/phantombild.py and has no GUI in it.

A world sprite is two hardware sprites on the same spot: a multicolour one, 12x21 double-wide pixels, under a hires one,
24x21 pixels of a single colour.
Their colours are not all the sprite's own:

  multicolour  %00 transparent, %01 and %11 shared by every sprite on screen, %10 the sprite's own
  overlay      transparent, or its one colour, in front of the multicolour half

A set is `assets/sprites/<name>.sprites`, JSON: the two shared colours by name, and per used slot its own two colours,
21 rows of 12 characters for the multicolour half -- `.` or the bit pair's value, 1, 2 or 3 -- and 21 rows of 24 for the
overlay, `.` or `#`.
It may also name animations: the slots to play in order, how many PAL frames each stays, and whether to play ping-pong.
They are for the editor alone, the export does not carry them.
Unlike a tileset it stores bit pairs, not colours: which pair a pixel is decides whose colour it follows, and that is
the author's choice.

The export is `spr/<name>.raw`, 64 bytes a frame and two frames a slot: slot n is frame 2n, multicolour, and 2n+1, the
overlay, which is the pairing SPRITE_FRAME and the multiplexer's `ora #1` expect.
It ends with the last used slot.
A frame's 64th byte is not displayed; it carries the frame's colour and mode the way SpritePad writes them.

The colours travel in a second file, `spr/<name>.acme`, which src/engine.acme sources: the shared two as
SPRITE_MULTICOLOR_01 and _11, and for every used slot, by its name or else its number,

  HERO_WALK_FRAME       the slot's entry for SPRITE_FRAME
  HERO_WALK_COLOR_A     %10, for SPRITE_COLOR_A
  HERO_WALK_COLOR_B     the overlay's colour, for SPRITE_COLOR_B

with anything but letters and digits as an underscore, so two names of a set must not come out the same.
Two sets in one build have to share SPRITE_MULTICOLOR_*, and acme rejects the second definition if they do not.

  tools/c64sprite.py import spr/hero.spd --name hero    # SpritePad 1.x .spd or bare frames become a set
  tools/c64sprite.py export hero                        # the set -> spr/hero.raw, spr/hero.acme
  tools/c64sprite.py check                              # every set, and that spr/ holds its export
"""
import argparse
import json
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx
from c64area import ROOT, FormatError, engine_color, list_names

SPRITE_DIR = os.path.join(ROOT, "assets", "sprites")
RAW_DIR = os.path.join(ROOT, "spr")

FORMAT = 1
HEIGHT = 21                                 # SPRITE_HEIGHT in src/config.acme
MC_WIDTH, HI_WIDTH = 12, 24
FRAME = 64                                  # bytes from one frame to the next
SHEET_COLS, SHEET_ROWS = 8, 6
SLOTS = SHEET_COLS * SHEET_ROWS             # 96 frames, of the 111 that fit at SPRITE_FRAMES

SHARED = {1: "SPRITE_MULTICOLOR_01", 3: "SPRITE_MULTICOLOR_11"}      # bit pair -> its constant
COLOR_MC, COLOR_HI = gfx.COLOR_NAMES.index("LIGHT_RED"), gfx.COLOR_NAMES.index("BLACK")     # a fresh slot's own two

RATE_MAX = 100                              # PAL frames an animation can hold a sprite

MC_CHARS, HI_CHARS = ".123", ".#"
ATTR_MULTICOLOR, ATTR_OVERLAY = 0x80, 0x10  # SpritePad's flags in the 64th byte, over the colour


def engine_shared():
    """The shared colours of the sprites in the build, as {bit pair: colour or None}."""
    return {code: engine_color(name) for code, name in SHARED.items()}


def _color(d, key, path):
    if d.get(key) not in gfx.COLOR_NAMES:
        raise FormatError(f"{path}: {key} is {d.get(key)!r}, not a colour")
    return gfx.COLOR_NAMES.index(d[key])


def _rows(rows, chars, width, where):
    if (not isinstance(rows, list) or len(rows) != HEIGHT
            or any(len(r) != width or set(r) - set(chars) for r in rows)):
        raise FormatError(f"{where} must be {HEIGHT} rows of {width} characters out of {chars!r}")
    return [[chars.index(ch) for ch in r] for r in rows]


def _animation(d, where):
    """Check an animation's entry and return it as SpriteSet.animations holds it."""
    frames, rate, pingpong = (d.get(k) for k in ("frames", "rate", "pingpong")) if isinstance(d, dict) else [None] * 3
    if not isinstance(frames, list) or not frames or any(type(f) is not int or not 0 <= f < SLOTS for f in frames):
        raise FormatError(f"{where}: frames must be a list of slots, 0..{SLOTS - 1}")
    if type(rate) is not int or not 1 <= rate <= RATE_MAX:
        raise FormatError(f"{where}: rate is {rate!r}, not 1..{RATE_MAX}")
    if type(pingpong) is not bool:
        raise FormatError(f"{where}: pingpong is {pingpong!r}, not true or false")
    return {"frames": frames, "rate": rate, "pingpong": pingpong}


def rotate(cells, angle, wide):
    """Turn each sprite of one half, (n, 21, width), clockwise by `angle` degrees; `wide` is its pixel width, 2 or 1.

    Every pixel takes the nearest one of the original, measured in C64 pixels, so both halves stay registered.
    What ends up outside the 24x21 box is lost, and the multicolour half drops detail at anything but a half turn.
    A quarter turn is about the middle of a pixel, not of the box, which has an even width and an odd height:
    that way it is exact for the overlay, and turning back restores whatever stayed inside.
    """
    angle %= 360
    cx, cy = (HI_WIDTH - 1) / 2 if angle % 180 == 90 else HI_WIDTH / 2, HEIGHT / 2
    y, x = np.mgrid[:HEIGHT, :HI_WIDTH // wide]
    dx, dy = (x + 0.5) * wide - cx, y + 0.5 - cy
    cos, sin = np.cos(np.radians(angle)), np.sin(np.radians(angle))
    sx = np.floor(np.round(dx * cos + dy * sin + cx, 6) / wide).astype(int)     # rounded: sin(180 deg) is not quite 0
    sy = np.floor(np.round(dy * cos - dx * sin + cy, 6)).astype(int)
    inside = (sx >= 0) & (sx < HI_WIDTH // wide) & (sy >= 0) & (sy < HEIGHT)
    out = np.zeros_like(cells)
    out[:, inside] = cells[:, sy[inside], sx[inside]]
    return out


class SpriteSet:
    def __init__(self, name, shared=(9, 12)):
        self.name = name
        self.shared = np.array(shared, dtype=np.uint8)                    # the colours of %01 and %11
        self.mc = np.zeros((SLOTS, HEIGHT, MC_WIDTH), dtype=np.uint8)     # bit pairs, 0..3
        self.hi = np.zeros((SLOTS, HEIGHT, HI_WIDTH), dtype=np.uint8)     # 0 or 1
        self.colors = np.tile(np.array([COLOR_MC, COLOR_HI], dtype=np.uint8), (SLOTS, 1))      # %10, overlay
        self.names = {}
        self.animations = {}                # name -> {"frames": [slot, ...], "rate": PAL frames each, "pingpong": bool}

    @property
    def path(self):
        return os.path.join(SPRITE_DIR, self.name + ".sprites")

    # --- queries -------------------------------------------------------------------------------------------

    def used(self, slot):
        return bool(self.mc[slot].any() or self.hi[slot].any())

    def count(self):
        """How many slots the export holds: up to and including the last used one."""
        return max((s + 1 for s in range(SLOTS) if self.used(s)), default=0)

    def composite(self, backdrop, show_mc=True, show_hi=True):
        """(SLOTS, 21, 24): the VIC colour of every pixel with the overlay in front, over `backdrop`."""
        lut = np.empty((SLOTS, 4), dtype=np.uint8)
        lut[:, 0], lut[:, 1], lut[:, 2], lut[:, 3] = backdrop, self.shared[0], self.colors[:, 0], self.shared[1]
        slot = np.arange(SLOTS)[:, None, None]
        out = np.repeat(lut[slot, self.mc if show_mc else np.zeros_like(self.mc)], 2, axis=2)
        return np.where(self.hi > 0, self.colors[:, 1][:, None, None], out) if show_hi else out

    # --- persistence ---------------------------------------------------------------------------------------

    @classmethod
    def load(cls, path):
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError) as e:
            raise FormatError(f"{path}: {e}")
        if d.get("format") != FORMAT:
            raise FormatError(f"{path}: format {d.get('format')!r}, this tool reads {FORMAT}")
        out = cls(os.path.splitext(os.path.basename(path))[0], (_color(d, "%01", path), _color(d, "%11", path)))
        for key, sprite in d.get("sprites", {}).items():
            where = f"{path}: slot {key}"
            if not key.isdigit() or int(key) >= SLOTS:
                raise FormatError(f"{where} is outside 0..{SLOTS - 1}")
            slot = int(key)
            out.colors[slot] = _color(sprite, "%10", where), _color(sprite, "overlay", where)
            if sprite.get("name"):
                out.names[slot] = sprite["name"]
            out.mc[slot] = _rows(sprite.get("multicolor_rows"), MC_CHARS, MC_WIDTH, f"{where}, multicolor_rows")
            out.hi[slot] = _rows(sprite.get("overlay_rows"), HI_CHARS, HI_WIDTH, f"{where}, overlay_rows")
        for key, animation in d.get("animations", {}).items():
            out.animations[key] = _animation(animation, f"{path}: animation {key}")
        return out

    def save(self, path=None):
        path = path or self.path
        sprites = {}
        for s in range(SLOTS):
            if self.used(s) or s in self.names or tuple(self.colors[s]) != (COLOR_MC, COLOR_HI):
                entry = {"name": self.names[s]} if s in self.names else {}
                entry["%10"], entry["overlay"] = (gfx.COLOR_NAMES[c] for c in self.colors[s])
                entry["multicolor_rows"] = ["".join(MC_CHARS[v] for v in row) for row in self.mc[s]]
                entry["overlay_rows"] = ["".join(HI_CHARS[v] for v in row) for row in self.hi[s]]
                sprites[str(s)] = entry
        doc = {"format": FORMAT, "%01": gfx.COLOR_NAMES[self.shared[0]], "%11": gfx.COLOR_NAMES[self.shared[1]],
               "sprites": sprites}
        if self.animations:
            doc["animations"] = self.animations
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(doc, f, indent=1)
            f.write("\n")

    # --- frames --------------------------------------------------------------------------------------------

    def encode(self):
        """The frames as the engine loads them; unused slots before the last used one are blank."""
        out = np.zeros((self.count(), 2, FRAME), dtype=np.uint8)
        for s in range(len(out)):
            if self.used(s):
                bits = np.stack([self.mc[s] >> 1, self.mc[s] & 1], axis=-1).reshape(HEIGHT, HI_WIDTH)
                out[s, 0, :FRAME - 1] = np.packbits(bits)
                out[s, 1, :FRAME - 1] = np.packbits(self.hi[s])
                out[s, 0, FRAME - 1] = ATTR_MULTICOLOR | ATTR_OVERLAY | self.colors[s, 0]
                out[s, 1, FRAME - 1] = self.colors[s, 1]
        return out.tobytes()

    def labels(self):
        """{slot: the prefix of its constants} for every used slot."""
        def symbol(text):
            return re.sub(r"[^A-Z0-9]+", "_", text.upper()).strip("_")

        base = symbol(self.name)
        if not re.match(r"[A-Z]", base):
            base = "SET_" + base            # acme takes a leading digit for a number
        out, taken = {}, {}
        for s in filter(self.used, range(SLOTS)):
            out[s] = f"{base}_{symbol(self.names.get(s, '')) or s}"
            if out[s] in taken:
                raise FormatError(f"sprite set {self.name}: slots {taken[out[s]]} and {s} would both be {out[s]} in "
                                  "the engine; rename one")
            taken[out[s]] = s
        return out

    def source(self):
        """The acme source with the set's colours and frames; see the top of this file."""
        lines = [f"; Generated from assets/sprites/{self.name}.sprites: "
                 "edit the set in tools/phantombild.py and export it."]
        lines += [f"{name} = {gfx.COLOR_NAMES[c]}" for name, c in zip(SHARED.values(), self.shared)]
        for s, label in self.labels().items():
            mc, hi = (gfx.COLOR_NAMES[c] for c in self.colors[s])
            lines += ["", f"{label}_FRAME   = SPRITE_FRAMES_BASE + {2 * s}", f"{label}_COLOR_A = {mc}",
                      f"{label}_COLOR_B = {hi}"]
        return "\n".join(lines) + "\n"

    @classmethod
    def decode(cls, data, name, shared):
        """The inverse of encode, for frames in the engine's order: multicolour, overlay, multicolour, ..."""
        if not data or len(data) % (2 * FRAME):
            raise FormatError(f"{len(data)} bytes of frames, a sprite is {2 * FRAME}: a multicolour and a hires frame")
        frames = np.frombuffer(data, dtype=np.uint8).reshape(-1, 2, FRAME)
        if frames[SLOTS:, :, :FRAME - 1].any():
            raise FormatError(f"{len(frames)} sprites, a set holds {SLOTS}")
        out = cls(name, shared)
        for s, pair in enumerate(frames[:SLOTS]):
            if pair[:, :FRAME - 1].any():
                bits = np.unpackbits(pair[:, :FRAME - 1], axis=1).reshape(2, HEIGHT, HI_WIDTH)
                out.mc[s] = bits[0, :, 0::2] * 2 + bits[0, :, 1::2]
                out.hi[s] = bits[1]
                out.colors[s] = pair[:, FRAME - 1] & 15
        return out


# -------------------------------------------------------------------------------------------------------------
# import / export
# -------------------------------------------------------------------------------------------------------------

def import_frames(path, name):
    """A set from bare 64 byte frames, or from a SpritePad 1.x .spd: the same behind three bytes of colours."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:3] == b"SPD":
        raise FormatError(f"{path}: a SpritePad 2 or later project; export it as raw frames and import those")
    engine = engine_shared()
    shared = (engine[1] or 0, engine[3] or 0)
    if len(data) % FRAME == 3:                      # background, %01, %11
        shared, data = (data[1] & 15, data[2] & 15), data[3:]
    try:
        return SpriteSet.decode(data, name, shared)
    except FormatError as e:
        raise FormatError(f"{path}: {e}")


def export(sprites, directory=RAW_DIR):
    """Write the set as <directory>/<name>.raw and <name>.acme; returns both paths."""
    data, source = sprites.encode(), sprites.source()
    if not data:
        raise FormatError(f"sprite set {sprites.name} is empty")
    os.makedirs(directory, exist_ok=True)
    paths = [os.path.join(directory, sprites.name + ext) for ext in (".raw", ".acme")]
    with open(paths[0], "wb") as f:
        f.write(data)
    with open(paths[1], "w") as f:
        f.write(source)
    return paths


# -------------------------------------------------------------------------------------------------------------
# command line
# -------------------------------------------------------------------------------------------------------------

def load(name):
    return SpriteSet.load(os.path.join(SPRITE_DIR, name + ".sprites"))


def check():
    """Every set loads, and spr/ holds its export.  Returns the exit status."""
    status = 0
    for n in list_names(SPRITE_DIR, ".sprites"):
        s = load(n)
        print(f"sprite set {n}: {sum(s.used(i) for i in range(SLOTS))} sprites")
        if not s.count():
            continue                        # nothing to export yet
        for ext, want in ((".raw", s.encode()), (".acme", s.source().encode())):
            path = os.path.join(RAW_DIR, n + ext)
            if (open(path, "rb").read() if os.path.exists(path) else b"") != want:
                print(f"spr/{n}{ext} is not the export of sprite set {n}")
                status = 1
    return status


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("import", help="raw frames or a SpritePad 1.x .spd become assets/sprites/<name>.sprites")
    s.add_argument("source")
    s.add_argument("--name", required=True)
    s = sub.add_parser("export", help="write a set to spr/<name>.raw and .acme")
    s.add_argument("set")
    s.add_argument("-o", "--out", default=RAW_DIR)
    sub.add_parser("check", help="load every set and compare it with its export")
    a = p.parse_args()

    try:
        if a.cmd == "import":
            s = import_frames(a.source, a.name)
            s.save()
            print(f"{s.path}: {sum(s.used(i) for i in range(SLOTS))} sprites")
        elif a.cmd == "export":
            print(*export(load(a.set), a.out), sep="\n")
        elif a.cmd == "check":
            return check()
    except (FormatError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
