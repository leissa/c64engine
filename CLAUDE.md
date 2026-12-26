# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Commodore 64 game engine written entirely in 6510 assembly for the **ACME** cross-assembler.
It scrolls a full multicolor bitmap in all 8 directions using AGSP (FLD + line crunch + VSP), multiplexes up to 24 world
sprites (two hardware sprites each, over 4 pairs) plus an 8-sprite panel row, streams tiles from a Zelda-style
32×32-tile area, and plays music — all inside one cycle-exact raster interrupt chain.
It ships as a 1 MiB EasyFlash cartridge.

There is no linter and no unit-test framework.
`make test` is the automated check, and what CI runs (see _Testing_): the assets match their export, the cartridge
boots under `x64`, and `make regress` replays a scripted joystick pattern in a headless VICE and fails on a blown raster
budget or, against a saved reference, on any rendering change.
`make budget` and `make difftest` are the slow, thorough ones for the copy, scroll and raster code.

## Build

`config.default` is git-ignored and **required**; create it first:

```bash
cp config.default.template config.default   # then edit tool paths
make                                        # -> build/engine.crt
make run                                    # x64 +easyflashcrtwrite -cartcrt build/engine.crt
make dev                                    # -> build/engine-dev.crt, with the debug switches
make run-dev                                # ... and run it
make clean                                  # everything in build/ but the fetched EAPI
make distclean                              # also removes the fetched build/eapi
```

**Everything the build and the checks write goes into `build/`** (git-ignored, `BUILD` in the `Makefile`);
build products are named without it below. The `.bin` files at the top of the tree are not build products but checked-in data.

The first `make` fetches the EAPI sources into `build/eapi` and assembles them with the same `acme`;
after that the build needs no network.
Use `make Q=` to echo every command and to pass `-v` to `mkcart.py`.

`make dev` is the fast iteration path.
It assembles with `DEV_FLAGS` — `-DDEVELOP=1 -DDEBUG=1` by default — and packs the result with the same `mkcart.py` and
boot stub as the release build, into its own `engine-dev.crt`; `make run-dev` runs it.
Going through the cartridge path means the thing you debug boots the way the shipped one does, which is worth having
given how many of the bugs below turned out to be boot state rather than engine code.
Override the switches to get one without the other, e.g. `make dev DEV_FLAGS=-DDEVELOP=1` for the raster overrun check
without the debug display.
The target is deliberately phony and rebuilds unconditionally, because make cannot see `DEV_FLAGS` change between runs.

**There is no `make prg`, and `engine.acme` has no `!to`.**
The engine object already _is_ a `.prg`: `+create_basic_starter` is unconditional, so a `-f cbm` build starts at `$0801`
with a BASIC starter, and VICE autostarts `engine.obj` as it stands — verified, it comes up with the engine's black
border.
So the A/B comparison against the cartridge costs a `cp build/engine.obj build/x.prg` rather than a build target.
Dropping the `!to` also removes the "Output file name already chosen" warning that every `-DDEVELOP` build with `-o`
used to print, including each of `make regress`'s eight.

**`make run` must keep `+easyflashcrtwrite`.**
VICE writes the cartridge image back on exit by default, which rewrites
the CRT name and — with its optimizer — drops every unused bank, silently replacing your 1 MiB artifact with a 4-bank
one that `make` then considers up to date.

### Cartridge pipeline

`src/engine.acme` → `engine.obj` and `src/easyflash.acme` → `efboot.bin`, both fed to `tools/mkcart.py`, which writes
`engine.crt` directly rather than going through `cartconv -t easy` (explicit control over per-bank placement;
`cartconv -c` validates the result).
Tile data is `!bin`'d into the image at the `TILE_*` addresses, so there is no separate asset pipeline — adding a
tile-data file means only picking an address in `lib/mem.acme` and a `!bin` in `engine.acme`.
The area's files — `map.bin`, the `colors.bin`/`screen.bin`/`pixels.bin`/`ground.bin` tileset and `area.acme` with its `%00`, `placed.acme` with its actors — are
checked in as built, so there is nothing to run before a build.
They are exported from `assets/areas/` and `assets/tilesets/` by `tools/tatort.py`, by hand and not by `make`; see
_Tilesets and areas_.
The sprite frames in `spr/hero.raw` and their colours in `spr/hero.acme` work the same way, from `assets/sprites/` and `tools/phantombild.py`; see
_Sprite sets_.

Everything about the layout follows the [EasyFlash Programmer's
Guide](http://skoe.de/easyflash/files/devdocs/EasyFlash-ProgRef.pdf);
the code cites section numbers.
Bank 0's ROMH chip holds EAPI at `$1800`, the `EF-Name:` menu entry at `$1b00` and the boot stub at `$1c00`;
banks 1-4 hold the payload.
`Makefile`'s `CART_SKIP` names the address ranges left out of the cartridge because `init_screen` builds them at
runtime, and must stay in sync with `lib/mem.acme`.

## Architecture

### Source layout

All the assembly is under `src/`, and file names in this document are relative to it: `lib/mem.acme` is
`src/lib/mem.acme`.
ACME resolves `!source` and `!bin` against the working directory, not against the including file, so every build runs
from the top of the tree — `acme … src/engine.acme` — and the sources spell their includes `src/...` while the `!bin`
data files (`map.bin`, `snd/`, `spr/`, …) stay at the top.

`engine.acme` is the link script: it sources everything else and places it — `*=` segments, the `!bin`s and the asserts
on their sizes, the guard band, and the code-segment overflow `!error`.
Read it top to bottom and you have the image's layout.

| file                  | content                                                                                 |
| --------------------- | --------------------------------------------------------------------------------------- |
| `config.acme`         | tunables, everything derived from them, and the cross-module assertions; emits no bytes |
| `actors.acme`         | the actors and the main loop: stick, movement, camera, display lists — as macros        |
| `sprites.acme`        | the multiplexer and the panel row: constants, and the code as macros — see below        |
| `init.acme`           | the start-up code at `CODE_START`, and `+init_screen`                                   |
| `scroll.acme`         | `SCROLL_*`                                                                              |
| `raster.acme`         | the IRQ chain and `last_irq`, which place the sprite code                               |
| `tiles.acme`          | `COPY_TILES`                                                                            |
| `test/autopilot.acme` | `-DAUTOPILOT`/`-DSTICK_DIAGONALS`: the scripted sticks, the freeze and `AUTOPILOT_TBL`  |
| `test/vsptest.acme`   | not part of the engine: `make vsptest`, a test for the VSP bug, see _Testing_           |
| `test/probe.acme`     | `-DHIDDEN_PROBE`: paints the screen ring to show which cells are visible                |
| `lib/*.acme`          | hardware definitions, the memory map, and `std.acme`'s macro vocabulary                 |

Code that lives in one file but runs from another's position is a macro, instantiated where it has always been emitted,
because moving code shifts everything behind it, and with it page crossings the cycle counts depend on.
So `init_screen` is placed by `engine.acme` after the modules, `+main_loop` in a segment of its own at `MAIN_CODE`, and the sprite code by `raster.acme`:
`+multiplex_sprites` at the end of the IRQ chain, `+take_frame` and `+panel_row` in `last_irq`.
`raster.acme` still decides _when_ each runs; `sprites.acme` only says what it does.
The split into these files was checked byte for byte — every build switch assembles to the same object as before — so a
reorganisation like it should be too: `cmp` the `.obj` before and after, and only a change in emitted order needs
`make budget`.

### Memory map — `lib/mem.acme`

This file is the single source of truth for the _entire_ address space: zero-page variable allocation, code/data segment
bases, and VIC bank layout.
Read it before touching anything that allocates memory.
Highlights:

- The engine runs with `ALL_RAM_WITH_IO` (`$01 = %00110101`) — no BASIC, no KERNAL.
  Startup points NMI/IRQ vectors at `EMPTY_INTERRUPT`, kills CIA timer IRQs, and never acks NMI again, so the whole zero
  page except `$00`/`$01` is free.
- VIC uses bank 3 (`$c000-$ffff`): bitmap at `$c000`, screen at `$e000`, sprite frames at `$e400`.
  Sprite pointers live at `SPRITE_PTR = SCREEN+$0400-8`.
- The area's tileset is `TILE_COLOR`/`TILE_SCREEN` (768 bytes each) and `TILE_PIXELS` (`$9600-$adff`, 6k), each base a multiple of `TILES` — see _Tile copying_ for why that alignment is worth raster lines.
- `TILE_GROUND` (`$8f80-$8fff`) says which chars of a tile are not free to walk on, see _Ground_.
  `$ae00-$bfff` is free and so is `$6800-$8f7f`; `$5000-$67ff` is `GROUND_MAP`, not linked but built at start-up — `$3400-$357f` is the map's guard band, see _The camera_, and the actors'
  tables and the display lists are at `$3600-$3bab`, the main loop at `MAIN_CODE` = `$3c00` — so RAM is not the constraint here; the code segment's ~1.1k against `SONG_DATA` is.
  The 4k of RAM under the I/O area is part of the bitmap, so `tiles.acme` toggles `RAM_ROM_SELECTION` to `ALL_RAM` around pixel writes.
- `$0200-$07ff` belongs to the cartridge boot: `EF_COPIER` (the relocated copier), `EF_TBL_RAM` (the chunk table,
  lifted out of bank 1 because the copier switches banks as it walks), `EAPI_RAM` (reserved, see below) and `EF_BUFFER`
  (staging page).
  All of it is below the lowest payload destination `$0801`, so the copy cannot overwrite the code doing the copying.

### Raster IRQ chain — `raster.acme`

One frame is a hand-timed state machine of chained interrupts, each stage re-pointing `VECTOR_IRQ` at the next.
Almost every instruction carries a `; N` cycle-count comment and each block ends with a `;--> total`;
**these comments are load-bearing** — the `+wait`/`+wait_even`/`+wait_loop` macros in `lib/std.acme` pad to exact cycle
counts derived from them.
Changing an instruction means re-deriving the padding.

Stages, in order:

1. **`LINE_0`** (`FIRST_BADLINE-3`) — double-IRQ raster stabilization via `tsx`/`cli`, verified by a `jam` if
   `VIC_RASTER` is wrong.
2. **`LINE_0+1`** — computes the VSP nop-skip count from `HARD_X` and patches `.self_modifying_branch__nops`/`__lsb` in
   place.
3. **FLD + line crunch** — `HARD_Y` iterations of `increment_vic_ctrl_y`, always totalling 25 raster lines.
   Sprites in the crunch area take a shorter 44-cycle path.
4. **VSP** — the self-modified nop field lands the badline on the right cycle.
   Guarded by `!if (>IRQ) != (>*) { !error }`:
   the critical code must not cross a page, which is why `IRQ` is `!align 255, 0`.
5. **Soft scroll**, then **sprite multiplexing** — see _Sprites_ below. The AGSP region is always 25 raster lines and
   **ends on line `AGSP_END` = 75** — measured, see _Measuring the AGSP band_ under _Testing_; it does not move with
   `HARD_Y`. The soft scroll is released just before line `SPRITE_MULTIPLEX_START` = `FIRST_BADLINE+SCREEN_ROWS+8+1` = 82, a **full
   text row past the band**, and that row of apparent slack is load-bearing: the release writes YSCROLL, and a write
   landing inside the row still being fetched can assert the bad line condition a second time in that row, so it is
   re-fetched from a shifted `VC` and the map's first 0-7 lines come out corrupt. Tried releasing at 76 to win six lines
   of sprite travel; it shows as a ragged partial row under the panel. It is scroll-offset dependent, so **a full-screen
   screenshot at one scroll position does not clear a change here** — crop the strip under the panel and compare it
   across several autopilot stops. From the VSP to the release the code is cycle exact, `+first_sprites` included; see
   _Measuring the release_.
6. **`last_irq`** — the "off-screen" budget: `+take_frame` (the camera step and the display list the main loop has
   ready), `COPY_TILES`, `PLAY_SONG` and the panel row.

`HARD_X`/`HARD_Y`/`SOFT_X`/`SOFT_Y` are not variables but `*+1` labels pointing at immediate operands inside the IRQ —
self-modifying code is the norm here, not an exception.

### Scrolling — `scroll.acme`

All four of `SCROLL_U`/`SCROLL_D`/`SCROLL_L`/`SCROLL_R` are generated from one
`+scroll_axis .vertical, .direction` macro; they differ only in which axis they walk and in the sign of every step.
They advance `SOFT_*` by `SCROLL_SPEED` and, on wrap, `HARD_*`.
`INCREMENT_HARD_Y`/`DECREMENT_HARD_Y` handle the AGSP coupling where a Y wrap shifts `HARD_X` by 16.
At the halfway point of a soft scroll they seed `COL_COPY`/`ROW_COPY` and step the
`{COL,ROW}_{MAP,SCREEN,PIXEL,COLOR}_POS_*` pointer sets,
which are the source (map) and destination (screen/bitmap/color) cursors for tile copying.

**The horizontal axis runs backwards.** `SOFT_X` and `HARD_X` step _against_ the map cursor, so `SCROLL_L`
(`.direction = -1`) increments both — the VSP delay in `raster.acme` is `39-HARD_X`, which is where the inversion comes
from. The macro carries `.soft_direction` (`= .direction` vertically, `= -.direction` horizontally) for exactly this:
anything reading or stepping `SOFT_*`/`HARD_X` keys off `.soft_direction`, everything else off `.direction`. Getting
that wrong swaps the copy trigger between the two horizontal directions and is invisible in a screenshot.

The tunable constraints that used to be comments are now `!error` assertions at the top of the file:
`(SCROLL_ROWS-1) % TILE_ROWS` and `(SCROLL_COLS-1) % TILE_COLS` must be zero, because the direction-reversal cursor
jump is expressed in tiles and ACME's division truncates.

### The map is one area — and the camera

**The map is a single Zelda-style area of `AREA_COLS`×`AREA_ROWS` = 32×32 tiles**, which at 24×16 pixels a tile is about
2.4 by 2.6 screens.
That is the whole world model: there is no larger address space the area sits inside, and no world dimension other than
`AREA_COLS`/`AREA_ROWS`.
Several areas, and moving between them, is a later problem — nothing in the tree knows about more than this one.

`map.bin` **is** the map: `AREA_COLS*AREA_ROWS` = 1024 bytes at `TILE_MAP`, row major with an `AREA_COLS` byte
stride, so a tile index lives at `TILE_MAP + row*AREA_COLS + col`.
`engine.acme` asserts the file's size against `AREA_COLS*AREA_ROWS`, because a map of the wrong shape assembles happily
and then scrolls garbage.
`config.acme` asserts that the map is a power-of-two number of whole pages, which is what lets `wrap_add`/`wrap_sub` confine a
cursor to it with a single `and` — see below.

Two consequences worth having in mind before touching the copy or scroll code:

- **The map cursor is a plain 16-bit offset**, not a (row, column) byte pair. `COL_MAP_POS_LO`/`_HI` and
  `ROW_MAP_POS_LO`/`_HI` hold `row*AREA_COLS + col`, and `init_ptrs` adds `TILE_MAP` to produce the absolute address the
  copy loop self-modifies into `.map_loop`. Because `TILE_MAP` is page-aligned and the offset is under 1024, that add is
  still just `adc #>TILE_MAP` on the high byte.
- **A tile step is not an `inc`.** Along the map that is ±1 with a carry, down it is ±`AREA_COLS` with a carry.
  `scroll.acme` does it with `wrap_add`/`wrap_sub` and a `MAP_PAGES` mask, so a cursor physically cannot address outside
  the map; `tiles.acme`'s `+step_map_ptr` does it unmasked inside a single copy, which is safe because of the guard
  band after the map — see _The camera_ below. Verified: instrument `COL_MAP_POS_*_TMP`/`ROW_MAP_POS_*_TMP` against `TILE_MAP` ..
  the end of the guard band in the copy epilogue and it never fires, over ~6500 frames of the stick going round all four
  corners of the camera's range, 256 frames per diagonal.

**An area _is_ five data files**: `map.bin` plus the tileset it indexes into — `colors.bin`, `screen.bin`, `pixels.bin`, `ground.bin` —
and two source files, `area.acme` with its `AREA_BACKGROUND` and `placed.acme` with its actors.
They are what the engine loads, and they are export output of the `demo` area in `assets/areas/`, drawn with the
`forest` tileset — see _Tilesets and areas_.
The engine knows exactly one area; the editor already keeps several, and export picks which one the build gets.
The `forest` tileset fills 112 of the `TILES` = 128 slots and the `demo` map uses 74.

The area before this one was cut out of a larger world atlas by a throwaway script, and both are gone.
`git log -- map-world.bin tools/mkarea.py` has them, but that art is not to come back — see _Tilesets and areas_.

**The tileset is per area, not global.** That is what lets `TILES` be 128: an area only references its own tiles, so
their indices are dense `0..n-1` and each plane is `TILES` bytes wide regardless of how many are actually drawn.
A megabyte of flash makes a tileset per area free, and areas that share a look can share one.
One thing follows: **a map index means nothing outside its own area**, so nothing may compare an index in one area's
`map.bin` against another's.

### Ground — what a tile is to walk on

`ground.bin` is a byte per tile at `TILE_GROUND`: bit _n_ is set if char _n_ (`tile_row*TILE_COLS + tile_col`) is not free,
and the top two bits say what the marked chars are, `GROUND_WALL`, `GROUND_WATER` or `GROUND_HURTS` in `config.acme`.
One kind per tile is the price of the byte; marking per char is what lets a shoreline run through a tile.
A free tile is 0, so test the char bits before the kind.
`GROUND_KINDS` in `tools/c64area.py` is the same list; the `.tileset` spells it as two rows of `.`, `#`, `~`, `!`.

**The actors do not read it but `GROUND_MAP`**, a byte per char of the area (6k at `$5000`) that `build_ground` makes out of
`map.bin` and `ground.bin` at start-up, in about a third of a second. It has to run again whenever either changes.
Its lower three bits say whether this char, this or the one to the right, and this or the one below stop actors, so a box of one char
finds out about whatever side it moves to with one look, wherever it stands. Looking up map, tile and bit each time was up to 450
cycles for one actor.
Walls and water stop actors alike; `GROUND_SOLID`, the fourth bit, is a wall only, for missiles. `GROUND_HURTS` stops nobody and does nothing yet.

The main loop's movement code calls `row_ahead`/`col_ahead`, the same for the hero and everybody else, and only when the foot
box (`FOOT_*`, one char) is flush with the chars and about to enter new ones, every fourth step.
y goes first and x from where y led to, which makes the hero slide along walls; other actors turn round.
**There are `GROUND_LOOKS` (6) looks a frame for all actors but the hero**, and who gets none stands still for that frame. That is
the way to save time here: skipping the look instead would let an actor into a wall.
An actor that stands in a wall or in water already is not stopped until it is out; several of the demo's start in the lake.

**With `-DAUTOPILOT` or `-DSTICK_DIAGONALS` the hero ignores the answer** (`SCRIPTED_STICK`): the scripts have to scroll to the
area's corners whatever stands there. So no `make` target sees a collision, only the time it takes.

### The camera — the whole area is visible, and nothing outside it

**The camera is real state**: `CAMERA_X`/`CAMERA_Y` in `lib/mem.acme`, and it is **the map position at the top left of
what is visible, in units of 2 pixels**, the only step it ever takes, so a byte per axis is enough: 0-231 and 0-173.
The map pixel is `2*CAMERA_X + CAMERA_X_ODD`; the odd pixel comes from the start position and never changes.
It follows the hero, one unit a frame at most, within its bounds; see _Actors_.

Because it is the visible picture's corner, the bounds are simply 0 and the map's size less `VISIBLE_W`×`VISIBLE_H`:
every pixel of the area can be shown and no pixel outside it ever is. `VISIBLE_W` = 304 and `VISIBLE_H` = 165 are
measured, not derived — the AGSP band covers the top of the display window and pushes the last rows of screen matrix
past the bottom border, 38 column mode clips the sides, and the edge cases are a pixel either way.

**The picture is smaller than the screen matrix, so the copies fill cells around it that are never displayed**, and at
the clamps those cells lie past the map's edge. Two things make that harmless:

- **The map cursors wrap**: `scroll.acme` steps them with `wrap_add`/`wrap_sub` modulo the map, so a cursor left of
  column 0 or above row 0 addresses the opposite side.
- **The guard band**: `engine.acme` links the map's first `TILE_MAP_GUARD_ROWS` = 12 rows again straight after it, at
  `$3400-$357f`. A copy steps its own pointer forward unmasked, up to 12 tile rows for a column copy, and the guard
  makes what it reads past the last row the wrapped map rather than whatever follows `TILE_MAP` — valid tile indices,
  so the plane reads stay inside their page (see _Tile copying_). It costs nothing at runtime, only 384 bytes.

What those cells show is the opposite edge of the area, and no camera position displays them.

Four things about the clamp that are not obvious:

- **`init_screen` knows nothing of the camera**, calling `SCROLL_L` directly. The startup fill scrolls a whole
  screen width and must not be clamped; `CAMERA_*_INIT` is then written after the fill to match where it left the
  camera.
- **The camera keeps the parity of `CAMERA_*_INIT_PX`**, and `CAMERA_*_MAX` is rounded down to it. So a bound of the other parity costs a pixel of map at that edge and never shows
  a pixel outside it. Today that is one pixel at the left, right and top, and none at the bottom. Making the start
  even would need an odd soft-scroll start, which the half-way copy trigger does not tolerate at speed 2.
- **`CAMERA_*_INIT_PX` is measured, not derived**, and `MAP_INIT_COL`/`MAP_INIT_ROW` do not give it to you: the
  sub-tile offsets `TILE_COL`/`TILE_ROW` come into it too. It is what calibrates the camera against the picture.
  **`MAP_INIT_*` is what it is calibrated against**, so moving the initial cursor invalidates it — re-measure both.
- **`tools/camcheck.py` re-measures all of it**: it builds an area whose border is a different solid colour on each side,
  and reads the colour runs off screenshots parked in two corners; its docstring has the recipe. A wrapped colour at an
  edge means the bound is too generous, a short edge run means map is hidden. Neither `RING_PHASE` nor the copy code
  moves the picture against the camera — the derived `HARD_*_INIT` keep it in place, and a phase change was checked this
  way — but anything that changes the AGSP band, the borders or `init_screen` needs a re-run.

### Sprites — `sprites.acme`

Two disjoint sets share the eight hardware sprites, and the split is what keeps the crunch band's timing honest.

`PANEL_SPRITES` (8) all share one Y — `PANEL_Y` = `SPRITES_TOP_Y` = **54** — one hardware sprite each, single colour,
meant for hitpoints, weapons, text. `last_irq` writes them straight out and they take no part in the sort or the
multiplexer. **Sharing one Y is mandatory**: the
44-cycle crunch path is `63-19`, i.e. all eight sprites DMA-active across the whole band, so staggering them would need
the FLD/crunch loop to carry a per-line cycle count.
`PANEL_Y` is a compile-time constant rather than a table byte, which is what makes staggering them impossible rather
than merely wrong — and saves the `lda` a cycle, since an immediate is 2 and an absolute load 4.
**The X positions are a compile-time list, not a table.** `+panel_x_row` in `sprites.acme` names one 9-bit X per sprite
and the assembler splits each into the `$d000+2i` immediate and its bit of the `$d010` msb byte — the same
asl-and-take-the-carry split the multiplexer does for `SPRITE_LIST_X`, except that one moves every frame and the panel does
not, so there is no reason to pay for the shift eight times a frame. Doing it at runtime instead would cost **+48
cycles**, because accumulating the carries needs a `rol` into a zero-page byte per sprite. It also removes the second
table: nothing can now disagree with `PANEL_X_MSB`, and a position outside 9 bits is an `!error`.

**The colours and frames are not tables either, but patched immediates** — `+panel_content_row` lists them, and
the frames are the panel's live content, the icon or glyph each slot shows. To change slot _i_, store into the code:
`PANEL_COLOR + i*PANEL_STRIDE` and `PANEL_FRAME + i*PANEL_STRIDE` are the operands of its `lda #`s, and the stride is
asserted. That is one `sta abs` per change against a load per slot per frame, and nothing to seed at start-up.

The whole panel block is **190 cycles**, 3 raster lines of the off-screen budget, so it is the biggest single item
there after `COPY_TILES`. It was 242 before `PANEL_Y` became an immediate (−2), the X list stopped being a table (−18)
and the colours and frames became immediates (−32).

**The panel fills the visible part of the band exactly, and only one Y does that.** A sprite at `y` displays
`y+1 .. y+21`, so:

| derivation                            | value | what breaks one line off it                                            |
| ------------------------------------- | ----- | ---------------------------------------------------------------------- |
| `AGSP_END - SPRITE_HEIGHT`            | 54    | higher: band lines with no sprites that the 44-cycle path times as full |
| `VERTICAL_BORDER_TOP - 1`             | 54    | lower: the top of the panel is eaten by the border                     |

Both give 54 because the band's visible part — `VERTICAL_BORDER_TOP` (55) through `AGSP_END` (75) — is 21 lines and a
sprite is 21 lines: it fits with no margin either side. `config.acme` asserts the equality, guarded on RSEL, because the
alignment is the intent and would drift silently otherwise; the debug build runs RSEL set, opens the border four lines
earlier and lines up with nothing.

The panel used to sit at 60, where its bottom six rows hung over the first lines of the map. Moving it up costs no
world-sprite travel: `SPRITE_FLOOR` = `SPRITES_TOP_Y + SPRITE_HEIGHT + 1` is where the panel gives the hardware back, and
at 54 that is **76** — but the multiplexer cannot start before `SPRITE_MULTIPLEX_START` = 82 whatever the panel does, and
that line cannot move (stage 5 of the IRQ chain). Lines 76-81 are black: `$d011` stays in invalid mode until the release,
so the map begins on line 82. `+first_sprites` uses them to set up the first four world sprites.
Verified: moving the panel changes nothing below the band, pixel for pixel — the removed sprite steal on 76-81 does not
reach the VSP or the soft-scroll release.

The assertion `SPRITE_FLOOR > AGSP_END` is the one that guards correctness rather than screen area: a world sprite
going DMA-active _inside_ the band would make the per-line steal vary and mistime the whole AGSP.

The world sprites are below that, two hardware sprites each — a hires overlay over a multicolour one — multiplexed over
`SPRITE_SLOTS` (4) pairs. `VIC_SPRITE_MULTICOLOR` is flipped between the two: `last_irq` clears it for the panel row,
`+first_sprites` sets `%10101010` once the panel row's last line, `AGSP_END`, is over.

**The multiplexer shows a display list and knows nothing else.** There are two at `SPRITE_LISTS`, `SPRITE_LISTS_FLIP`
apart: y, x, the two colours and the frame, up to `SPRITES` (24) entries sorted by y. The main loop writes one while the
other is on screen, and `last_irq` swaps them, which is only a different start index.

**The first four sprites of a list are set up in the black lines**, by `+first_sprites`, between the band and the soft-scroll
release, so a list can start at `SPRITE_FIRST_Y` = 81, and a sprite's first line is the map's first, 82.
Every path through it has to take the same number of cycles, because the release after it counts on that.
It has to wait for line 76 before it touches anything but the y registers: started earlier, the panel's last line jumps to
the new sprite's x. It has no time to look at the list's length, so the main loop fills a short list up with entries at
`PANEL_Y`, a line that is over.

**Sprites are clipped at the top by the main loop**, `+clip_sprites`: one that belongs above `SPRITE_FIRST_Y` starts there with a frame
of its own, its remaining lines moved up to the top. There are 4 pairs of such frames per list at `CLIP_FRAMES`, each
remembering what it holds, so a picture that stands still costs nothing. A line takes about 75 cycles, and four sprites at
once do not fit the frame: `CLIP_BUDGET` = 24 lines is what one frame may spend, a sprite that gets none is left out of it,
and who comes first goes round. So one or two slide in smoothly, and more than that at once flicker.

Which half of a pair is which follows from that `%10101010` and from sprite priority, and it is what the otherwise
opaque `ACTOR_COLOR_A`/`ACTOR_COLOR_B` naming rests on. Pair _r_ owns hardware sprites `2r` and `2r+1`:

|       | hardware sprite | mode        | frame              | colour                       |
| ----- | --------------- | ----------- | ------------------ | ---------------------------- |
| back  | `2r+1` (odd)    | multicolour | `ACTOR_FRAME`      | `ACTOR_COLOR_A` → its `%10`  |
| front | `2r` (even)     | hires       | `ACTOR_FRAME + 1`  | `ACTOR_COLOR_B`              |

The even sprite is in front because lower sprite numbers win priority, so the hires half overlays the multicolour one.
The multicolour `%01` and `%11` colours are not per sprite — they are `VIC_SPRITE_MULTICOLOR_01`/`_11`, written once at
startup (brown and grey).

### Actors — `actors.acme`

**An actor is what the game logic sees, a sprite is what the multiplexer shows**, and data only goes from the first to
the second. An actor has a position in the area that does not change when the camera moves; a sprite is a screen
position, a frame and two colours for one frame.

**Everything in the world counts in units of 2 pixels**, like the camera: actor y is a byte, 0-255. x is 0-383, so
`ACTOR_X` counts double units and `ACTOR_X_ODD` has the odd one in bit 7; visibility needs only `ACTOR_X`. Raster lines
start below the conversion: `SPRITE_LIST_Y` is in lines because the multiplexer compares it with `VIC_RASTER`.
The conversion's offsets, `SCREEN_OFFSET_X`/`_Y`, derive from the camera's calibration and are checked pixel for pixel.
Slow actors do not move every frame: `ACTOR_SPEED` is a pattern of 8 frames.

**An area has the hero and up to 15 others**, `PLACED_MAX` = `ACTORS`-1, villagers included. Actor 0 is the hero, actor _n_ is
row _n_-1 of the area's table, and `load_actors` fills the tables from it at start-up and when the hero starts over; there is no spawning in between.
**All of them move all the time**, wherever the camera is. Letting those far away sleep was tried: it saved 800 of 1650 cycles on
average and nothing in the worst frame, where everybody is near.

**An attack is an entry in the same tables**: actor _n_'s is number `ATTACKS`+_n_, so the owner is known from the number and there
is nothing to allocate. It is in `ACTOR_ORDER` only while it lasts, which is what makes it sorted and shown like an actor;
`ALIVE` counts both, and taking a number out of the order (`remove_actor`) is all it takes to die until the area is entered
again. So far only the hero attacks, `+hero_attack`. An attack has no `ACTOR_SPEED`, so the main loop leaves it where that puts it.

- The sword stays beside the hero, whatever the ground. Its x may leave the area at the left and wrap, which the modulo 256
  compares take; its y may not, the order is by y.
- The missile starts at the hero's own position and flies 4 pixels a frame until it hits somebody or a `GROUND_SOLID` char, or
  leaves the picture. It looks at the char under the middle of its foot box, not of its picture, so it can fly where the hero can walk.
- `HERO_WEAPON` says which one fire gives; the space bar switches it, and `show_weapon` colours the two panel slots.

`make regress` swings the sword in the first 64 frames of the script and shoots in the 32 after them.

**The mechanics are to be those of a small RPG**, with levels and feats later, so nothing dies of one hit: `ACTOR_HP`, `ACTOR_ATTACK` and
`ACTOR_DEFENCE`, from the types or `HERO_*_INIT`, and `hurt_actor` is the one place that does the sum. An attack's `ACTOR_ATTACK` is its
owner's plus the weapon's, set when it starts. `ACTOR_HURT` counts the frames somebody blinks and cannot be hurt again; it has
to cover the time a sword is out, or that hits in every frame.

- Touching somebody whose attack is not 0 hurts the hero, `+touch_hero`, unless they are blinking.
- At 0 the hero starts over: `load_actors`, and then `HERO_WAITS` ignores the stick until the camera, which can only go a step a
  frame, is back there. That takes up to 4 seconds, and saves redrawing the screen.
- With `SCRIPTED_STICK` the hero gets the hit points back instead, because the scripts have to scroll on.
- `random` steps every frame and on every hit, from a fixed seed, so a scripted run always gives the same picture.

**The types are `assets/actors.types`**, a text table for all areas, edited by hand; `tools/c64actor.py` describes its
columns and exports it as `types.acme`. Areas name types, so rows can move; the engine's numbers are the row's.
**Where actors stand is part of the area** and edited in Tatort (`A`), whose Ctrl+E writes `placed.acme` and
`types.acme`. Tatort reads the types at start-up and draws the test patterns, which only the engine has, as boxes.

**A type's routine is `act_<name>` in `actors.acme`**, called once a frame for each actor to set `ACTOR_DIR`; the
main loop does the moving and turns it round at the edges, walls and water. `act_walk` is 0: no routine, and no call. A new one needs only
the label and a row using it, the tools find it by the label.

**The logic runs in the main loop, not in an interrupt**, in the time the raster chain leaves over. `FRAME_READY` hands
the camera step and the finished list to `last_irq` together, so the picture and its sprites cannot disagree. Logic that
is late costs the game a step and never the raster timing. The code there must not use a 7 cycle instruction
(`inc abs,x` and the like, the stabilisation at `LINE_0` allows for 6) and must leave `$01` alone.

**`ACTOR_ORDER` is sorted by world y**, not by screen y, so scrolling and actors coming into view leave it alone and one
insertion pass a frame is cheap. Sorting by screen y made one sprite leaving at the top cost ~26 raster lines.

**The list is thinned until it fits, in the main loop.** A slot is busy for `SPRITE_HEIGHT` lines, so sprite _n_ of the
list can only use slot `n % SPRITE_SLOTS` if it is that far below sprite `n-SPRITE_SLOTS`, _and_ the multiplexer has had
`SPRITE_SETUP_LINES` for it after the one before, plus `SPRITE_ENTRY_LINES` if it had to wait for the slot. If not, the list takes every 2nd, 4th, 8th ... sprite in y order and
the others on the following frames, by `SPRITE_PHASE`. Thinning **in y order, not by actor**, halves the density of a
cluster instead of leaving its members to collide; `SPRITE_SLOTS` sprites always fit, so nothing ever vanishes.
Leaving out the set-up time is what an earlier version did: with slots coming free together, sprites were skipped or
showed their first lines at the old x. Evenly staggered test sprites never showed it.

The phase only advances with the game, so a frozen autopilot freezes the flicker too, which `make regress` depends on.

### The band can hide sprites — `$d01b` over invalid mode

Not used: the top edge is smooth without it, see `+clip_sprites` above. But established and worth not re-deriving.

A sprite cannot be started mid-image (`Cr(MCBASE)` reaches only non-row-multiple values and needs a cycle-15 write per
line), so partial visibility needs either pre-shifted frame data or a mask. **The band is already a usable mask.**

- `vic-ii.txt` §3.7.3.9: in **idle state** the g-access reads `$3fff`, or **`$39ff` when ECM is set**, and repeats
  that byte across the line. Bank 3 → **`$f9ff`**, currently the unused 64th byte of `SPRITE_FRAMES` block 87.
- §3.7.3.8: in **invalid bitmap mode 2** (`ECM/BMM/MCM = 1/1/1`, which `CTRL_Y_INVALID` + `CTRL_X` already
  select for the band) every bit pair renders black, but `10` and `11` count as **foreground**.
- §3.8.2 spells the trick out: "by setting the sprites to appear behind the foreground graphics, the foreground
  graphics will actually become visible as black pixels overlaying the sprite pixels." Foreground/background is
  decided by **MCM in `$d016` alone**, "independently of ... the BMM and ECM bits", and that "is also valid for the
  graphics generated in idle state."

So `$f9ff = $ff` makes the band black _and_ foreground: any sprite with its `$d01b` bit set is hidden behind it, while
the panel sprites keep theirs clear and stay on top.

Both halves were verified with a standalone test program rather than by surgery on the band (`x64sc` and `x64` agree):
in invalid bitmap mode 2 a `MxDP=1` sprite is masked while a `MxDP=0` control sprite beside it stays fully visible,
and flipping `$d01b` mid-frame cuts a sprite horizontally at exactly the line of the write — so **`MxDP` is sampled
per pixel, not latched per sprite.** Isolating it in ~60 lines of ACME was far cheaper than instrumenting the
cycle-exact loop, and is the right move for any similar "does the VIC really do X" question.

Two caveats before building on it:

- **Crunch lines are not idle.** §3.14.4: a crunched line stays in display state, so there the mask comes from real
  bitmap data and leaks wherever the art has `00`/`01` pairs. The band's bottom `HARD_Y` lines are the crunch ones.
- **Inside a closed border there is no mask at all** — §3.8.2, last paragraph: when the vertical border flag is set
  the graphics sequencer output is turned off entirely. So the mask spans `VERTICAL_BORDER_TOP` down, and opening the
  border _extends_ it upward rather than destroying it.

The remaining blocker for using it is not the mask but the hardware: sprites still cannot be displayed above
`SPRITE_FLOOR`, so the panel would have to move up into the border region, which means opening the vertical border and
teaching the band loop to tolerate a varying number of active sprites.

### Tile copying — `tiles.acme`

Copying a whole column or row of tiles doesn't fit in one frame's raster budget, so it's split across
`COPY_COL_FRAMES`/`COPY_ROW_FRAMES` frames. `COPY_TILES` (called once per frame from `last_irq`) dispatches on the
`COL_COPY`/`ROW_COPY` counters into `copy_col_tiles1/2` and `copy_row_tiles1/2`, which set `ITERATIONS` and fall into
one shared `copy_*_tiles` body.
The char copy itself, `+copy_tile_char`, is **inlined into every slot** rather than called: the slot knows its char
at assembly time, so a `jsr`/`rts` would be 12 cycles a char for nothing.

**Even and odd slots copy in opposite orders**, the same trick as in the sprite multiplexer: each leaves the registers
and the memory configuration exactly as the next one wants them.
The bitmap needs `$01` at `ALL_RAM` (half of it is under I/O) and colour RAM needs I/O, so an `.up` slot writes colour
and screen, switches to `ALL_RAM` and writes rows 0..7 with `iny`; a `.down` slot writes rows 7..0 with `dey`,
switches back to I/O and writes screen and colour at `y = 0`.
That is one `$01` switch and no `ldy` per char instead of two switches and an `ldy`.
A period of 2 (the row copy, `TILE_ROWS`) alternates on its own; a period of 3 (the column copy, `TILE_COLS`) ends a tile on an `.up` slot, so
`.slots_end` hands slot 0 back I/O and `y = 0` once per tile, and the entry dispatch and `.epilogue` set the mode for the
slot they enter and leave.
**Along a column copy the pixel stores are self-modified `sta abs,y`.** The chars are consecutive in the bitmap, so
each row store is `sta BITMAP+row,y` with the operand's high byte patched to the current bitmap page and `y` the
char's offset in it: 5 cycles a store, and no `iny`/`dey` at all, against 6 plus the step for `sta (zp),y`. `y` goes
+8 a char; when it wraps, the variant's `.page_cross` moves to the next page (wrapping the 8k ring at `$e000`) and
`.patch_page` rewrites the 24 store operands of that variant. The screen and colour pointers carry a bias of `-y`
so they keep `sta (zp),y`, which makes their per-char step -7; the screen ring wraps at exactly the char the bitmap
ring does, so `.page_cross` handles both. The prologue and epilogue of `copy_tile_chars` convert to and from the plain
pointer format, so nothing outside the copy sees any of it, and a variant skips the patch when it still holds the
page from the last frame. The patch addresses come from `PIXEL_STORE_UP_BASE`/`_DOWN_BASE`, and every store asserts
it sits where they say, so a layout change cannot silently patch the wrong bytes.
The row copy keeps `sta (zp),y`: each of its chars is 320 bytes on, a new page every time.

**The slots run without a `clc` or `sec`.** Along a row copy every path through `iterate_dst_ptrs` leaves the carry
clear, because each high byte it adds to stays far below `$ff`. Along a column copy the carry is *set* between slots:
`tya; adc #7` is +8 with it set and leaves it clear unless `y` wrapped, and the following `sbc #6` is -7 with it
clear and leaves it set unless it borrowed. Only the entry dispatch, the row copy's map step and the rare paths
(`.page_cross`, the borrow) set it explicitly. Adding an instruction that touches the carry inside a slot breaks the
pointer arithmetic silently.

Two things were checked and do not help here: the illegal opcodes (the hot path is plain loads, stores and adds, and
nothing like `lax`/`sax`/`sbx` shortens any of it), and patching per-frame arguments into the code instead of passing
them in zero page (`ITERATIONS`, the phase, the variant are per frame or per tile, a few cycles in all).

The per-frame loop is **unrolled by the tile cycle and specialised on the fixed coordinate**: along a column copy the
tile row is fixed and the sub-column cycles, along a row copy the reverse. That makes the sub-char a compile-time
constant per slot, and lets the map byte be fetched once per tile rather than once per char. A frame boundary can
fall anywhere in the cycle, so the loop is entered at the slot the previous frame stopped on and each slot has an exit
recording where to resume; the invariant is that the saved map pointer addresses the tile holding the _next_ slot,
which is why the slot-0 exit (meaning "tile finished") steps it on. Slot, exit and variant bodies must stay
equal-sized so they can be reached by `base + n*SIZE` — all three are asserted.

**`TILES` = 128 is a timing constant, not just a capacity.**
`copy_tile_char` reads ten planes with `abs,x` indexed by the tile, and `abs,x` costs an extra cycle when `base_lo + X` crosses a page — so with the old `TILES` = 185 the planes sat at arbitrary offsets and most of those reads paid it.
Every plane base being a multiple of a power-of-two `TILES` ≤ 128 makes the crossing impossible instead of merely unlikely.
Measured, sustained diagonal, `SCROLL_SPEED` 2: the frame ended on raster line **46 before and 44 after**, i.e. it is what brought that workload back under the limit of 44.
`config.acme` asserts the alignment per plane, because getting it wrong costs cycles silently in code whose `; N` comments still look right.

**The copy works on its axis' cursors in place.** `copy_tile_chars` and everything under it is instantiated once per
axis, and `+copy_axis` points the `COPY_*` symbols at that axis' `COL_*_TMP`/`ROW_*_TMP` bytes, so every `(zp),y`
operand and patched address is fixed at assembly time. There used to be a third tier of pointers shared by both axes,
copied in and out every copy frame; dropping it was worth two raster lines.

Keep an eye on the code segment. It runs `$0885-$1b77` against `SONG_DATA` at `$2000` in the dev build — about 1.1k of headroom since the main loop moved out, after
inlining the char copy cost ~360 and the page patching ~200, and `-DDEVELOP -DDEBUG` takes another ~70 — and
unrolling here eats that margin fast: expanding the loop per entry point instead of sharing it cost ~900 bytes. ACME
only _warns_ when the next segment starts inside this one, so an overflow silently gets the tail of the code overwritten
by the song binary and shows up as a dead engine, not a build failure — `engine.acme` now turns that into an `!error`.
`acme -v2` prints every segment's extent, which is the quickest way to re-check the margin.
A byte saved _before_ `IRQ` (init, scroll, joystick) is not a byte of headroom: it only widens the `!align` padding,
until the padding passes a page and `IRQ` moves down by 256. That move is free for the timing — everything behind it
keeps its page offsets — which is also why code before `IRQ` can change without a `make budget`.

`init_screen` in `init.acme` fills the initial screen by calling `SCROLL_L` + `COPY_TILES` in a loop rather
than duplicating the copy logic. It only exercises the _row_ path, which makes it a good first check after touching
`tiles.acme`: if the row copy is broken the screen comes up empty.

### Tilesets and areas — `tools/tatort.py` and `assets/`

**No art from existing games**, however it is converted: the repo is public.
Tilesets are either authored as `.tiles` text or generated with AI image tools and converted.
The same goes for anything whose licence would bind the repo, which rules out share-alike packs such as LPC.

**The source of truth is the editor's format**, described in `tools/c64area.py`:
a tileset is `assets/tilesets/<name>.tileset` — JSON, one hex VIC colour per multicolor pixel, the `%00` by name — and an
area is `assets/areas/<name>.map` (the 1024 map bytes as they stand) plus `<name>.area` naming its tileset.
Storing colours rather than bit pairs is what makes a tileset editable: which colour lands in `%01`, `%10` or `%11` is
decided at export, the way `mktiles` decides it, most-used in `%11`.
**A slot is its sheet position** (8 across) and only moves when the editor moves it, renumbering every area that uses
the tileset — so map bytes stay valid across tileset edits, which `mktiles`' packing could not promise.

`tools/tatort.py`, the tile and area editor (PySide6), edits both.
It refuses what the hardware cannot show — a fourth colour in a char cell — and outlines the
sprite-pointer cells of `RING_PHASE`, in magenta where the tile placed there will blink.
**The root `map.bin`/`colors.bin`/`screen.bin`/`pixels.bin`/`ground.bin`/`area.acme`/`placed.acme` are export output**, written by the editor's Ctrl+E or
`tools/c64area.py export <area>`, and still checked in so the build needs no Python.
Edit the area, not them: an edit to the exported files is lost on the next export.
Exporting the `demo` area reproduces the checked-in files byte for byte, which is the test of the encoder.
`tools/c64area.py check` validates every tileset and area and lists blinking pointer cells.

`tools/mktiles.py` compiles a `.tiles` text source — one character per multicolor pixel, multi-tile objects, generated
wang transition sets — and is now an import format: `tools/c64area.py import-tiles` turns its output into a tileset,
keeping its slots and block names.
`mktiles.py`'s docstring documents the directives.
Two converters produce `.tiles`/`.bin` from images:

- `tools/sheet2tiles.py` cuts a gridded sheet into `.tiles` text — the path for AI-generated tile sheets.
  Ask for a top-down sheet on a strict 16×16 grid with one dominant field colour per biome; a 16×16 source tile
  becomes one 24×16 C64 tile, which is nearly square on screen. The output is meant to be touched up by hand.
- `tools/img2area.py` turns a scene image straight into all the area files. It only suits field-like terrain:
  a scene that never repeats has no tiles to share, so the reduction to 128 tiles is where it falls apart.

`tools/c64gfx.py` owns the byte layout and the palette for all three, so they cannot drift apart.
`tools/ringcheck.py` reports which visible cells the sprite pointers can still spoil and which tiles are to blame —
the art half of _The sprite pointers sit in the screen ring_ below.

**`%00` is a property of the area**, `AREA_BACKGROUND` in `area.acme`, and it wants to be the colour the area is
mostly made of rather than black.
A cell has only three colours of its own, so a free field colour is what makes a field-plus-outline tile immune to the
sprite pointers and what leaves room for two terrains to meet inside one cell.
A tileset records its `%00` and the `.bin` files do not, so every tool that writes them writes `area.acme` beside them;
`forest` is drawn against `GREEN`.

`assets/` is git-ignored except for `tilesets/`, `areas/`, `sprites/`, `actors.types` and `tiles/*.tiles`, the only things in it that are inputs.

### Sprite sets — `tools/phantombild.py`

`tools/phantombild.py` is the sprite editor.
`tools/c64sprite.py` describes the format and has no GUI in it: a set is `assets/sprites/<name>.sprites`, JSON, up to 48
world sprites, each a multicolour half and the hires overlay in front of it.
It stores **bit pairs, not colours**, unlike a tileset: which pair a pixel is decides whose colour it follows, and there
is no encoder that could choose.
A set also keeps named animations — slots, speed, ping-pong — which are for the editor's preview only:
the export does not carry them and the engine has no notion of one.

**`spr/<name>.raw` and `spr/<name>.acme` are export output**, written by the editor's Ctrl+E or `tools/c64sprite.py export <name>` and checked in
like the area's files; `make check-assets` compares them.
Slot _n_ is frames `2n` (multicolour) and `2n+1` (overlay), i.e. `SPRITE_FRAMES_BASE + 2n` in `ACTOR_FRAME`, and the
`.raw` ends with the last used slot.
`engine.acme` loads all of `spr/hero.raw` — another set means changing that `!bin` and the `!source` of
`spr/hero.acme` — and fills the frames up to
`TEST_FRAMES_END` with test patterns, because the test actors use them.

**The colours reach the engine as constants in `spr/<name>.acme`.**
`%01` and `%11` are `SPRITE_MULTICOLOR_01`/`_11`, one pair for the whole screen: two sets in one build have to agree on
them, and ACME rejects the second definition if they do not.
Every used slot defines `HERO_<SPRITE>_FRAME`, `_COLOR_A` (`%10`) and `_COLOR_B` (the overlay), named after the sprite, or
its slot number if it has no name.
`%10` and the overlay's colour belong to an actor, not to a frame, so which actor uses which constants is `+actor_table` in
`actors.acme`, by hand.
Naming or renaming a sprite renames its constants, and the build then stops at the old name rather than showing the wrong
sprite.

`tools/editorkit.py` is what the two editors share: sheet, pixel editor, swatches, undo and the window's plumbing.
It knows neither tiles nor sprites, so a change there has to be tried in both.
`QT_QPA_PLATFORM=offscreen` plus `QTest` and `Window.grab()` drives either one without a display.

### The sprite pointers sit in the screen ring — `RING_PHASE`

Screen memory is a **1024 byte ring** — `tiles.acme` masks a cursor's high byte with `%11111011`, and the VIC's `VC` is
a 10 bit counter — and the VIC reads the sprite pointers from `SCREEN+$3f8`, which is inside it.
So ring offsets **1016-1023 hold the eight sprite pointers instead of screen codes**, and the char cells that map there
take their `%01`/`%10` colours from bytes the multiplexer rewrites every frame.
That is the blinking cells in the map, and the README's "give priority to colour `%11`" note is the art side of the
same problem.

Which cells they are is a free parameter, and the geometry is worth knowing before touching any of it:

- **The mapping is forced, not chosen**: char `(mc, mr)` of the area lives at ring offset
  `(RING_PHASE + mc + SCREEN_COLS*mr) mod 1024`, with `+1` per column and `+40` per row, because the VIC's `VC` counts
  up as it scans. There is no sign freedom to get wrong.
- **The spoiled cells are fixed map cells**, not screen positions — they do not move with the camera, so a given cell
  is spoiled at every camera position that shows it.
- They land in **runs of up to 8 consecutive chars within one map row**, in clusters of two or three adjacent rows, and
  the clusters repeat **every 26 rows**: `26*SCREEN_COLS = 1040 = 1024 + 16`, the same 16 chars `INCREMENT_HARD_Y`
  corrects `HARD_X` by on a Y wrap.
- **Every one of them can be seen**: the camera reaches each edge of the area (see _The camera_), so no phase can park
  a cluster out of sight. What the phase still decides is how many land on the map at all — **32 to 64**, because the
  area's 96 char columns do not tile the ring evenly and a run can fall off the end of a row. Getting below 32 needs
  the art (`%00` plus one colour per affected cell) or a real fix such as the `$d01b` mask.

`RING_PHASE` is **344**: one of the 11 phases with 32 cells, chosen on that alone so it holds for any map, and
tie-broken on the current area's art — 6 of its 32 cells blink on the `demo` map, `tools/ringcheck.py` names them.
Before the camera reached the edges it was 544, which parked 24 of its 56 cells in the rows the clamp used to hide;
with those rows visible it would show all 56. The plain pairing — screen cursor 0 at `MAP_INIT` — is phase **741**
with **59**. `tools/ringphase.py` enumerates all 1024, with `--art` for the tie-break.

The **exact cells of the configured phase are tabulated in `README.md`** — four runs of eight.
`tools/ringphase.py --phase 344 --art` prints that table in the shape the README carries it, so regenerate rather than
hand-edit it. Checked on the hardware for 344: with a two-colour interior tile, the cells that come up wrong in a parked
screenshot are exactly the predicted runs on map rows 15 and 16, plus sprites.

**Rotating the phase means moving the write cursors and the AGSP origin together.** `RING_INIT`, `PIXEL_INIT`,
`HARD_X_INIT` and `HARD_Y_INIT` all derive from `RING_PHASE` in `config.acme`, because the display starts at ring offset
`SCREEN_COLS*HARD_Y - HARD_X` while the cursors decide where the tiles are written: change one without the other and the
picture comes up shifted by whole cells, permanently, since both then step in lockstep. The derivation is asserted to
stay in `HARD_X` 0-39 and `HARD_Y` 0-25.

To check a change here, **compare a screenshot against a render of the area** — a spoiled cell mismatches the render,
so the spoiled set can be read off directly; see _Measuring the visible window_. Diffing two frames also finds them, but
only the ones whose pointer byte happened to change between the two.

### Cartridge boot — `easyflash.acme` + `tools/mkcart.py`

EasyFlash powers up in Ultimax with bank 0 selected, so the reset vector and start-up code live at the end of bank 0's
ROMH chip, where Ultimax maps them to `$fc00-$ffff`.
Three constraints shape the rest, and each one cost a debugging round:

- **The code must move to RAM before anything touches `$de02`.**
  Ultimax can't write RAM above `$0fff`, and switching to
  16K mode moves ROMH from `$e000` to `$a000` — pulling the executing code out from under the CPU.
  So the stub relocates the copier to `EF_COPIER` and jumps there;
  both exits (boot and the `RUN/STOP` escape) then run from RAM.
- **The chunk table has to be lifted into RAM first.**
  It exists only in bank 1, and the copier switches banks as it
  walks the payload, so reading the table after the first bank wrap returns payload bytes instead of the terminator — an
  infinite loop.
- **Writes into `$8000-$bfff` go through the flash chip's command interface.**
  They reach RAM either way, but the
  Am29F040 decodes certain address/data sequences as unlock-and-program, and tens of kilobytes of map data is a
  plausible way to trip one on real hardware.
  So each page is staged via `EF_BUFFER` and stored with the cartridge switched off (`EF_RAM_LED`, which keeps the LED
  on).
  Verified: booting under VICE with write-back on and the optimizer off leaves all 128 chip images byte-identical.

The boot stub also has to do the I/O init the KERNAL would normally have done, and this is where the subtle bugs live.
Two that already bit:

- **CIA2 `DDRA` must be `$3f`.**
  Otherwise the engine's `sta CIA2_DATA_PORT_A` hits an all-inputs port, the VIC keeps
  reading bank 0, and you get a screen of structured garbage that looks like a corrupt copy but isn't.
- **`VIC_CTRL_Y` must be left with RSEL set**, the way the KERNAL leaves `$1b`.
  The engine rewrites `$d011` several times per frame and always with RSEL clear, so this looks like it cannot
  matter — and under `x64sc` it does not. Under `x64` booting with RSEL clear produces a **25-row display window**:
  four extra raster lines top and bottom, showing the FLD band above and one row too much map below, which reads as
  the bottom border wobbling as the AGSP shifts. Booting from disk this never showed, because the KERNAL had already
  put `$1b` here.
  DEN stays clear, and `victiming.pdf` says why that reliably hides the copy rather than merely happening to:
  DEN is sampled **only in cycle 1 of raster line `$30`**, and what it sets there — the D-flag — is the condition on
  clearing the vertical border flag at the top of the window.
  Boot with DEN clear and the border never opens for that whole frame, whatever else touches `$d011` later.
- **The whole VIC register file must be initialised, `VIC_CTRL_X` above all.**
  The engine writes `$d016` exactly once
  per frame from the raster IRQ (the `sta VIC_CTRL_X` in `raster.acme` is the only write in the engine) and never touches the registers it does
  not use.
  Leave `$d016` at its power-up value and the right-hand border stops closing from the VSP down — the display runs to
  the 40-column edge while the left side stays at 38.
  Booting from disk this never showed, because the KERNAL had already written `$c8`.

The general rule: anything the engine does not write every frame, the stub must put in a known state, because power-up
VIC contents are undefined on real hardware.
Note `x64` and `x64sc` disagree here — `x64sc` rendered the broken `$d016` case correctly, so **verify cartridge changes
under `x64` too**, it is the more revealing of the two for this engine.

`mkcart.py` mirrors the same layout from the other side and pads unused flash with `$ff`.
Its `petscii()` reproduces the `EF-Name:` magic from section 6 as a plain case swap rather than a hardcoded byte blob.

### Tunables — `config.acme`

`SCROLL_SPEED` is **not** a tunable any more: it is fixed at 2, four soft scroll steps per char, and the copy
scheduling and the 2 pixel units of the camera and the actors all assume it.

`SPRITES`, `PANEL_SPRITES`, `SPRITE_SLOTS`, `TILE_COLS`/`TILE_ROWS`, `SPRITES_MAX_Y`, `TILES`,
`COPY_*_FRAMES`. These feed `!if`/`!for` conditionals throughout `raster.acme` and `tiles.acme` that generate
structurally different code — e.g. `SPRITES = 0` inlines `increment_vic_ctrl_y` as a macro, otherwise it becomes a
`jsr`-able routine with different cycle budgets.

`SPRITES_TOP_Y` is **not** in that list any more: it is `AGSP_END - SPRITE_HEIGHT`, the only value that fills the band's
visible part, and `PANEL_Y` is an alias for it — see _Sprites_.

`RING_PHASE` looks like a free constant and is one, but it is not independent: `RING_INIT`, `PIXEL_INIT` and the
`HARD_X`/`HARD_Y` start values all derive from it and have to stay derived — see _The sprite pointers sit in the screen
ring_.

`TILES` is the least free of the lot despite looking like a pure size:
it is the plane stride of the tile bins, so changing it means re-striding all three of them by hand — the sizes are asserted, so the build stops you rather than the screen.
It also wants to stay a power of two with `TILE_COLOR`/`TILE_SCREEN`/`TILE_PIXELS` aligned to it; see _Tile copying_ for the two raster lines that hangs on.

`SPRITES` is only how many entries a display list has: 0, or up to 25, because two lists share a page.
`PANEL_SPRITES` must be exactly `2 * SPRITE_SLOTS`, i.e. cover all eight hardware sprites.
How many actors an area can have is `ACTORS` in `lib/mem.acme`, the hero included, at most 24.

## Conventions

- `lib/std.acme` provides the vocabulary: long branches (`+jeq`, `+jcc`, …), unsigned/signed comparison branches
  (`+bugt`, `+bsle`, …), `+set`/`+set16`/`+copy`, `+wait*`, `+create_basic_starter`, and page-boundary-checking
  skip-branches (`+bcc`, `+bne`, … with no argument) that `!warn` when a branch crosses a page.
- `!cpu 6510` — illegal opcodes are fair game.
- Every routine is wrapped in `!zone { }` so `.local` labels can repeat; `+`/`-` are ACME's anonymous forward/backward
  labels.
- `lib/vic.acme` and `lib/cia.acme` are register/constant definitions with the relevant bit-field documentation in
  comments — prefer the named constants over raw `$d0xx`.

## Testing

```bash
make test                                 # check-assets + cartboot + regress, ~10 s; what CI runs
make regress                              # -> build/regress/, fails on any jam
cp -r build/regress regress-before        # capture a baseline before a refactor
make regress REGRESS_REF=regress-before   # ... and diff rendering against it
make budget                               # worst frame's raster line, all four diagonals; fails past 44
make difftest DIFF_REF=HEAD               # rendering after long diagonal runs, against a revision or a tree
```

- **`check-assets`**: `tools/c64area.py check`, and the checked-in `map.bin`/`colors.bin`/`screen.bin`/`pixels.bin`/`ground.bin`/`area.acme`/
  `placed.acme` are byte for byte what exporting the `demo` area gives; `tools/c64sprite.py check` does the same for
  `spr/` and `tools/c64actor.py check` for `types.acme` — so an edit to one side that never reached the other fails.
- **`cartboot`**: `tools/cartboot.py` boots `engine.crt` under `x64` and checks the exit screenshot for the engine's
  black border and a picture in the middle. `x64`, because it is the emulator that shows boot-state bugs (see
  _Cartridge boot_).
- **`budget`** and **`difftest`** are below, under _Measuring the off-screen budget_.

**The VSP bug** corrupts RAM on a minority of real C64s when the engine scrolls sideways: bytes whose address ends in 7 or f.
Nothing here protects the engine against it. `make vsptest` builds `vsptest.prg`, a program of its own that tells whether a
C64 is affected, meant to become a start-up test one day; its own code has to stay clear of those addresses, see
`src/test/vsptest.acme`. `make check-vsptest` runs it under VICE with and without `-VICIIvspbug`, which emulates the bug.
VICE draws one of several power-on states with it, `-seed` picks it: of the seeds 1-24, 13 crash or garble the engine within
333 frames, and all of those are among the 20 where the test reports the bug.

**CI** (`.github/workflows/ci.yml`) runs `make` and `make test` on every push and PR, and `make budget` in a second job.
On a PR it also compares `make regress` against the base branch, as a warning rather than a failure since a rendering
change can be the point, and runs `make difftest` against it.
Its tools are built from source by `tools/ci-deps.sh` and cached on that script's hash: ACME at SVN r446, which is
the 0.97 "Zem" release this tree is written against (Ubuntu's is a 2021 snapshot), and VICE 3.10 with the headless UI
(Ubuntu's 3.7.1 comes without ROMs). Two things about that build are verified, not assumed: r446 assembles
`engine.obj` and `efboot.bin` byte-identical to the desktop `acme`, and **headless VICE writes byte-identical
screenshots to the GTK one**, so reference images move freely between a desktop and CI.
**VICE 3.10 segfaults on start-up when `~/.local/state/vice` does not exist** — it cannot open its default log file,
falls back to stdout, and dereferences a colour-stripped copy of the banner that was never computed (`log.c`,
`log_helper`). A desktop has the directory from earlier runs and a fresh CI runner does not, and it happens before any
command-line switch is parsed, so every script that starts VICE creates it first. **VICE's exit code is no evidence
either way** — a run to `-limitcycles` exits 1 just like a crash — so the scripts treat the exit screenshot as the
proof that a run happened: a jam check alone passes every threshold of `make budget` when VICE never starts, which is
how CI first reported 24 lines of headroom.
**VICE builds with `-march=native` unless configured `--disable-arch`**, and the cached build is restored onto
whichever CPU the next runner has: one built on a newer CPU dies with `Illegal instruction` before writing a single log
line, so every threshold of `make budget` reads "error". `ci-deps.sh` passes `--disable-arch` for that reason.

**A CI-only jam may be VICE's random seed, not the runner.** Each run logs `Main: random seed was: 0x…`, and
`-seed <value>` replays it exactly, so take the seed from the failing log before believing a jam can't be reproduced.
That is how a start-up race in arming the first raster IRQ was found: about one boot in a hundred jammed at the
`LINE_0` check, at every autopilot stop alike. The seed does not always reproduce one, though. A second start-up race,
the KERNAL's CIA1 timer firing between `sei` and masking it, was seen three times in some thousands of boots, never with
the seed. Forcing it with a delay in that gap proved it; `+disable_timer_interrupts` now reads the register, which is what
takes the request back. When grepping those logs by hand, grep `Main CPU: JAM`: a bare `JAM`
also matches the `JAMAction=5` line of the resource dump.

`https://github.com/martinpiper/ACME` looks like a git mirror and is not one: it is a diverged fork with Python
scripting.

`tools/regress.sh` builds `engine.acme` with `-DAUTOPILOT=1 -DAUTOPILOT_FRAMES=n` at eight stop frames, runs each
headless with `-jamaction 5` so a `jam` quits the emulator, and reports failures. `AUTOPILOT_TBL` (written by `+autopilot_table` in `test/autopilot.acme`,
placed at a fixed page outside the code segment by `lib/mem.acme`, because 256 bytes of test data in the code segment
push a `-DAUTOPILOT` build past `SONG_DATA`) is the scripted stick: each direction alone, both diagonals, and three direction-reversal patterns — reversals matter
because they re-seed the copy counter and jump the cursor to the opposite edge while a copy is still in flight.

**The autopilot freezes the main loop once it has replayed `AUTOPILOT_FRAMES` frames** — no actor and no scroll moves. That is not cosmetic: with the engine still animating, the exit screenshot depends on which cycle the emulator
happens to be stopped on and the same binary produces different images run to run. Don't remove the freeze.

Two things this has already established, so don't re-derive them: rapid direction reversal and diagonal scrolling are
clean at both `SCROLL_SPEED` values (when there still were two), and the copies overrunning their nominal frame budget on a diagonal (they
serialise — `COPY_TILES` finishes `COL_COPY` before touching `ROW_COPY`) is absorbed by the spare rows/columns
`SCROLL_ROWS = SCREEN_ROWS-2` leaves.

### Measuring the off-screen budget

`make regress` only tells you whether the budget was blown. **`make budget`** (`tools/budget.sh`) measures how much is
left: it builds with `-DOVERRUN_LIMIT=t`, which moves the `-DDEVELOP` overrun check's threshold off `LINE_0-1`, and
`-DSTICK_DIAGONALS`, which replaces the stick with the workload described below, for every `t` from 20 to 52, runs
them all in parallel for 200M cycles each, and reports the lowest value that does _not_ jam: the raster line
`last_irq` finishes on. About 40 seconds on 24 cores, a few minutes on CI's four. It also warns on a non-monotonic
sweep (see _spurious jam_ below) and when the lowest threshold passes, because the answer may then be lower still.
The limit is the check's own threshold, `LINE_0-1` = 44 (`LINE_0` = `FIRST_BADLINE-3` = 45): a reading of 44 just passes, 45
and up jams the shipped `-DDEVELOP` build.

Do this over **thousands** of frames, not over the autopilot — the worst case is rare. Measuring the diagonal phase of
one `AUTOPILOT_TBL` pass reported line 18 for a build whose true worst case was 36.

Two ways to get a confidently wrong answer here, both learned the hard way:

- **A constant direction no longer works — the camera clamp stops it.**
  `lda #$f5` (down+right) runs into the bound after ~19 tiles and then scrolls nothing at all, so the rest of the run measures a static screen:
  a build whose real answer is 46 read as "finishes before line 5".
  Alternate instead: that is what `-DSTICK_DIAGONALS` does, and why its diagonals take turns.
- **A jam does not suppress the exit screenshot**, so presence of the `.png` is not a pass.
  `tools/regress.sh` greps the run log for `Main CPU: JAM`, and anything bisecting the budget has to do the same.
  Detecting by screenshot makes every threshold "pass", so the bisect bottoms out at whatever floor it was given — which looks exactly like a build with enormous headroom.

**The reading depended on `SCROLL_SPEED`**, and heavily: doubling it halves `COPY_*_FRAMES`, so every copy does twice the
chars per frame.
Speed 1 is gone now, so only the speed-2 rows still describe the engine. Reference points, all diagonal:

| build                                      | `SCROLL_SPEED` | frame ends on |
| ------------------------------------------ | -------------- | ------------- |
| before world-fixed sprites                 | 1              | < line 6      |
| sprites, wrap left to the sort             | 1              | line 36       |
| sprites, wrap fixing `SPRITE_ORDER` itself | 1              | line 20       |
| 16 world + 8 panel, scheduled              | 1              | line 12       |
| the same build                             | 2              | ~line 40      |
| the map as one flat 32×32 area             | 2              | ~line 43      |
| ... re-measured with the alternating stick  | 2              | line 46       |
| `TILES` 185 → 128, planes page-aligned     | 2              | line 44       |
| same build, **all four diagonals**         | 2              | line 46       |
| char copy inlined, no per-char `clc`       | 2              | line 42       |
| `.up`/`.down` slots, one `$01` switch/char | 2              | line 40       |
| column copy: patched `sta abs,y` pixels    | 2              | line 35       |
| copy works on the per-axis cursors in place | 2             | line 33       |
| + scheduling, panel immediates, tail calls  | 2             | line 29       |
| sort fills `SPRITE_Y_SORTED`, checks unrolled | 2           | line 24       |
| actors: sort and scheduling in the main loop  | 2           | line 6        |

The `TILES` 128 row and the one above it are one build apart and were each confirmed by a repeat pass, so they also calibrate the two workloads against each other:
the alternating stick is the harsher of the two, and the old ~43 reading was optimistic.

So on that workload that build had **no** headroom — line 44 is exactly the limit, and the line 46 build
before it was two lines over — and the flat-map cursor arithmetic
(`+step_map_ptr`, a 16-bit `+AREA_COLS` per tile instead of an `inc` of a row byte) accounts for roughly three of the
lines that went. Anything else added to `last_irq` at this speed needs measuring, not guessing.

**But the other two diagonals blow the budget, and did before the camera change too.** The alternating stick only ever
drives down+right and up+left. Driving up+right and down+left instead (`$f6`/`$f9`, 256 frames each so the camera
reaches the clamps) jams the `-DDEVELOP` overrun check on the committed engine of 2026-12-22, before any of the camera
work; so do two of three orderings of all four diagonals. The camera reaching the edges only changed which frames get
hit: on one ordering the old build's worst frame ended one line inside the limit and the new one's one line past it.
Measure with all four diagonals from now on — the two-diagonal readings in the table above are optimistic.

The rows from **all four diagonals** on are that workload: the stick cycles down+right, up+left, up+right, down+left, 128
frames each (`$f5`, `$fa`, `$f6`, `$f9`, picked by bits 7-8 of a 16-bit frame counter) — `-DSTICK_DIAGONALS` now,
then a patch to the stick read — and each threshold runs for 200M cycles, about 10,000 frames. 100M cycles read 45 for the build that 200M read 46 for, so the worst frame
is rare enough that the run length matters. All thresholds run in parallel in about 30 seconds, so there is no reason
to bisect sequentially. The copy-loop optimisations brought the worst frame from 46 to **35** (confirmed at 400M cycles), and two sweeps after
them to **24**, twenty lines of headroom against the limit of 44 on every diagonal.

`make regress` does not reach the copy's rare paths, so rendering is also checked differentially: **`make difftest`**
(`tools/difftest.sh`) drives this tree and a reference — a directory or a git revision — with that same four-diagonal
stick for N frames, freezes both there with `-DAUTOPILOT` (which takes a 16-bit `AUTOPILOT_FRAMES` under
`-DSTICK_DIAGONALS`), and compares the screenshots for twenty values of N up to 5000. Neither side is built with
`-DDEVELOP`, or an old tree's overruns jam it, and a revision has to be one that already has `-DSTICK_DIAGONALS`.
Twenty stops are a sample: a single changed map byte that is on screen at none of them passes, while any change to
the copy logic shows. A `jam` planted in
`.ring_wrap` confirmed the bitmap ring wrap is taken within the first ~1100 frames.

Beware a **spurious jam**: one sweep of this reported line 40 for a build whose real worst case is 12, and a rerun of
the identical tree gave 10. Confirm any surprising reading with a repeat before acting on it — and note the readings can
be *non-monotonic*, which is the giveaway: a sweep that passes at threshold 16 and jams at 20 cannot both be true, since
a higher threshold is strictly more permissive. That happened while measuring the row above; the repeat jammed at 16
too.

The same technique works for any other invariant that should hold every frame — stash the value in a spare zero-page
byte inside the cycle-exact code (there is documented slack before the soft-scroll wait), then compare and `jam` in
`last_irq` where timing is free. That is how the AGSP end line, the soft-scroll wait target, RSEL and `SPRITE_ORDER`'s
permutation invariant were all checked.

### Measuring the AGSP band

`AGSP_MARK` (`lib/mem.acme`) plus `-DAGSP_LIMIT=n` bisects the raster line the AGSP region ends on. The stash sits in
the slack between the VSP and the soft-scroll release, whose wait is 7 cycles shorter for it, and `last_irq`
jams once the stashed line reaches the limit.

```bash
acme -DSYSTEM=64 -DDEVELOP=1 -DAGSP_LIMIT=76 -f cbm -o build/ap.prg src/engine.acme
```

The lowest limit that passes is **75**, constant over a long vertical-scrolling run, as "always 25 raster lines" requires. It is now a
literal dependency rather than a documented one — `SPRITES_TOP_Y` is `AGSP_END - SPRITE_HEIGHT`, so the panel row, and
with it `PANEL_Y` and `SPRITE_FLOOR`, moves if this number does. Re-measure with the recipe above if the band's line
count ever changes.

### Measuring sprite placement

`SPRITE_DROPPED` (`lib/mem.acme`) plus `-DSPRITE_DROP_LIMIT=n` is the same bisect applied to the multiplexer's
`.display_sprite` "too late" exit, which skips one sprite and continues.
The skip path keeps the largest Y it ever skipped;
`last_irq` jams once that reaches `SPRITE_DROP_LIMIT`, so the lowest limit that does _not_ jam is the largest Y ever
skipped, plus one.

```bash
acme -DSYSTEM=64 -DDEVELOP=1 -DAUTOPILOT=1 -DAUTOPILOT_FRAMES=240 -DSPRITE_DROP_LIMIT=43 -f cbm -o build/ap.prg src/engine.acme
```

With `-DSTICK_DIAGONALS` over 200M cycles the answer is that **no sprite is ever skipped**: a limit of 1 passes.
`SPRITE_DROPPED` has to start at 0, which `+init_actors` does; it used to be whatever BASIC had left there.
Skipping is not the only way to be late. A sprite set up a line or two too late shows its first lines at its slot's old
x, which only a picture gives away: compare exit screenshots with a render of the area and the predicted sprites, with
rows of four sprites as close as the scheduler lets them. That is how `SPRITE_SETUP_LINES` = 2 was checked.
`SPRITE_ENTRY_LINES` = 1 came from one frame in a few thousand, a sprite one line late, that no drop limit reports.

### Measuring the release

The `$d011` write that makes the picture appear has to come after line 81 has reached the right border and before line 82
leaves the left one, and the DMA of sprites at `SPRITE_FIRST_Y` lies in between. It is not polled for but counted:
`RELEASE_WAIT` cycles after `+first_sprites`, and `RELEASE_WAIT_3` more with a YSCROLL of 3, whose bad line is on line 75
and so not among the lines counted. `SOFT_Y` only takes even values, so YSCROLL is 1, 7, 5 or 3.

`-DRELEASE_SHIFT=n` moves the write by n cycles. A pixel of map on line 81 of an exit screenshot is too early, black at the
left of line 82 too late, 8 pixels a cycle. With 0 to 4 sprites forced to y 81, at four consecutive frames of a vertical
scroll, everything from -4 to +3 is clean, under `x64sc` and `x64` alike. After a change to anything from the VSP on, check
that 0 is still in the middle. The extremes are 4 sprites, for too late, and none.

### Measuring the main loop

`-DLOGIC_WASTE=n` burns n times about 65 cycles in every pass of the main loop and makes `last_irq` jam when a frame is
not ready in time, so the highest n that does not jam is the time left in the worst frame:

```bash
acme -DSYSTEM=64 -DSTICK_DIAGONALS=1 -DLOGIC_WASTE=10 -f cbm -o build/ap.prg src/engine.acme
```

**Run it for 800M cycles**, about 40,000 frames: the worst frames are rare. With 18 slots 200M cycles read 11 and 400M read 1.
With the `demo` area's 15 actors, a `CLIP_BUDGET` of 24 and 800M cycles it is between 60 and 64, about 3900 cycles;
with the hero attacking all the time and killing nobody between 44 and 48 for the sword, 40 and 44 for the missile,
and between 24 and 28 since hits are counted and touches looked for.
What decides it is how many actors are in the picture, so it depends on the area: with 16
actors always near the camera it was 12, about 780 cycles.
Nothing has to fit the rare worst frame: a late one only skips a game step. It matters when frames are late regularly.
Before any of it the worst frame left the main loop about 6000 cycles, with the sort and the scheduling still in
`last_irq`.

### Measuring the visible window

The camera clamp is exact because the visible picture's size and position are measured: `VISIBLE_W` = 304 and
`VISIBLE_H` = 165 pixels, with `CAMERA_*_INIT_PX` placing it — see _The camera_. `tools/camcheck.py` is the measurement
and says how to read it.

For any other question of the form "what is actually on screen", where the art matters, the older recipe still works:

1. Force a stick direction (`sed` the `lda CIA1_DATA_PORT_A` in `actors.acme`) and run until the camera **parks at a
   clamp**. The position is then exact and frame timing stops mattering, which is what makes this reproducible where
   `-exitscreenshot` normally is not.
2. Render the whole area from `map.bin` plus the tileset, quantise both images to palette indices, and slide the render
   over the screenshot. The correct alignment scores **1.0** — anything less means the model of the data is wrong, not
   that the alignment is approximate.
3. Read what you need off the per-row and per-column agreement profile.

Two traps, each of which produced a wrong answer first:

- **The black band matches any dark part of the render.** A row inside the band scores high wherever the map happens to
  be mostly `%00`, which reported the visible area as starting five rows above the camera. Require the render row to be
  less than ~60% black before believing a match.
- **The art repeats, so a small patch matches in several places.** A 100x18 patch had five perfect matches, one of them
  nonsense that looked plausible. Use a patch of 50+ rows and check whether the best score is a tie.

A purpose-built test area beats both: a solid colour per region makes the answer readable straight off the pixel runs,
which is all `camcheck` does.

### What headless screenshots cannot tell you

**A whole-image mismatch usually means VICE had not finished autostarting.** `make regress` gives the `.prg` a fixed
`-limitcycles` to load and run under true drive emulation, and that occasionally is not enough: the capture then shows
the light blue BASIC border instead of the engine's black one, every row differs, and it reads like a total rendering
change. Seen three stops out of eight fail this way on a tree whose next two runs were both 8/8. Check a failing
capture's border colour before believing it — `7385ff` in the border means the engine never started. Re-run first; only
a *stable* mismatch across runs is a real one.

`-exitscreenshot` stops the emulator at a cycle count, not at a frame boundary, and the capture is **not reproducible
at frame granularity** — the same binary at the same `-limitcycles` has been observed to produce a 24-row and a 25-row
window on different runs. Roughly one capture in 30 shows a display area 4 lines taller at each end. This happens on
old commits too, at the same rate. It is a capture artifact; do not go hunting for it in the engine.

That is why the autopilot freezes the screen before the screenshot is taken, and why anything frame-by-frame has to be
measured from inside the program with a `jam`, not from images.

**Test the cartridge under `x64`, not just the `.prg` under `x64sc`.** The cartridge payload is byte-identical to the
`.prg`, so anything that reproduces on one and not the other is boot state, not engine code — that is exactly how the
`VIC_CTRL_Y` RSEL bug above was found, after a long detour chasing it in the scroll code. The four combinations
are cheap to run and disagreeing pairs localise the fault immediately:

```bash
acme -DSYSTEM=64 -DAUTOPILOT=1 -DAUTOPILOT_FRAMES=n -f cbm -o build/ap.prg src/engine.acme  # the object is the .prg
tools/mkcart.py --engine build/ap.prg --boot build/efboot.bin --eapi build/eapi/eapi-am29f040-14 \
                --name Rasterfahndung --skip 0xc000:0xe400 -o build/ap.crt              # same payload, boxed
x64   -warp -sounddev dummy +easyflashcrtwrite -limitcycles 22000000 -exitscreenshot a.png -cartcrt build/ap.crt
x64sc -warp -sounddev dummy -autostartprgmode 1 -limitcycles 22000000 -exitscreenshot b.png -autostart build/ap.prg
```

## Debugging

`-DDEBUG=1` (part of `make dev`'s default `DEV_FLAGS`) turns on:

- `VIC_BORDER` colour bands marking where `+take_frame`, `COPY_TILES` and multiplexing run — this is how
  you see the raster budget.
- Text/40-col-ish VIC control values instead of multicolor bitmap mode.
- `!warn` output for the code/frame end addresses and wasted bytes before `IRQ`.

`-DDEVELOP=1` alone adds a raster-overrun check at the end of `last_irq` that executes `jam` if the frame's work spilled
past `LINE_0-1`.
A freeze in VICE's monitor at a `jam` means you blew the cycle budget.

`-DEFDEBUG=1` on `easyflash.acme` paints the border at each boot milestone via `+ef_mark` (white → red → cyan → purple →
green → yellow).
If the engine starts it repaints the border itself, so any leftover marker colour tells you where the boot stalled.
This is the fastest way to bisect a cartridge that won't come up — VICE's `-moncommands` breakpoints proved unreliable
here.

Useful non-interactive runs (VICE writes a screenshot and exits on its own):

```bash
x64sc -warp -sounddev dummy +easyflashcrtwrite -limitcycles 12000000 \
      -exitscreenshot /tmp/out.png -cartcrt build/engine.crt
```

Comparing that against the same run on the bare payload (`cp build/engine.obj build/x.prg`, then `-autostartprgmode 1
+drive8truedrive -autostart build/x.prg`) isolates cartridge-boot bugs from engine bugs: the two should render the same frame
apart from sprite animation phase.

## The assembler's own manual — `/usr/share/doc/acme/`

Plain text, installed with the `acme` package, and release 0.97 ("Zem", 11 Jul 2025) — the same release as the
installed binary, so it describes the assembler that actually builds this tree.
`QuickRef.txt` is the entry point and `Help.txt` indexes the rest;
`Help.txt` also advertises a `cputypes/` directory, which this package does not ship.

| file                                                | content                                                                                                     |
| --------------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `QuickRef.txt`                                      | syntax, the four kinds of symbol, the complete CLI switch list, and the operator/precedence table           |
| `AllPOs.txt`                                        | every pseudo opcode with call syntax, aliases and examples — grep this before writing any new `!` directive |
| `AddrModes.txt`                                     | how ACME picks zp vs absolute, and the two ways to override it                                              |
| `Illegals.txt`                                      | the illegal opcodes `!cpu 6510` unlocks, with opcode bytes, semantics and which ones are unstable           |
| `Errors.txt`                                        | every warning and error message spelled out — look the message up here instead of guessing                  |
| `Floats.txt`                                        | when arithmetic goes floating point and when it stays integer                                               |
| `Upgrade.txt`, `Changes.txt`                        | behaviour changes between releases and which `--dialect` restores the old one                               |
| `Lib.txt`                                           | the `<...>` include library and how its path is resolved                                                    |
| `65816.txt`, `Example.txt`, `Source.txt`, `joe.txt` | irrelevant here: other CPU, shipped samples, building ACME, JOE syntax file                                 |

What in there actually bears on this engine:

- **An oversized addressing mode is a stolen cycle.**
  If ACME cannot resolve a symbol in the first pass it assumes 16-bit addressing;
  when a later pass finds the value fits in a byte it only _warns_ ("Using oversized addressing mode").
  In `raster.acme` that silently turns a 3-cycle `lda zp` into a 4-cycle `lda abs` and invalidates the `; N` comments
  around it, so never dismiss that warning.
  It is avoided by defining zero-page symbols before use, which is what `!source "lib/mem.acme"` first in
  `engine.acme` achieves.
  To force the mode, postfix the mnemonic — `lda+1` is 8-bit, `lda+2` 16-bit;
  leading zeros in a symbol's value (`$00fa`) do the same, and `<`/`>` force their result to 8 bits.
  Forcing the _larger_ mode on purpose is legitimate here: it buys a cycle without spending a byte on a `nop`.
- **Segment overlap is only a warning** — `Errors.txt`, "Segment reached another one, overwriting it" and "Segment
  starts inside another one, overwriting it".
  That is exactly the silent failure the code-segment-vs-`SONG_DATA` `!error` in `engine.acme` was written to catch.
  `--strict-segments` promotes both to errors globally;
  `engine.acme` and `easyflash.acme` both assemble cleanly with it today, so it is available if that hand-written
  check ever needs replacing.
- **`!align 255, 0` pads with `$ea`**, not with zero — the default fill is the NOP opcode (verified).
  That is what the padding before `IRQ` in `raster.acme` is made of, and what
  `-DDEBUG` counts as wasted bytes.
- **`/` truncates because it is integer division**, unless one operand is a float (`Floats.txt`: `1/2*2` is 0,
  `1.0/2*2` is 1; `DIV` is always integer).
  That is the truncation the `!error` assertions at the top of `scroll.acme` guard against.
- **`&` un-does `!pseudopc`.**
  Inside the `!pseudopc EF_COPIER { }` block in `easyflash.acme` a label evaluates to its _run_ address in RAM;
  `&label` gives the address it is actually stored at in the cartridge, which is how you'd compute the copier's
  source range from labels rather than by hand.
- **Macro scoping is why `+scroll_axis` can be instantiated four times**:
  each macro _call_ gets its own scope for `.local` symbols, and anonymous `+`/`-` labels work inside macros too.
  Macros may also be overloaded on parameter count, and `~param` passes by reference.
- **Two label files, and only one of them is for VICE.**
  The `--symbollist` switch (what `!sl` does from inside a source) writes `build/labels.l` as ACME source (`SYMBOL = $xxxx`), which is loadable back into another
  assembly with `!source` but means nothing to the emulator.
  VICE's monitor `ll` wants `al C:xxxx .name`, which only the `--vicelabels FILE` CLI switch emits;
  the `Makefile` passes both as `$(LABEL_FLAGS)` for `engine.obj` and `make dev`, so `ll "build/labels.vice"` in the monitor
  gets you symbols.
- **`acme -v2` prints every segment's start, end and size**, and `-r FILE` writes a listing with the address and the
  emitted bytes next to each source line.
  Both are cheaper than the `-DDEBUG` `!warn`s when the question is just how much room is left in a segment.
- `<...>` includes need the library path, which acme reads from the **`ACME` environment variable** (or `--libpath`).
  Nothing here uses them, but the name is a trap:
  `make regress` has to hand the assembler's path to `tools/regress.sh`, and calling that variable `ACME` would
  export it straight into acme's own environment as a library path pointing at the executable.
  It is called `ACME_BIN` for that reason — the `ACME` in `config.default` is a make variable and is never exported.

## External references — `submodules/`

Three references, checked out as submodules:
the two _All About Your …_ HTML sets and `c64docs`.
They are hardware/ROM documentation, not build inputs — nothing in the `Makefile` reads them.

The _All About Your …_ sets and `c64docs/cbm64mem.html` are HTML with no plain-text copy, so read them with the tags
stripped and search them with `grep`:

```bash
cd submodules/aay64
sed -e 's/<[^>]*>//g' VIC17.HTM      # one page, readable
grep -ril badline *.HTM              # find the page first
```

`INDEX.HTM` / `INDEXLST.HTM` are the hand-written entry points, but the filenames are systematic enough to jump
straight in.

### `submodules/c64docs` — VIC-II internals, a cycle chart, and a one-page memory map

`vic-ii.txt` is Christian Bauer's _The MOS 6567/6569 video controller (VIC-II) and its application in the Commodore 64_
(1996).
This is the reference `raster.acme` was missing:
section 3.14 describes every technique the engine is built on, by name and in terms of the VIC's internal counters.

It is UTF-8 with Unix line endings, so it reads and greps directly.
(It was converted from the shipped Latin-1/CRLF original, which `grep` classified as binary and returned no hits for.)

| section              | content                                                                                                                                                                          |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3.5                  | the Bad Line Condition, stated literally — the rule every stage of the IRQ chain plays against                                                                                   |
| 3.6.3                | cycle-by-cycle timing of a raster line: `BA`/`AEC`, VIC vs 6510 access per clock phase, X coordinate per cycle. The 6569 diagrams are the sprite-less ones; sprites are in 3.8.1 |
| 3.7.2                | `VC`/`RC` — the counters that make linecrunch and DMA delay shift the display at all                                                                                             |
| 3.8.1                | sprite DMA: p-/s-accesses in statically assigned cycles, `BA` low three cycles ahead, the Y-expansion flip flop. The cycle numbers here _are_ 6569                               |
| 3.9                  | the border unit's comparators, i.e. how the borders are opened                                                                                                                   |
| 3.14.2/3.14.4/3.14.6 | FLD, Linecrunch, and DMA delay — the last is what this repo calls VSP                                                                                                            |
| 3.14.1/3/5/7         | Hyperscreen, FLI, doubled text lines, sprite stretching — the neighbouring tricks                                                                                                |

3.14.6 closes by naming the combination the engine _is_:
DMA delay plus FLD plus Linecrunch scrolls a whole graphics screen in all directions without moving bytes — AGSP.
It also explains a symptom worth recognising when the VSP misfires:
the first three c-accesses after the late bad line read `$ff` as character pointers and the low nibble of the opcode
following the `$d011` write as colour, because `AEC` trails `BA` by three cycles.

`victiming.pdf` is Linus Åkesson's _VIC 6569/8565 Timing Chart_, one landscape A4 page
(<http://www.linusakesson.net/programming/vic-timing/>).
Where `vic-ii.txt` explains the chip in prose, this is the same state machine as a lookup table:
rows are the 63 cycles of a raster line, columns are the conditions — border wide/narrow, graphics idle vs display vs
display+badline with `RC = 7` or `RC < 7`, per-sprite DMA and Y-expansion — and each cell is what the VIC does then.
Two smaller tables at the bottom give the per-raster-line border-flag actions and the sprite crunch function.

It reads well as text; render it only if you want the actual grid:

```bash
pdftotext -layout victiming.pdf -                       # keeps the columns aligned
pdftoppm -r 130 -png -singlefile victiming.pdf /tmp/vt  # the chart as an image
```

What it answers at a glance, and the prose does not:

- **Which cycle each badline consequence lands in** — `VCBASE -> VC` in 11-13, clear `RC` in 14, the c-access in
  15-16, `VC -> VCBASE` plus "go idle or increment `RC`" in 58.
  That is the timeline `raster.acme` is steering every time it moves a badline.
- **The sprite cycle steal, per sprite** — sprite 0 fetches in cycle 58, 1 in 60-61, 2 in 62-63, and 3-7 in cycles
  1-10, so sprites 0-2 are paid for out of the _previous_ line;
  the footnote adds that the CPU stalls three cycles before each fetch.
  This is the accounting behind the crunch band's `63-19 = 44` cycle path.
- **The border flip-flops**, which is the reference for anything touching the bottom border:
  the vertical flag is cleared on line `$33` and set on `$fb` when RSEL is set, `$37`/`$f7` when it is clear, and the
  main border switches in cycles 17/57 (CSEL set) or 18/56 (clear).
  The same table shows `DEN` being sampled in cycle 1 of line `$30` only — the D-flag that gates every later badline.
- **The sprite crunch function `Cr(MCBASE)`** — the from/to/deviation table for what `MCBASE` becomes when `$d017`
  is written in cycle 15. Nothing here does that yet.

`cbm64mem.html` is a single-page `$0000-$ffff` map — zero-page/KERNAL variables, then every VIC, SID and CIA register
with its bit fields and power-up default.
Faster to grep than aay64's one-page-per-register when you just want a bit meaning.
Its defaults `$d011 = $1b` and `$d016 = $c8` are the KERNAL's `$9b`/`$08` from _Cartridge boot_ above, minus the
read-only raster MSB and plus `$d016`'s unused high bits, which always read as set.

### `submodules/aay64` — the C64

| files                                       | content                                                                                                                                                                                |
| ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `VICnn.HTM`                                 | one page per VIC register, `nn` = **decimal** index — `VIC17.HTM` is `$d011`. Bit fields, power-up default, and the KERNAL addresses that read/write it                                |
| `ROMECB9.HTM`                               | the KERNAL's _Video Chip Setup Table_: the defaults `$d000-$d02e` get, copied by `ROME5A0.HTM`                                                                                         |
| `ROMFDA3.HTM`                               | KERNAL `IOINIT` disassembled — CIA1/CIA2 ICR, CRA/CRB, DDRs, `$00`/`$01`                                                                                                               |
| `ROMFF5B.HTM`, `ROME518.HTM`, `ROME5A0.HTM` | `CINT` → I/O defaults → the table copy                                                                                                                                                 |
| `CIA1n.HTM`, `CIA2n.HTM`, `SIDn.HTM`        | CIA and SID registers, same layout as the VIC pages                                                                                                                                    |
| `MEMCFG.HTM`                                | the `$01` truth table, including how /CharEn, /LoRam and /HiRam derive it                                                                                                              |
| `B*.HTM`                                    | one page per opcode: bytes and cycles per addressing mode, **illegal opcodes included** (`BLAX` = `lax`, `BSAX`, `BDCP`, `BISB`, `BSLO`, `BSRE`, `BSHX/Y/A/S`, `BSBX`, `BLAE`, `BJAM`) |
| `ADDR*.HTM`, `CPUBUGS.HTM`                  | addressing modes with timings, CPU quirks                                                                                                                                              |
| `VICTYPES.HTM`, `VICTBL*.HTM`               | 6569 vs 6567: lines, cycles per line, vblank range, X coordinate per cycle                                                                                                             |
| `CARTMAIN.HTM`, `MMC*.HTM`                  | expansion port and cartridge basics — the EasyFlash ProgRef stays authoritative for this build                                                                                         |
| `GFX*.HTM`                                  | picture _file formats_ (Koala, Art Studio, FLI variants), not techniques                                                                                                               |
| `ROMxxxx.HTM`                               | commented BASIC/KERNAL disassembly, named by address                                                                                                                                   |

The boot-stub rules in _Cartridge boot_ above are all checkable here: `ROMFDA3.HTM` is where `DDRA = $3f` comes from,
and `ROMECB9.HTM` gives the `$d011 = $9b` / `$d016 = $08` the KERNAL would have left behind.
What it does **not** cover is the demo-coding side — there is no page on FLD, VSP, line crunch, AGSP or badline timing,
so `raster.acme` has no reference here beyond the raw register semantics.
That is what `c64docs/vic-ii.txt` is for.

### `submodules/aay1541` — the drive

1541 ROM disassembly (`RO41*.HTM`), drive zero page and RAM (`RA41*.HTM`), VIA registers (`VIA*.HTM`), job and error
codes.
Nothing the current build touches — it becomes relevant only if disk loading or a fastloader is ever added.
