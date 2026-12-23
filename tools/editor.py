#!/usr/bin/env python3
"""Edit the engine's tilesets and areas, inside the constraints the C64 and the engine put on them.

  tools/editor.py

Everything it loads and saves is described in tools/c64area.py: tilesets in assets/tilesets/, areas in assets/areas/.
Export (Ctrl+E) writes the current area into the four .bin files the build reads.

What it enforces rather than leaves to the build:

  - a char cell holds the tileset's shared %00 plus at most three colours of its own.  A stroke, fill or paste that
    would need a fourth is refused, and the cell flashes.
  - 128 slots of 3x2-char tiles, 32x32-tile areas, one %00 per tileset -- the format has no way to say otherwise.
  - a multicolor pixel is two C64 pixels wide, and every view draws it that way.

What it shows rather than enforces:

  - the sprite-pointer cells.  The screen ring puts the eight sprite pointers inside screen memory, so eight char
    cells of every 1024 take their %01/%10 colours from bytes the multiplexer rewrites every frame (RING_PHASE in
    src/config.acme says which).  Each gets a faint outline; one whose tile spends %01 or %10 there -- i.e. uses two or
    more colours besides %00 in that cell -- will visibly blink in the engine, and is outlined in magenta instead.
    The camera reaches every edge of the area, so every one of them can be seen.

Map view:    left paints the tileset selection as a stamp, right picks the tile under the cursor, Ctrl+wheel zooms.
             View > Quadrant/octant guides (Q) cuts the area into halves and eighths, to find your way around it.
             View > Fit (F) scales the area to the pane and follows its size; zooming by hand turns it off.
Tileset:     drag selects a rectangle; Ctrl+drag moves it, renumbering every map that uses the tileset.
             Ctrl+C / Ctrl+V copy and paste the selection's pixels.  Right click for rename and clear.
Tile editor: left paints the primary colour, right the secondary, Ctrl+click picks, Shift+click flood fills.
"""
import copy
import math
import os
import sys

import numpy as np
from PySide6.QtCore import Qt, QRectF, QPointF, Signal, QTimer
from PySide6.QtGui import (QAction, QColor, QImage, QKeySequence, QPainter, QPen, QUndoCommand, QUndoStack)
from PySide6.QtWidgets import (QApplication, QDockWidget, QInputDialog, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QMenu, QMessageBox, QFileDialog, QScrollArea, QVBoxLayout, QWidget)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64gfx as gfx
import c64area as ca
from c64gfx import (AREA_COLS, AREA_ROWS, TILE_COLS, TILE_ROWS, TILES, MC_PER_CHAR, ROWS_PER_CHAR,
                    MC_PER_TILE, ROWS_PER_TILE)
from c64area import SHEET_COLS, SHEET_ROWS, MAP_COLS, MAP_ROWS

PAL = gfx.PALETTE.astype(np.uint8)
TILE_W, TILE_H = MC_PER_TILE * 2, ROWS_PER_TILE      # a tile in C64 pixels: 24 x 16
CHAR_W, CHAR_H = MC_PER_CHAR * 2, ROWS_PER_CHAR      # a char: 8 x 8

# The overlays.  Subtle by default: they sit over art the author is trying to judge.
POINTER_PEN = QColor(255, 255, 255, 80)              # a sprite-pointer cell whose tile is immune there
BLINK_PEN = QColor(255, 64, 220, 230)                # ... and one that will blink in the engine
BLINK_FILL = QColor(255, 64, 220, 45)
REFUSED = QColor(255, 40, 40, 230)
QUADRANT_PEN = QColor(255, 255, 255, 170)            # the guides that cut the area into halves ...
OCTANT_PEN = QColor(255, 255, 255, 90)               # ... and eighths


def qimage(rgb):
    """A QImage that owns a copy of an (h, w, 3) or (h, w, 4) uint8 array."""
    arr = np.ascontiguousarray(rgb, dtype=np.uint8)
    h, w, d = arr.shape
    fmt = QImage.Format_RGB888 if d == 3 else QImage.Format_RGBA8888
    return QImage(arr.data, w, h, d * w, fmt).copy()


def tiles_rgb(ts):
    """(TILES, 16, 24, 3): every tile at C64 resolution, multicolor pixels doubled."""
    return np.repeat(PAL[ts.px], 2, axis=2)


class Snapshot(QUndoCommand):
    """Undo by value: (object, attribute, before, after) per thing touched.  The data is small enough to copy whole."""

    def __init__(self, text, changes, refresh):
        super().__init__(text)
        self.changes, self.refresh = changes, refresh

    def redo(self):
        for obj, attr, _, after in self.changes:
            setattr(obj, attr, copy.deepcopy(after))
        self.refresh()

    def undo(self):
        for obj, attr, before, _ in self.changes:
            setattr(obj, attr, copy.deepcopy(before))
        self.refresh()


# -------------------------------------------------------------------------------------------------------------
# the project: everything on disk, in memory
# -------------------------------------------------------------------------------------------------------------

class Project:
    def __init__(self):
        eng = ca.engine_constants()
        self.phase, self.engine_bg, self.mismatches = eng["phase"], eng["background"], eng["mismatches"]
        self.tilesets = {n: ca.Tileset.load(os.path.join(ca.TILESET_DIR, n + ".tileset"))
                         for n in ca.list_names(ca.TILESET_DIR, ".tileset")}
        self.areas = {n: ca.Area.load(os.path.join(ca.AREA_DIR, n + ".area"))
                      for n in ca.list_names(ca.AREA_DIR, ".area")}
        for a in self.areas.values():
            if a.tileset not in self.tilesets:
                raise ca.FormatError(f"area {a.name} uses tileset {a.tileset!r}, which does not exist")
        self.spoiled = ca.spoiled_cells(self.phase)

    def areas_using(self, tileset):
        return [a for a in self.areas.values() if a.tileset == tileset]

    def save(self):
        for ts in self.tilesets.values():
            ts.save()
        for a in self.areas.values():
            a.save()


# -------------------------------------------------------------------------------------------------------------
# palette
# -------------------------------------------------------------------------------------------------------------

class PaletteBar(QWidget):
    changed = Signal()
    SW = 26

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.primary, self.secondary = 1, 0
        self.setFixedHeight(self.SW * 2 + 4)
        self.setMinimumWidth(self.SW * 8)
        self.setToolTip("left: primary colour, right: secondary.  The marked swatch is the tileset's %00.")

    def swatch(self, i):
        w = self.width() / 8
        return QRectF((i % 8) * w + 1, (i // 8) * (self.SW + 2) + 1, w - 2, self.SW)

    def paintEvent(self, _):
        p = QPainter(self)
        ts = self.win.tileset
        for i in range(16):
            r = self.swatch(i)
            p.fillRect(r, QColor(*PAL[i]))
            light = gfx.LUMA[i] >= 5
            ink = QColor(0, 0, 0) if light else QColor(255, 255, 255)
            if ts is not None and i == ts.bg:
                p.setPen(ink)
                p.drawText(r.adjusted(3, 0, 0, 0), Qt.AlignLeft | Qt.AlignBottom, "%00")
            for colour, label in ((self.primary, "P"), (self.secondary, "S")):
                if i == colour:
                    p.setPen(QPen(ink, 2))
                    p.drawRect(r.adjusted(1, 1, -1, -1))
                    p.drawText(r.adjusted(0, 0, -3, 0), Qt.AlignRight | Qt.AlignTop, label)

    def mousePressEvent(self, e):
        for i in range(16):
            if self.swatch(i).contains(e.position()):
                if e.button() == Qt.RightButton:
                    self.secondary = i
                else:
                    self.primary = i
                self.win.status(f"{'secondary' if e.button() == Qt.RightButton else 'primary'}: "
                                f"{gfx.COLOR_NAMES[i]}")
                self.update()
                self.changed.emit()


# -------------------------------------------------------------------------------------------------------------
# tileset sheet
# -------------------------------------------------------------------------------------------------------------

class SheetView(QWidget):
    selectionChanged = Signal()
    Z = 2

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.sel = (0, 0, 0, 0)          # r0, c0, r1, c1 inclusive, in sheet tiles
        self.anchor = None
        self.moving = None               # (grab row, grab col, current row, current col) while Ctrl-dragging
        self.image = None
        self.setFixedSize(SHEET_COLS * TILE_W * self.Z, SHEET_ROWS * TILE_H * self.Z)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.context_menu)

    # --- geometry ------------------------------------------------------------------------------------------

    def cell_at(self, pos):
        c = int(pos.x() // (TILE_W * self.Z))
        r = int(pos.y() // (TILE_H * self.Z))
        return min(max(r, 0), SHEET_ROWS - 1), min(max(c, 0), SHEET_COLS - 1)

    def rect_of(self, r0, c0, r1, c1):
        tw, th = TILE_W * self.Z, TILE_H * self.Z
        return QRectF(c0 * tw, r0 * th, (c1 - c0 + 1) * tw, (r1 - r0 + 1) * th)

    def slots(self, sel=None):
        r0, c0, r1, c1 = sel or self.sel
        return [[r * SHEET_COLS + c for c in range(c0, c1 + 1)] for r in range(r0, r1 + 1)]

    def select(self, r0, c0, r1, c1):
        self.sel = (min(r0, r1), min(c0, c1), max(r0, r1), max(c0, c1))
        self.update()
        self.selectionChanged.emit()

    # --- drawing -------------------------------------------------------------------------------------------

    def refresh(self):
        ts = self.win.tileset
        if ts is None:
            self.image = None
        else:
            t = tiles_rgb(ts).reshape(SHEET_ROWS, SHEET_COLS, TILE_H, TILE_W, 3)
            self.image = qimage(t.transpose(0, 2, 1, 3, 4).reshape(SHEET_ROWS * TILE_H, SHEET_COLS * TILE_W, 3))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(30, 30, 30))
        ts = self.win.tileset
        if self.image is None or ts is None:
            return
        p.drawImage(QRectF(self.rect()), self.image)
        used = [ts.used(s) for s in range(TILES)]
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        for s in range(TILES):
            r, c = divmod(s, SHEET_COLS)
            box = self.rect_of(r, c, r, c)
            if not used[s] and s not in ts.names:
                p.fillRect(box, QColor(0, 0, 0, 90))
            p.drawRect(box.adjusted(0, 0, -1, -1))
        p.setPen(QPen(QColor(255, 255, 255), 2))
        p.drawRect(self.rect_of(*self.sel).adjusted(1, 1, -1, -1))
        if self.moving:
            gr, gc, cr, cc = self.moving
            r0, c0, r1, c1 = self.sel
            dr, dc = self.clamp_shift(cr - gr, cc - gc)
            p.setPen(QPen(QColor(255, 220, 60), 2, Qt.DashLine))
            p.drawRect(self.rect_of(r0 + dr, c0 + dc, r1 + dr, c1 + dc).adjusted(1, 1, -1, -1))

    def clamp_shift(self, dr, dc):
        r0, c0, r1, c1 = self.sel
        return (min(max(dr, -r0), SHEET_ROWS - 1 - r1), min(max(dc, -c0), SHEET_COLS - 1 - c1))

    # --- mouse ---------------------------------------------------------------------------------------------

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        r, c = self.cell_at(e.position())
        r0, c0, r1, c1 = self.sel
        if e.modifiers() & Qt.ControlModifier and r0 <= r <= r1 and c0 <= c <= c1:
            self.moving = (r, c, r, c)
        else:
            self.anchor = (r, c)
            self.select(r, c, r, c)

    def mouseMoveEvent(self, e):
        r, c = self.cell_at(e.position())
        if self.moving:
            self.moving = self.moving[:2] + (r, c)
            self.update()
        elif self.anchor and e.buttons() & Qt.LeftButton:
            self.select(self.anchor[0], self.anchor[1], r, c)
        ts = self.win.tileset
        if ts is not None:
            slot = r * SHEET_COLS + c
            self.win.status(f"slot {slot}  {ts.names.get(slot, '')}", 0)

    def mouseReleaseEvent(self, e):
        if self.moving:
            gr, gc, cr, cc = self.moving
            self.moving = None
            dr, dc = self.clamp_shift(cr - gr, cc - gc)
            if dr or dc:
                r0, c0, r1, c1 = self.sel
                self.win.move_slots(self.slots(), self.slots((r0 + dr, c0 + dc, r1 + dr, c1 + dc)))
                self.select(r0 + dr, c0 + dc, r1 + dr, c1 + dc)
            self.update()
        self.anchor = None

    def context_menu(self, pos):
        m = QMenu(self)
        m.addAction("Rename tile…", self.win.rename_tile)
        m.addAction("Clear selection to %00", self.win.clear_tiles)
        m.addSeparator()
        m.addAction("Copy", self.win.copy_tiles)
        m.addAction("Paste", self.win.paste_tiles)
        m.exec(self.mapToGlobal(pos))


# -------------------------------------------------------------------------------------------------------------
# tile editor
# -------------------------------------------------------------------------------------------------------------

class TileEditor(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.before = None
        self.flash = []                  # (slot, char) cells to outline after a refused edit
        self.flash_timer = QTimer(self)
        self.flash_timer.setSingleShot(True)
        self.flash_timer.setInterval(500)
        self.flash_timer.timeout.connect(self.clear_flash)
        self.setMinimumSize(300, 220)
        self.setMouseTracking(True)

    def clear_flash(self):
        self.flash = []
        self.update()

    # --- geometry: the selection is edited as one picture ---------------------------------------------------

    def block(self):
        r0, c0, r1, c1 = self.win.sheet.sel
        return r0, c0, r1 - r0 + 1, c1 - c0 + 1

    def scale(self):
        _, _, h, w = self.block()
        rows, cols = h * ROWS_PER_TILE, w * MC_PER_TILE
        s = max(2, int(min(self.width() / (cols * 2), self.height() / rows)))
        return s, (self.width() - cols * 2 * s) / 2, (self.height() - rows * s) / 2

    def pixel_at(self, pos):
        s, ox, oy = self.scale()
        _, _, h, w = self.block()
        x, y = int((pos.x() - ox) // (2 * s)), int((pos.y() - oy) // s)
        if 0 <= x < w * MC_PER_TILE and 0 <= y < h * ROWS_PER_TILE:
            return y, x
        return None

    def locate(self, y, x):
        """Canvas pixel -> (slot, row within the tile, column within the tile)."""
        r0, c0, _, _ = self.block()
        slot = (r0 + y // ROWS_PER_TILE) * SHEET_COLS + c0 + x // MC_PER_TILE
        return slot, y % ROWS_PER_TILE, x % MC_PER_TILE

    def canvas(self):
        r0, c0, h, w = self.block()
        ts = self.win.tileset
        rows = [np.concatenate([ts.px[(r0 + r) * SHEET_COLS + c0 + c] for c in range(w)], axis=1) for r in range(h)]
        return np.concatenate(rows, axis=0)

    # --- drawing -------------------------------------------------------------------------------------------

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(30, 30, 30))
        ts = self.win.tileset
        if ts is None:
            return
        s, ox, oy = self.scale()
        _, _, h, w = self.block()
        cv = self.canvas()
        rows, cols = cv.shape
        p.drawImage(QRectF(ox, oy, cols * 2 * s, rows * s), qimage(np.repeat(PAL[cv], 2, axis=1)))

        if self.win.act_codes.isChecked():
            # The pixels the encoder puts in %01/%10 -- the ones a sprite pointer byte would recolour.
            codes = self.win.codes()
            r0, c0, _, _ = self.block()
            p.setPen(Qt.NoPen)
            for y in range(rows):
                for x in range(cols):
                    slot, ly, lx = self.locate(y, x)
                    if codes[slot, ly, lx] in (1, 2):
                        ink = QColor(0, 0, 0, 150) if gfx.LUMA[int(cv[y, x])] >= 5 else QColor(255, 255, 255, 150)
                        p.setBrush(ink)
                        d = max(2.0, s / 4)
                        p.drawEllipse(QPointF(ox + (x + 0.5) * 2 * s, oy + (y + 0.5) * s), d / 2, d / 2)

        def lines(step_x, step_y, colour):
            p.setPen(QPen(colour, 1))
            for x in range(0, cols + 1, step_x):
                p.drawLine(QPointF(ox + x * 2 * s, oy), QPointF(ox + x * 2 * s, oy + rows * s))
            for y in range(0, rows + 1, step_y):
                p.drawLine(QPointF(ox, oy + y * s), QPointF(ox + cols * 2 * s, oy + y * s))

        if s >= 8:
            lines(1, 1, QColor(0, 0, 0, 30))
        lines(MC_PER_CHAR, ROWS_PER_CHAR, QColor(255, 255, 255, 60))
        lines(MC_PER_TILE, ROWS_PER_TILE, QColor(255, 255, 255, 150))

        if self.flash:
            r0, c0, _, _ = self.block()
            p.setPen(QPen(REFUSED, 3))
            for slot, char in self.flash:
                tr, tc = divmod(slot, SHEET_COLS)
                cr, cc = divmod(char, TILE_COLS)
                x = (tc - c0) * MC_PER_TILE + cc * MC_PER_CHAR
                y = (tr - r0) * ROWS_PER_TILE + cr * ROWS_PER_CHAR
                p.drawRect(QRectF(ox + x * 2 * s, oy + y * s, MC_PER_CHAR * 2 * s, ROWS_PER_CHAR * s))

    # --- editing -------------------------------------------------------------------------------------------

    def apply(self, edits):
        """Apply {(slot, row, col): colour} to the live tileset, or refuse the lot if any cell would break."""
        ts = self.win.tileset
        trial = ts.px.copy()
        cells = set()
        for (slot, y, x), colour in edits.items():
            trial[slot, y, x] = colour
            cells.add((slot, ca.char_of(y, x)))
        bad = [(slot, char, ca.cell_colors(trial[slot][ca.char_box(char)], ts.bg)) for slot, char in cells]
        bad = [b for b in bad if len(b[2]) > ca.FREE_COLORS]
        if bad:
            slot, char, used = bad[0]
            self.win.status("refused: that char cell would need " + ", ".join(gfx.COLOR_NAMES[c] for c in used)
                            + f" besides the background {gfx.COLOR_NAMES[ts.bg]} -- three is the limit")
            self.flash = [(s, c) for s, c, _ in bad]
            self.flash_timer.start()
            self.update()
            return False
        if (trial != ts.px).any():
            ts.px = trial
            self.win.tileset_changed()
        return True

    def mousePressEvent(self, e):
        hit = self.pixel_at(e.position())
        if hit is None or self.win.tileset is None:
            return
        y, x = hit
        ts = self.win.tileset
        right = e.button() == Qt.RightButton
        colour = self.win.palette.secondary if right else self.win.palette.primary
        mods = e.modifiers()
        if mods & Qt.ControlModifier:
            picked = int(self.canvas()[y, x])
            if right:
                self.win.palette.secondary = picked
            else:
                self.win.palette.primary = picked
            self.win.palette.update()
            self.win.status(f"picked {gfx.COLOR_NAMES[picked]}")
            return
        self.before = ts.px.copy()
        if mods & Qt.ShiftModifier:
            self.flood(y, x, colour)
            self.commit("flood fill")
        else:
            self.apply({self.locate(y, x): colour})

    def mouseMoveEvent(self, e):
        hit = self.pixel_at(e.position())
        if hit is None or self.win.tileset is None:
            return
        y, x = hit
        slot, ly, lx = self.locate(y, x)
        ts = self.win.tileset
        char = ca.char_of(ly, lx)
        used = ca.cell_colors(ts.cell(slot, char), ts.bg)
        self.win.status(f"slot {slot} {ts.names.get(slot, '')}  char {char}  "
                        f"{gfx.COLOR_NAMES[int(ts.px[slot, ly, lx])]}  — cell uses {len(used)}/3: "
                        + (", ".join(gfx.COLOR_NAMES[c] for c in used) or "only %00"), 0)
        if self.before is not None and e.buttons() & (Qt.LeftButton | Qt.RightButton):
            right = bool(e.buttons() & Qt.RightButton)
            self.apply({(slot, ly, lx): self.win.palette.secondary if right else self.win.palette.primary})

    def mouseReleaseEvent(self, e):
        self.commit("paint")

    def commit(self, text):
        ts = self.win.tileset
        if self.before is not None and (self.before != ts.px).any():
            self.win.push(text, [(ts, "px", self.before, ts.px.copy())])
        self.before = None

    def flood(self, y, x, colour):
        cv = self.canvas()
        target = cv[y, x]
        if target == colour:
            return
        seen = np.zeros(cv.shape, dtype=bool)
        stack, edits = [(y, x)], {}
        while stack:
            cy, cx = stack.pop()
            if not (0 <= cy < cv.shape[0] and 0 <= cx < cv.shape[1]) or seen[cy, cx] or cv[cy, cx] != target:
                continue
            seen[cy, cx] = True
            edits[self.locate(cy, cx)] = colour
            stack += [(cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)]
        self.apply(edits)


# -------------------------------------------------------------------------------------------------------------
# map
# -------------------------------------------------------------------------------------------------------------

class MapView(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.zoom = 2
        self.image = None
        self.hover = None
        self.before = None
        self.setMouseTracking(True)
        self.resize_to_zoom()

    def resize_to_zoom(self):
        self.setFixedSize(round(AREA_COLS * TILE_W * self.zoom), round(AREA_ROWS * TILE_H * self.zoom))

    def set_zoom(self, z):
        self.zoom = min(max(z, 0.25), 6)
        self.resize_to_zoom()
        self.update()

    def step_zoom(self, direction):
        """Zoom by hand: to the next whole factor, which ends fitting."""
        self.win.act_fit.setChecked(False)
        z = math.floor(self.zoom + 1e-6) + 1 if direction > 0 else math.ceil(self.zoom - 1e-6) - 1
        self.set_zoom(max(z, 1))

    def fit(self, size):
        """Scale the area to fill `size` (the pane's viewport), keeping pixels square."""
        if size.width() > 0 and size.height() > 0:
            self.set_zoom(min(size.width() / (AREA_COLS * TILE_W), size.height() / (AREA_ROWS * TILE_H)))

    def refresh(self):
        area, ts = self.win.area, self.win.tileset
        if area is None:
            self.image = None
        else:
            t = tiles_rgb(ts)[area.map]                      # (32, 32, 16, 24, 3)
            self.image = qimage(t.transpose(0, 2, 1, 3, 4).reshape(AREA_ROWS * TILE_H, AREA_COLS * TILE_W, 3))
            self.blink = area.blinking(ts, self.win.project.phase)
        self.update()

    def tile_at(self, pos):
        c = int(pos.x() // (TILE_W * self.zoom))
        r = int(pos.y() // (TILE_H * self.zoom))
        if 0 <= r < AREA_ROWS and 0 <= c < AREA_COLS:
            return r, c
        return None

    def paintEvent(self, _):
        p = QPainter(self)
        if self.image is None:
            p.fillRect(self.rect(), QColor(30, 30, 30))
            return
        z = self.zoom
        p.drawImage(QRectF(self.rect()), self.image)
        if self.win.act_grid.isChecked():
            p.setPen(QPen(QColor(0, 0, 0, 50), 1))
            for c in range(AREA_COLS + 1):
                p.drawLine(QPointF(c * TILE_W * z, 0), QPointF(c * TILE_W * z, self.height()))
            for r in range(AREA_ROWS + 1):
                p.drawLine(QPointF(0, r * TILE_H * z), QPointF(self.width(), r * TILE_H * z))
        if self.win.act_guides.isChecked():
            # The area cut into eighths along each axis (every 4 tiles), the middle lines -- the quadrants -- stronger.
            for k in range(1, 8):
                if k == 4:
                    p.setPen(QPen(QUADRANT_PEN, 2))
                else:
                    p.setPen(QPen(OCTANT_PEN, 1, Qt.DashLine))
                x = k * AREA_COLS // 8 * TILE_W * z
                y = k * AREA_ROWS // 8 * TILE_H * z
                p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
                p.drawLine(QPointF(0, y), QPointF(self.width(), y))
        if self.win.act_pointers.isChecked():
            for (mc, mr), (_, _, blinks) in self.blink.items():
                box = QRectF(mc * CHAR_W * z, mr * CHAR_H * z, CHAR_W * z, CHAR_H * z).adjusted(0.5, 0.5, -0.5, -0.5)
                if blinks:
                    p.fillRect(box, BLINK_FILL)
                    p.setPen(QPen(BLINK_PEN, 1))
                else:
                    p.setPen(QPen(POINTER_PEN, 1, Qt.DotLine))
                p.drawRect(box)
        if self.hover:
            r, c = self.hover
            r0, c0, r1, c1 = self.win.sheet.sel
            h, w = min(r1 - r0 + 1, AREA_ROWS - r), min(c1 - c0 + 1, AREA_COLS - c)
            p.setPen(QPen(QColor(255, 255, 255, 200), 1))
            p.drawRect(QRectF(c * TILE_W * z, r * TILE_H * z, w * TILE_W * z, h * TILE_H * z).adjusted(0, 0, -1, -1))

    def stamp(self, r, c):
        area = self.win.area
        for i, row in enumerate(self.win.sheet.slots()):
            for j, slot in enumerate(row):
                if r + i < AREA_ROWS and c + j < AREA_COLS:
                    area.map[r + i, c + j] = slot
        self.refresh()

    def mousePressEvent(self, e):
        hit = self.tile_at(e.position())
        if hit is None or self.win.area is None:
            return
        if e.button() == Qt.RightButton:
            slot = int(self.win.area.map[hit])
            r, c = divmod(slot, SHEET_COLS)
            self.win.sheet.select(r, c, r, c)
            return
        self.before = self.win.area.map.copy()
        self.stamp(*hit)

    def mouseMoveEvent(self, e):
        hit = self.tile_at(e.position())
        if hit != self.hover:
            self.hover = hit
            self.update()
        if hit is None or self.win.area is None:
            return
        if self.before is not None and e.buttons() & Qt.LeftButton:
            self.stamp(*hit)
        x, y = e.position().x(), e.position().y()
        mc, mr = int(x // (CHAR_W * self.zoom)), int(y // (CHAR_H * self.zoom))
        slot = int(self.win.area.map[hit])
        text = f"tile ({hit[1]},{hit[0]})  char ({mc},{mr})  slot {slot} {self.win.tileset.names.get(slot, '')}"
        if (mc, mr) in self.blink:
            sprite, _, blinks = self.blink[(mc, mr)]
            text += (f"  — sprite {sprite}'s pointer byte: "
                     + ("this tile uses %01/%10 here, it will blink" if blinks
                        else "immune, only %00 and one colour here"))
        self.win.status(text, 0)

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def mouseReleaseEvent(self, e):
        area = self.win.area
        if self.before is not None and (self.before != area.map).any():
            self.win.push("stamp", [(area, "map", self.before, area.map.copy())])
        self.before = None

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.step_zoom(1 if e.angleDelta().y() > 0 else -1)
            e.accept()
        else:
            e.ignore()


class MapScroll(QScrollArea):
    """The map's pane: refits the map whenever it is resized, while View > Fit is on."""

    def __init__(self, win):
        super().__init__()
        self.win = win

    def set_fit(self, on):
        # Fitting never needs scroll bars, and letting them come and go would change the viewport it fits to.
        policy = Qt.ScrollBarAlwaysOff if on else Qt.ScrollBarAsNeeded
        self.setHorizontalScrollBarPolicy(policy)
        self.setVerticalScrollBarPolicy(policy)
        if on:
            self.win.map.fit(self.viewport().size())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.win.act_fit.isChecked():
            self.win.map.fit(self.viewport().size())


# -------------------------------------------------------------------------------------------------------------
# main window
# -------------------------------------------------------------------------------------------------------------

class Window(QMainWindow):
    def __init__(self, project):
        super().__init__()
        self.project = project
        self.area = None
        self.clipboard = None
        self._codes = None
        self.undo = QUndoStack(self)
        self.undo.cleanChanged.connect(self.update_title)

        self.make_actions()
        self.sheet = SheetView(self)
        self.palette = PaletteBar(self)
        self.editor = TileEditor(self)
        self.map = MapView(self)

        self.scroll = MapScroll(self)
        self.scroll.setWidget(self.map)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.setCentralWidget(self.scroll)
        self.act_fit.toggled.connect(self.scroll.set_fit)
        self.scroll.set_fit(self.act_fit.isChecked())

        self.area_list = QListWidget()
        self.area_list.currentItemChanged.connect(self.area_selected)
        self.dock("Areas", self.area_list, Qt.LeftDockWidgetArea)
        self.sheet_dock = self.dock("Tileset", self.sheet, Qt.RightDockWidgetArea)
        tile = QWidget()
        lay = QVBoxLayout(tile)
        lay.addWidget(self.palette)
        lay.addWidget(self.editor, 1)
        self.dock("Tile", tile, Qt.RightDockWidgetArea)

        self.sheet.selectionChanged.connect(self.editor.update)
        self.sheet.selectionChanged.connect(self.map.update)
        self.palette.changed.connect(self.editor.update)

        self.fill_area_list()
        self.resize(1600, 1000)
        self.update_title()
        for m in project.mismatches:
            self.status("src/config.acme: " + m)

    def dock(self, title, widget, where):
        d = QDockWidget(title, self)
        d.setObjectName(title)
        d.setWidget(widget)
        self.addDockWidget(where, d)
        return d

    def make_actions(self):
        mb = self.menuBar()

        def act(menu, text, slot, key=None, checkable=False, checked=False):
            a = QAction(text, self)
            if key:
                a.setShortcut(QKeySequence(key))
            if checkable:
                a.setCheckable(True)
                a.setChecked(checked)
                a.toggled.connect(lambda _: self.refresh())
            if slot:
                a.triggered.connect(slot)
            menu.addAction(a)
            return a

        f = mb.addMenu("&File")
        act(f, "&Save all", self.save, QKeySequence.Save)
        act(f, "&Export area to engine", self.export, "Ctrl+E")
        f.addSeparator()
        act(f, "&Quit", self.close, QKeySequence.Quit)

        e = mb.addMenu("&Edit")
        e.addAction(self.undo_stack_action(True))
        e.addAction(self.undo_stack_action(False))
        e.addSeparator()
        act(e, "&Copy tiles", self.copy_tiles, QKeySequence.Copy)
        act(e, "&Paste tiles", self.paste_tiles, QKeySequence.Paste)
        act(e, "C&lear tiles to %00", self.clear_tiles, QKeySequence.Delete)
        act(e, "&Rename tile…", self.rename_tile, "F2")

        a = mb.addMenu("&Area")
        act(a, "&New area…", self.new_area, QKeySequence.New)

        t = mb.addMenu("&Tileset")
        act(t, "&New tileset…", self.new_tileset)
        act(t, "&Import .tiles source…", self.import_tiles)
        act(t, "Change &background (%00)…", self.change_background)

        v = mb.addMenu("&View")
        self.act_pointers = act(v, "Sprite-&pointer cells", None, "P", True, True)
        self.act_grid = act(v, "Tile &grid", None, "G", True, False)
        self.act_guides = act(v, "&Quadrant/octant guides", None, "Q", True, False)
        self.act_codes = act(v, "Mark %01/%10 pixels in the tile &editor", None, "C", True, False)
        v.addSeparator()
        self.act_fit = QAction("&Fit area to pane", self)
        self.act_fit.setShortcut(QKeySequence("F"))
        self.act_fit.setCheckable(True)
        self.act_fit.setChecked(True)
        v.addAction(self.act_fit)
        act(v, "Zoom &in", lambda: self.map.step_zoom(1), QKeySequence.ZoomIn)
        act(v, "Zoom &out", lambda: self.map.step_zoom(-1), QKeySequence.ZoomOut)

    def undo_stack_action(self, undo):
        a = self.undo.createUndoAction(self, "&Undo") if undo else self.undo.createRedoAction(self, "&Redo")
        a.setShortcut(QKeySequence.Undo if undo else QKeySequence.Redo)
        return a

    # --- state ---------------------------------------------------------------------------------------------

    @property
    def tileset(self):
        return self.project.tilesets[self.area.tileset] if self.area else None

    def status(self, text, timeout=6000):
        self.statusBar().showMessage(text, timeout)

    def update_title(self, *_):
        name = self.area.name if self.area else "no area"
        self.setWindowTitle(f"c64engine editor — {name}{'' if self.undo.isClean() else ' *'}")

    def fill_area_list(self, select=None):
        self.area_list.blockSignals(True)
        self.area_list.clear()
        for n, a in sorted(self.project.areas.items()):
            item = QListWidgetItem(f"{n}  ({a.tileset})")
            item.setData(Qt.UserRole, n)
            self.area_list.addItem(item)
        self.area_list.blockSignals(False)
        names = sorted(self.project.areas)
        if names:
            self.area_list.setCurrentRow(names.index(select) if select in names else 0)

    def area_selected(self, item, _=None):
        if item is None:
            return
        self.area = self.project.areas[item.data(Qt.UserRole)]
        self.sheet_dock.setWindowTitle(f"Tileset — {self.area.tileset}")
        self.update_title()
        self.refresh()

    def codes(self):
        if self._codes is None:
            self._codes = self.tileset.encode()[3]
        return self._codes

    def tileset_changed(self):
        self._codes = None
        self.refresh()

    def refresh(self):
        self._codes = None
        self.sheet.refresh()
        self.map.refresh()
        self.editor.update()
        self.palette.update()

    def push(self, text, changes):
        self.undo.push(Snapshot(text, changes, self.refresh))

    # --- tileset operations --------------------------------------------------------------------------------

    def move_slots(self, src, dst):
        ts = self.tileset
        src = [s for row in src for s in row]
        dst = [d for row in dst for d in row]
        perm = ca.permutation_for_move(src, dst)
        px = ts.px.copy()
        for s in range(TILES):
            px[perm[s]] = ts.px[s]
        names = {perm[s]: n for s, n in ts.names.items()}
        lut = np.array(perm, dtype=np.uint8)
        changes = [(ts, "px", ts.px.copy(), px), (ts, "names", dict(ts.names), names)]
        users = self.project.areas_using(ts.name)
        changes += [(a, "map", a.map.copy(), lut[a.map]) for a in users]
        self.push("move tiles", changes)
        self.status(f"moved {len(src)} tile(s); renumbered {len(users)} area(s) using {ts.name}: "
                    + ", ".join(a.name for a in users))

    def copy_tiles(self):
        if self.tileset is None:
            return
        self.clipboard = (self.tileset.bg, [[self.tileset.px[s].copy() for s in row] for row in self.sheet.slots()])
        self.status(f"copied {sum(len(r) for r in self.clipboard[1])} tile(s)")

    def paste_tiles(self):
        ts = self.tileset
        if ts is None or self.clipboard is None:
            return
        bg, rows = self.clipboard
        r0, c0, _, _ = self.sheet.sel
        px = ts.px.copy()
        for i, row in enumerate(rows):
            for j, tile in enumerate(row):
                if r0 + i < SHEET_ROWS and c0 + j < SHEET_COLS:
                    px[(r0 + i) * SHEET_COLS + c0 + j] = tile
        bad = ts.violations(px)
        if bad:
            self.status("refused: " + ca.describe_violation(*bad[0])
                        + (f" -- copied against {gfx.COLOR_NAMES[bg]}" if bg != ts.bg else ""))
            return
        self.push("paste tiles", [(ts, "px", ts.px.copy(), px)])

    def clear_tiles(self):
        ts = self.tileset
        if ts is None:
            return
        px = ts.px.copy()
        names = dict(ts.names)
        for row in self.sheet.slots():
            for s in row:
                px[s] = ts.bg
                names.pop(s, None)
        self.push("clear tiles", [(ts, "px", ts.px.copy(), px), (ts, "names", dict(ts.names), names)])

    def rename_tile(self):
        ts = self.tileset
        if ts is None:
            return
        r0, c0, _, _ = self.sheet.sel
        slot = r0 * SHEET_COLS + c0
        text, ok = QInputDialog.getText(self, "Rename tile", f"Name of slot {slot}:", QLineEdit.Normal,
                                        ts.names.get(slot, ""))
        if ok:
            names = dict(ts.names)
            if text.strip():
                names[slot] = text.strip()
            else:
                names.pop(slot, None)
            self.push("rename tile", [(ts, "names", dict(ts.names), names)])

    def change_background(self):
        ts = self.tileset
        if ts is None:
            return
        name, ok = QInputDialog.getItem(self, "Background", f"%00 for tileset {ts.name}:", gfx.COLOR_NAMES,
                                        ts.bg, False)
        if not ok:
            return
        bg = gfx.COLOR_NAMES.index(name)
        bad = ts.violations(bg=bg)
        if bad:
            QMessageBox.warning(self, "Background", f"{len(bad)} char cell(s) would need a fourth colour, e.g. "
                                + ca.describe_violation(*bad[0]))
            return
        self.push("change background", [(ts, "bg", ts.bg, bg)])

    # --- project operations --------------------------------------------------------------------------------

    def ask_name(self, title, existing):
        name, ok = QInputDialog.getText(self, title, "Name:")
        name = name.strip()
        if not ok or not name:
            return None
        if not name.replace("_", "").replace("-", "").isalnum():
            QMessageBox.warning(self, title, "Use letters, digits, '-' and '_' only.")
            return None
        if name in existing:
            QMessageBox.warning(self, title, f"{name!r} already exists.")
            return None
        return name

    def new_area(self):
        if not self.project.tilesets:
            QMessageBox.information(self, "New area", "Create or import a tileset first.")
            return
        name = self.ask_name("New area", self.project.areas)
        if not name:
            return
        names = sorted(self.project.tilesets)
        current = names.index(self.area.tileset) if self.area else 0
        ts, ok = QInputDialog.getItem(self, "New area", "Tileset:", names, current, False)
        if ok:
            self.add_area(ca.Area(name, ts))

    def add_area(self, area):
        self.project.areas[area.name] = area
        area.save()                     # an area exists on disk from the start, like the tileset it names
        self.fill_area_list(area.name)

    def new_tileset(self):
        name = self.ask_name("New tileset", self.project.tilesets)
        if not name:
            return
        bg, ok = QInputDialog.getItem(self, "New tileset", "Background (%00):", gfx.COLOR_NAMES,
                                      self.project.engine_bg or 0, False)
        if not ok:
            return
        ts = ca.Tileset(name, gfx.COLOR_NAMES.index(bg))
        self.add_tileset(ts)

    def add_tileset(self, ts):
        self.project.tilesets[ts.name] = ts
        ts.save()
        if ts.name not in self.project.areas:
            self.add_area(ca.Area(ts.name, ts.name))
            self.status(f"tileset {ts.name} created, with an area of the same name to edit it in")
        else:
            self.status(f"tileset {ts.name} created; make an area that uses it to edit it")

    def import_tiles(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import .tiles source", ca.ROOT, "Tiles sources (*.tiles)")
        if not path:
            return
        name = self.ask_name("Import tileset", self.project.tilesets)
        if not name:
            return
        try:
            ts = ca.import_tiles(path, name)
        except SystemExit as e:             # mktiles reports source errors this way
            QMessageBox.warning(self, "Import", str(e))
            return
        self.add_tileset(ts)

    def save(self):
        self.project.save()
        self.undo.setClean()
        self.status("saved")

    def export(self):
        if self.area is None:
            return
        ts = self.tileset
        if self.project.engine_bg != ts.bg:
            have = gfx.COLOR_NAMES[self.project.engine_bg] if self.project.engine_bg is not None else "?"
            r = QMessageBox.question(self, "Export", f"src/config.acme has AREA_BACKGROUND = {have}, but tileset "
                                     f"{ts.name} is drawn against {gfx.COLOR_NAMES[ts.bg]}.\n\n"
                                     f"Set AREA_BACKGROUND to {gfx.COLOR_NAMES[ts.bg]}?",
                                     QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Yes:
                ca.set_engine_background(ts.bg)
                self.project.engine_bg = ts.bg
        try:
            warnings = ca.export(self.area, ts)
        except ca.FormatError as e:
            QMessageBox.warning(self, "Export", str(e))
            return
        self.status(f"exported area {self.area.name} to map.bin, colors.bin, screen.bin, pixels.bin"
                    + ("; " + "; ".join(warnings) if warnings else ""))

    def closeEvent(self, e):
        if not self.undo.isClean():
            r = QMessageBox.question(self, "Unsaved changes", "Save before quitting?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                e.ignore()
                return
            if r == QMessageBox.Save:
                self.save()
        e.accept()


def main():
    app = QApplication(sys.argv)
    try:
        project = Project()
    except ca.FormatError as e:
        QMessageBox.critical(None, "c64engine editor", str(e))
        return 1
    win = Window(project)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
