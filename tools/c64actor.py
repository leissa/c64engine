#!/usr/bin/env python3
"""The actor types, and the export that turns them into the engine's table.  No GUI in here.

Types are one text file for all areas, assets/actors.types, edited by hand: a row per type, `#` starts a comment.

  name     what areas call it: lower case letters, digits and _
  sprite   <set>.<slot's name or number> of a sprite set, or test.<n> for the engine's test pattern in slot n
  %10      the multicolour half's own colour, or - for the one the sprite was drawn with
  overlay  the overlay's colour, or -
  speed    1, 3/4, 1/2 or 1/4 of the hero's
  routine  act_<routine> in src/actors.acme, which steers the actor; `walk` just goes on in its direction
  hp       its hit points, 1-255
  attack   what it does to the hero by touching them, 0-99, less the hero's defence; 0 for somebody harmless
  defence  what it takes off every hit, 0-99

Areas name the types they use, so rows can be moved and inserted freely; only renaming one means renaming it in the
areas too.
The export is types.acme, which src/engine.acme sources.  Which actors are where belongs to the area and comes with its
export, placed.acme, see tools/c64area.py.

  tools/c64actor.py export     # assets/actors.types -> types.acme
  tools/c64actor.py check      # the types, every area's use of them, and that types.acme is their export
"""
import argparse
import os
import re
import sys
from dataclasses import dataclass

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64area as ca
import c64gfx as gfx
import c64sprite as cs
from c64area import ROOT, FormatError

TYPES_PATH = os.path.join(ROOT, "assets", "actors.types")
EXPORT = "types.acme"

FIELDS = ("name", "sprite", "%10", "overlay", "speed", "routine", "hp", "attack", "defence")
STATS = {"hp": (1, 255), "attack": (0, 99), "defence": (0, 99)}
SPEEDS = {"1": "SPEED_FULL", "3/4": "SPEED_3_4", "1/2": "SPEED_HALF", "1/4": "SPEED_QUARTER"}
TEST = "test"                               # the "set" of the engine's test patterns
CLEAR = 255                                 # a transparent pixel in picture()


@dataclass
class ActorType:
    name: str
    sprite_set: str
    slot: int
    label: str                              # the prefix of the sprite's constants, None for a test pattern
    colors: tuple                           # %10 and overlay, None where the sprite's own is used
    speed: str
    routine: str
    stats: tuple                            # in the order of STATS

    def row(self):
        """The type's row in types.acme."""
        frame = f"{self.label}_FRAME" if self.label else f"SPRITE_FRAMES_BASE + {2 * self.slot}"
        a, b = (gfx.COLOR_NAMES[c] if c is not None else f"{self.label}_COLOR_{half}"
                for c, half in zip(self.colors, "AB"))
        return (f"    +type .field, {frame}, {a}, {b}, {SPEEDS[self.speed]}, "
                f"act_{self.routine}, {', '.join(map(str, self.stats))}")

    def picture(self, sets):
        """(21, 24) VIC colours, CLEAR where nothing is; None for a test pattern, which only the engine has."""
        if self.label is None:
            return None
        s = sets[self.sprite_set]
        own = s.colors[self.slot].copy()
        s.colors[self.slot] = [own[i] if c is None else c for i, c in enumerate(self.colors)]
        out = s.composite(CLEAR)[self.slot]
        s.colors[self.slot] = own
        return np.asarray(out, dtype=np.uint8)


def routines(root=ROOT):
    """The routines src/actors.acme has, by their act_ labels."""
    with open(os.path.join(root, "src", "actors.acme")) as f:
        return re.findall(r"^act_(\w+)", f.read(), re.M)


def load_sets():
    return {n: cs.load(n) for n in ca.list_names(cs.SPRITE_DIR, ".sprites")}


def load(sets, path=TYPES_PATH):
    """{name: ActorType} in the file's order, which is that of the engine's table."""
    known, labels, out = routines(), {}, {}
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise FormatError(str(e))
    for n, line in enumerate(lines, 1):
        words = line.split("#")[0].split()
        if not words:
            continue
        where = f"{path}:{n}"
        if len(words) != len(FIELDS):
            raise FormatError(f"{where}: {len(words)} fields, a type has {len(FIELDS)}: {', '.join(FIELDS)}")
        name, sprite, *colors, speed, routine, hp, attack, defence = words
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise FormatError(f"{where}: {name!r} is not a name of lower case letters, digits and _")
        if name in out:
            raise FormatError(f"{where}: there already is a type {name}")
        for value, choices in ((speed, SPEEDS), (routine, known)):
            if value not in choices:
                raise FormatError(f"{where}: {value!r} is not one of {', '.join(choices)}")
        stats = []
        for (what, (lo, hi)), value in zip(STATS.items(), (hp, attack, defence)):
            if not re.fullmatch(r"[0-9]+", value) or not lo <= int(value) <= hi:
                raise FormatError(f"{where}: {what} is {value!r}, not {lo}-{hi}")
            stats.append(int(value))
        for c in colors:
            if c != "-" and c not in gfx.COLOR_NAMES:
                raise FormatError(f"{where}: {c!r} is not a colour, nor -")
        colors = tuple(None if c == "-" else gfx.COLOR_NAMES.index(c) for c in colors)

        sprite_set, _, key = sprite.partition(".")
        if sprite_set == TEST:
            if not key.isdigit() or None in colors:
                raise FormatError(f"{where}: a test pattern is {TEST}.<number> and needs both colours")
            slot, label = int(key), None
        elif sprite_set in sets:
            if sprite_set not in labels:
                labels[sprite_set] = sets[sprite_set].labels()
            slots = [s for s in labels[sprite_set] if key == str(s) or key == sets[sprite_set].names.get(s)]
            if len(slots) != 1:
                raise FormatError(f"{where}: sprite set {sprite_set} has {len(slots) or 'no'} sprites {key!r}")
            slot, label = slots[0], labels[sprite_set][slots[0]]
        else:
            raise FormatError(f"{where}: there is no sprite set {sprite_set!r}")
        out[name] = ActorType(name, sprite_set, slot, label, colors, speed, routine, tuple(stats))
    if not out:
        raise FormatError(f"{path}: no types")
    return out


def source(types):
    """types.acme."""
    lines = ["; Generated from assets/actors.types: edit that and run tools/c64actor.py export."]
    lines += [f"{ca.type_symbol(name)} = {i}" for i, name in enumerate(types)]
    lines += ["", "!macro type_table .field {"] + [t.row() for t in types.values()] + ["}"]
    return "\n".join(lines) + "\n"


def export(types, directory=ROOT):
    path = os.path.join(directory, EXPORT)
    with open(path, "w") as f:
        f.write(source(types))
    return path


def unknown_types(area, types):
    """The type names `area` uses that do not exist."""
    return sorted({a["type"] for a in area.actors} - set(types))


def check():
    """Returns the exit status."""
    types = load(load_sets())
    status = 0
    for n in ca.list_names(ca.AREA_DIR, ".area"):
        area = ca.Area.load(os.path.join(ca.AREA_DIR, n + ".area"))
        for name in unknown_types(area, types):
            print(f"area {n}: there is no actor type {name!r}")
            status = 1
        print(f"area {n}: {len(area.actors)} actors")
    path = os.path.join(ROOT, EXPORT)
    if not os.path.exists(path) or open(path).read() != source(types):
        print(f"{EXPORT} is not the export of assets/actors.types")
        status = 1
    print(f"{len(types)} actor types")
    return status


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("export", help="write types.acme")
    s.add_argument("-o", "--out", default=ROOT)
    sub.add_parser("check", help="check the types, their use in the areas and the export")
    a = p.parse_args()
    try:
        if a.cmd == "check":
            return check()
        print(export(load(load_sets()), a.out))
    except (FormatError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
