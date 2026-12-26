# Rasterfahndung

[![CI](https://github.com/leissa/rasterfahndung/actions/workflows/ci.yml/badge.svg)](https://github.com/leissa/rasterfahndung/actions/workflows/ci.yml)
[![License: GPL v3](https://img.shields.io/badge/license-GPLv3-blue.svg)](LICENSE.txt)
[![Platform: C64](https://img.shields.io/badge/platform-Commodore%2064-8b6f47.svg)](https://en.wikipedia.org/wiki/Commodore_64)
[![CPU: 6510](https://img.shields.io/badge/cpu-6510-6c5eb5.svg)](https://en.wikipedia.org/wiki/MOS_Technology_6510)
[![Assembler: ACME](https://img.shields.io/badge/assembler-ACME%200.97-informational.svg)](https://sourceforge.net/projects/acme-crossass/)
[![Cartridge: EasyFlash](https://img.shields.io/badge/cartridge-EasyFlash%201%20MiB-orange.svg)](http://skoe.de/easyflash/)
[![Scrolling: AGSP 8-way](https://img.shields.io/badge/scrolling-AGSP%208--way-brightgreen.svg)](https://codebase64.net/doku.php?id=base:agsp_any_given_screen_position)

A game engine for the c64.

## Building

The engine builds as a 1 MiB [EasyFlash](http://skoe.de/easyflash/) cartridge.

Dependencies:

- [acme](https://sourceforge.net/projects/acme-crossass/)
- python3 and wget
- [VICE](https://vice-emu.sourceforge.io/) for `make run` (`x64`) and the tests (`x64` and `x64sc`)

The tools in `tools/` that edit and convert art also want numpy and Pillow, and so does `make test`.
The two editors need PySide6 as well; the build itself needs none of these.
See [Making Content](#making-content).

The following is fetched automatically by the `Makefile`:

- [EAPI](http://skoe.de/easyflash/files/devdocs/EasyFlash-ProgRef.pdf), the EasyFlash flash driver, from a pinned
  revision of the [EasySDK](https://github.com/luigidifraia/easyflash) and assembled with `acme`

```bash
cp config.default.template config.default
vim config.default # edit
make
```

This produces `build/engine.crt`, ready to run in an emulator or to flash onto an EasyFlash 1/3 with the usual tools.
It shows up in the EasyFlash 3 menu as `Rasterfahndung`; override with `make CART_NAME="..."`.

## Running

```bash
make run
```

Use joystick in port 2 to run the demo; fire attacks, and touching an enemy hurts.
Who is hit blinks and loses hit points; the hero starts over when there are none left, everybody else is gone.
The space bar switches between the sword and a missile, which walls stop and water does not; the panel shows which one it is.
Hold `RUN/STOP` while the machine resets to switch the cartridge off and drop to BASIC.

The cartridge does not fit in ROM: the tile data at `$3000-$adff` lies straight through both cartridge windows, so a
small boot stub in bank 0 copies everything into RAM, switches the cartridge off and jumps to the engine.
See `src/easyflash.acme` and `tools/mkcart.py`.

Note that `make run` passes `+easyflashcrtwrite`.
VICE otherwise writes the cartridge image back on exit, which rewrites the name and drops every unused bank from
`engine.crt`.

## Features

- Bitmap scrolling using [AGSP](https://codebase64.net/doku.php?id=base:agsp_any_given_screen_position)

  A full multicolor bitmap scrolls in all 8 directions without any pixel data being moved: FLD plus line crunch for
  the vertical offset, VSP (DMA delay) for the horizontal one.
  Screen memory (colors `%01` and `%10`) and color RAM (`%11`) move with it.

  The AGSP band costs a fixed **25 raster lines** of screen space at the top of the frame, and the hand-timed part of
  the frame runs from raster line 45 to the soft-scroll release at line 82.
  Tile copying, music and the scrolling itself run in the off-screen budget, from line 242 through the vertical blank to
  line 44 of the next frame.

- Actors

  The game logic knows **actors**, which live at a position in the area and do not care about the camera; the joystick
  moves the first one, which the camera follows.
  An area has up to 15 others placed in it.
  They move all the time, seen or not.
  The hero's sword and missile are actors of their own while they are out.
  See [Actor types](#actor-types) for how to define them and [Tatort](#tatort-tilesets-areas-and-actors) for how to place
  them.
  Their code runs in the main loop, outside the interrupts, and turns the visible ones into sprites every frame.
  When it is late the game skips a step, and the raster timing does not notice.
  See `src/actors.acme`.

- Sprite multiplexer

  **Up to 24 world sprites** a frame, each built from two hardware sprites: a multicolor sprite with a single-color hires sprite
  overlaid on top, for more colors and better resolution.
  They are multiplexed over **4 hardware pairs**.
  [Phantombild](#phantombild-sprites) draws both halves as one picture.

  When sprites cluster in Y and 4 pairs cannot cover them all, the display list is thinned in Y order — all of them every
  frame, else every 2nd on alternate frames, else every 4th over four frames, and so on — instead of dropping whichever sprite
  happens not to fit.
  Nothing ever blinks out; the density degrades evenly.

  **8 panel sprites** on top of that, all sharing one raster line inside the black AGSP band: one hardware sprite
  each, single color, meant for hitpoints, weapons or text.
  They are written straight out every frame and take no part in the multiplexer.
  Their row fills the visible part of the band exactly — the band shows 21 raster lines and a sprite is 21 lines tall —
  so the panel neither loses its top edge to the border nor hangs down into the map.

  The two sets share the same 8 hardware sprites — the panel owns them across the band, the multiplexer takes over
  below it.

- Tile-Copying

  A tile is `TILE_COLS` x `TILE_ROWS` = 3 x 2 chars, i.e. 24 x 16 pixels, and an area's tileset holds `TILES` = 128 of them.
  Tiles are streamed into the bitmap a column or a row at a time as the camera moves, spread over several frames
  because a whole column or row does not fit in one frame's raster budget.
  - `map.bin`: one byte per map position, each a tile index into the three files below.

    The map is a single **area** of `AREA_COLS` x `AREA_ROWS` = 32 x 32 tiles — 768 x 512 pixels, about 2.4 by 2.6
    screens — and that is the whole world: `map.bin` is exactly 1024 bytes, row major with a 32 byte stride, and a tile
    index lives at `TILE_MAP + row*AREA_COLS + col`.
    The camera is clamped to it, so the scroll stops at the edges, and every pixel of the area can be shown.

  These files *are* the area, checked in as built, together with `ground.bin`, see below, `area.acme`, which carries its background color,
  and `placed.acme`, its actors.
  They are exported from the `demo` area and its `forest` tileset, see [Making Content](#making-content).
  The tileset is per area rather than global, which is why its indices are dense: the `forest` tileset fills 112 of the
  `TILES` = 128 slots, of which the demo map uses 74, and a tileset per area costs nothing on a 1 MiB cartridge.
  Areas that share a look can share one.

  The three files with the graphics are indexed **by char position first and by tile second**, not tile by tile.
  The copy loop reads `TILE_<what> + char*TILES + tile`, so all 128 bytes for char 0 come first, then all of char 1, and so on up to char 5.
  `TILES` = 128 is what makes that fast: the copy reads a plane with `abs,x` indexed by the tile, so each plane is aligned to 128 bytes and never straddles a page.
  That is worth two raster lines a frame in page-crossing penalties.
  - `pixels.bin`: `char*8*TILES + row*TILES + tile`, so 8 rows per char and 48 bytes per tile.

    Each bit pair in a byte is a color number `%00`-`%11` (multicolor bitmap mode).

  - `screen.bin`: 6 bytes per tile, one per char.

    Upper 4 bits are the color for bit pair `%01`, lower 4 bits the color for `%10`.

  - `colors.bin`: 6 bytes per tile, one per char, and goes to color RAM.

    Upper 4 bits are ignored, lower 4 bits are the color for `%11`.

  `ground.bin` is a single byte per tile and says where it is not free to walk: a bit for each of its six chars, and in
  the top two bits whether those are wall, water or something that hurts.
  Walls and water stop the hero and make the other actors turn round; nothing hurts so far.
  An actor placed inside a wall or in water can walk out of it, but not back in.

  Color `%00` (the shared background color) is `AREA_BACKGROUND` in `area.acme`, which the export writes from the tileset; green for the demo area.
  It wants to be the color the area is mostly made of, because that leaves each cell's three own colors for detail.
  If you are generating your own tile data, it is advised to give priority to color number `%11`.
  In this way it is possible to reduce the problem of the sprite pointers overwriting the screen colors if certain
  tiles use only color `%00` & color `%11`.

  Screen memory is a 1024 byte ring and the VIC reads the sprite pointers from a slot inside it, so eight char cells of
  the map always take their `%01`/`%10` colors from pointer bytes that change every frame.
  Which cells those are is set by `RING_PHASE`.
  The camera shows every edge of the area, so none of them can be parked out of sight; the phase is chosen so that as
  few as possible land on the map at all — 32, the least any phase manages, where 64 is the most.
  `tools/ringphase.py` enumerates all 1024 phases; the choice is pure geometry, so it holds for any map, and the `%11`
  advice above is what removes the rest.

  They are fixed cells of the map, not of the screen, so they do not move with the camera.
  For `RING_PHASE` = 344 they are these four runs of eight, in char coordinates into the area — column `0`-`95`, row
  `0`-`63`, so char `(col, row)` belongs to tile `(col/3, row/2)` at sub-position `(col%3, row%2)`:

  | char row | char cols | tile row | tile sub-row | tile cols touched | art safe |
  | -------: | --------: | -------: | -----------: | ----------------: | -------: |
  |       15 |     72-79 |        7 |            1 |             24-26 |      8/8 |
  |       16 |     32-39 |        8 |            0 |             10-13 |      6/8 |
  |       41 |     56-63 |       20 |            1 |             18-21 |      6/8 |
  |       42 |     16-23 |       21 |            0 |               5-7 |      6/8 |

  Within a run the cells are hardware sprites `0` to `7` from left to right: a cell's `%01` color is the high nibble of
  that sprite's pointer byte, `%10` the low nibble.
  "Art safe" counts the cells whose tile uses only `%00` and one color there, which the pointer bytes cannot change;
  on the demo area 26 of the 32 are, and `tools/ringcheck.py` (or the editor) names the 6 that blink.

  The coordinates follow from `(RING_PHASE + col + SCREEN_COLS*row) mod 1024` landing in the eight pointer bytes, so
  regenerate the table after changing `RING_PHASE` or the area size:

  ```bash
  tools/ringphase.py --phase 344 --art
  ```

  All these files are linked into the image by `src/engine.acme` at the addresses given in `src/lib/mem.acme`, and travel in
  the cartridge from there.

## Making Content

Everything the engine shows is made with the tools in this repository.
You edit the sources in `assets/`; an export turns them into the files the build reads.
Both are checked in, so building needs no Python packages, and `make test` fails if the two do not match.

| what              | source                              | edit with              | export                                              |
| ----------------- | ----------------------------------- | ---------------------- | --------------------------------------------------- |
| tileset           | `assets/tilesets/<name>.tileset`    | `tools/tatort.py`      | `pixels.bin`, `screen.bin`, `colors.bin`, `ground.bin`, `area.acme` |
| area: its map     | `assets/areas/<name>.map`           | `tools/tatort.py`      | `map.bin`                                           |
| area: its actors  | `assets/areas/<name>.area`          | `tools/tatort.py`      | `placed.acme`                                       |
| actor types       | `assets/actors.types`               | a text editor          | `types.acme`                                        |
| sprites           | `assets/sprites/<name>.sprites`     | `tools/phantombild.py` | `spr/<name>.raw`, `spr/<name>.acme`                 |

Never edit the exported files: the next export overwrites them.
In both editors `Ctrl+S` saves the sources and `Ctrl+E` exports; exporting does not save.
The same from the command line, along with a check of everything there is:

```bash
tools/c64area.py export demo      # an area with its tileset and actors
tools/c64actor.py export          # the actor types
tools/c64sprite.py export hero    # a sprite set
make check-assets                 # sources are valid, exports are up to date
```

The engine holds one area at a time, the one exported last.
The checks expect that to be `demo`; for another one use `make test AREA=<name>`.
It loads the sprite set `hero`; another one has to be named in `src/engine.acme`.

### Tatort: tilesets, areas and actors

`tools/tatort.py` shows the area in the middle, its tileset and the picked tiles at the right.
It refuses what the hardware cannot show, a fourth color in a char cell, and outlines the cells that the sprite pointers
spoil: magenta where the tile there will blink.

| where                 | input                         | effect                                                        |
| --------------------- | ----------------------------- | ------------------------------------------------------------- |
| map, tiles            | left / right                  | paint the picked tiles / pick the tile under the cursor       |
| map, actors           | `A`                           | switch between tiles and actors                               |
|                       | left                          | place the type picked in the Actors list, or drag an actor    |
|                       | right                         | pick an actor's type and direction                            |
|                       | `R`, `Shift+R`                | turn the actor; standing still is one of the turns            |
|                       | `Del`                         | remove the actor                                              |
| map, view             | `Ctrl`+wheel, `F`             | zoom, fit to the window                                       |
|                       | `P`, `G`, `Q`, `Shift+A`      | sprite-pointer cells, tile grid, quadrant guides, actors      |
| tileset               | drag                          | pick a rectangle of tiles                                     |
|                       | `Ctrl`+drag                   | move it, and renumber every area that uses the tileset        |
|                       | `Ctrl+C`, `Ctrl+V`, `Del`, `F2` | copy, paste, clear, rename                                  |
| tile                  | left / right                  | paint the primary / secondary color                           |
|                       | `Ctrl`+click, `Shift`+click   | pick a color, flood fill                                      |
|                       | `C`                           | mark the pixels in `%01` and `%10`                            |
| tile, ground          | `W`                           | show the ground everywhere, and edit it instead of the pixels |
|                       | left / right                  | mark a char / free it; with `Shift` the whole tile            |
|                       | `1`, `2`, `3`, `Ctrl`+click   | what to mark: wall, water, hurts, or like the clicked tile    |

New areas and tilesets are in the Area and Tileset menus, and so is changing the background color `%00`.
Actors sit on a grid of 2 pixels, the engine's unit for everything that moves.
An area holds up to 15 of them besides the hero.

### Actor types

`assets/actors.types` has a row for each type, for all areas; `#` starts a comment.
Tatort reads it at start-up, so restart it after a change.

```
# name     sprite   %10     overlay     speed  routine  hp   attack  defence
wanderer   hero.1   -       -           1/2    walk     10   0       0
ghost      hero.1   WHITE   LIGHT_BLUE  3/4    patrol   20   9       2
```

- `name`: lower case letters, digits and `_`.
  Areas refer to types by it, so rows can be moved freely, but renaming a type means renaming it in the areas.
- `sprite`: `<set>.<sprite>`, the sprite by its name or slot number.
  `test.<n>` is one of the test patterns `src/engine.acme` generates.
- `%10`, `overlay`: the type's own two colors, or `-` for those the sprite was drawn with.
- `speed`: `1`, `3/4`, `1/2` or `1/4` of the hero's, which is 2 pixels a frame.
- `routine`: what steers it.
  `walk` goes straight on and turns round at walls, water and the area's edge; `patrol` walks in a square.
- `hp`: hit points, 1 to 255.
- `attack`, `defence`: 0 to 99.
  A hit costs the attacker's attack less the victim's defence, plus 0 to 3 at random, and at least 1.
  Somebody with an attack of 0 is harmless to touch.
  The hero's own values and those of the weapons are constants in `src/actors.acme`, `HERO_*_INIT` and `*_ATTACK`.

A new routine is a label `act_<name>` in `src/actors.acme`, next to `act_patrol`.
It is called once a frame for every actor of the type, with the actor in `x`, and sets `ACTOR_DIR`; the main loop
does the moving.

### Phantombild: sprites

`tools/phantombild.py` draws a world sprite's two halves as one picture.
There is no layer to switch to: each ink belongs to one half, and painting with it touches only that one.
`%01` and `%11` are the same for every sprite on the screen; `%10` and the overlay's color are the sprite's own.

| where     | input                             | effect                                                     |
| --------- | --------------------------------- | ---------------------------------------------------------- |
| inks      | left / right, `1`-`6`             | pick the primary / secondary ink, the primary by key       |
| colors    | left / right                      | recolor the primary / secondary ink                        |
| sprite    | left / right                      | paint with the primary / secondary ink                     |
|           | `Ctrl`+click, `Shift`+click       | pick an ink, flood fill                                    |
|           | `M`, `O`, `G`                     | show the multicolor half, the overlay, the pixel grid      |
| sheet     | drag, `Ctrl`+drag                 | pick a rectangle of sprites, move it                       |
|           | `Ctrl+C`, `Ctrl+V`, `Del`, `F2`   | copy, paste, clear, rename                                 |
| transform | `H`, `V`, `[`, `]`, `R`           | flip, turn by 90 degrees, rotate by any angle              |
| animation | `Space`, `,`, `.`, `A`            | play or pause, step back and forth, play the selection     |

A named sprite is known to the engine's source by that name: `walk` in the set `hero` gives `HERO_WALK_FRAME`,
`HERO_WALK_COLOR_A` and `HERO_WALK_COLOR_B`; without a name it is the slot number, `HERO_1_FRAME`.
Animations can be named and saved with the set, but only the editor plays them so far; the engine does not know them.

### Importing

- `tools/sheet2tiles.py` cuts a tile sheet on a strict grid into a `.tiles` text source, to be touched up by hand.
- `tools/mktiles.py` describes that text format: a character per pixel, objects of several tiles, generated transitions
  between terrains.
  `tools/c64area.py import-tiles <file>.tiles --name <name>`, or Tatort's Tileset menu, makes it a tileset.
- `tools/img2area.py` turns a whole picture into the exported files of an area.
  It suits field-like terrain only, because a scene that never repeats does not fit into 128 tiles.
- `tools/c64sprite.py import <file> --name <name>`, or Phantombild's Set menu, reads raw frames and `.spd` files.

Each tool explains itself at the top of its source, and the ones for the command line with `--help`.

### Checking the art

- `tools/ringcheck.py` lists the cells of the exported area that blink and the tiles to blame.
- `tools/ringphase.py` ranks the values of `RING_PHASE`.
- `tools/camcheck.py` measures whether the camera shows the area up to its edges and not beyond.

## Development

```bash
make dev           # build/engine-dev.crt with -DDEVELOP=1 -DDEBUG=1: border timing bands, raster-overrun check
make run-dev       # ... and run it
make test          # what CI runs: assets match their export, the cartridge boots, make regress
make check-assets  # only the first of these
make regress       # headless VICE run of a scripted joystick pattern; fails on a blown raster budget
make budget        # the raster line the worst frame ends on, over all four diagonals
make difftest      # rendering after long diagonal runs against another revision, DIFF_REF=HEAD by default
```

The development cartridge is built and booted exactly like the release one, so it exercises the boot stub too.
`make dev DEV_FLAGS=-DDEVELOP=1` gives the raster-overrun check without the debug display.

`build/engine.obj` is the same payload as a plain program: the BASIC starter at `$0801` is always assembled in, so
`cp build/engine.obj build/x.prg` gives VICE something to autostart, which makes the cartridge and the bare payload a useful A/B
pair when the cartridge misbehaves.

`make regress` can also diff rendering against a captured baseline:

```bash
cp -r build/regress regress-before
make regress REGRESS_REF=regress-before
```

## Useful Links

- [Secret colours of the Commodore 64](http://www.aaronbell.com/secret-colours-of-the-commodore-64/)
- [Commodore VIC-II Color Analysis](http://unusedino.de/ec64/technical/misc/vic656x/colors/)
- [Commodore 64 memory map](http://sta.c64.org/cbm64mem.html)
