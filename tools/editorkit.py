"""What tools/tatort.py (tiles and areas) and tools/phantombild.py share: the widgets and the main window's plumbing.

Nothing in here knows what a tile or a sprite is.
A sheet is a grid of numbered slots, a pixel editor shows the sheet's selection as one picture, a swatch bar holds a
primary and a secondary choice, and the window owns the undo stack, the menus and the documents on disk.
The two editors fill in the rest by subclassing; every hook is a method that raises or does nothing here.
"""
import copy
import sys

import numpy as np
from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QAction, QColor, QImage, QKeySequence, QPainter, QPen, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (QApplication, QDockWidget, QInputDialog, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QMessageBox, QWidget)

import c64gfx as gfx
from c64area import FormatError

PAL = gfx.PALETTE.astype(np.uint8)
PANE = QColor(30, 30, 30)                            # what surrounds the art


def qimage(rgb):
    """A QImage that owns a copy of an (h, w, 3) or (h, w, 4) uint8 array."""
    arr = np.ascontiguousarray(rgb, dtype=np.uint8)
    h, w, d = arr.shape
    fmt = QImage.Format_RGB888 if d == 3 else QImage.Format_RGBA8888
    return QImage(arr.data, w, h, d * w, fmt).copy()


def ink_on(colour):
    """Black or white, whichever is readable on a VIC colour."""
    return QColor(0, 0, 0) if gfx.LUMA[colour] >= 5 else QColor(255, 255, 255)


def region(values, y, x):
    """The 4-connected pixels of the same value as (y, x), as a list of (row, column)."""
    target = values[y, x]
    seen = np.zeros(values.shape, dtype=bool)
    stack, out = [(y, x)], []
    while stack:
        cy, cx = stack.pop()
        if (not (0 <= cy < values.shape[0] and 0 <= cx < values.shape[1]) or seen[cy, cx]
                or values[cy, cx] != target):
            continue
        seen[cy, cx] = True
        out.append((cy, cx))
        stack += [(cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)]
    return out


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
# swatches
# -------------------------------------------------------------------------------------------------------------

class SwatchBar(QWidget):
    """A grid of colour swatches.  Left click is the primary choice, right click the secondary."""
    changed = Signal()
    SW = 26
    COLS, ROWS = 8, 2

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setFixedHeight(self.SW * self.ROWS + 4)
        self.setMinimumWidth(self.SW * self.COLS)

    # --- hooks ---------------------------------------------------------------------------------------------

    def count(self):
        return self.COLS * self.ROWS

    def colour(self, i):
        """The VIC colour swatch i shows."""
        return i

    def note(self, i):
        """Text for the swatch's lower left corner."""
        return ""

    def marks(self, i):
        """Which of "P" and "S" are on swatch i."""
        return ""

    def clicked(self, i, right):
        raise NotImplementedError

    # -------------------------------------------------------------------------------------------------------

    def swatch(self, i):
        w = self.width() / self.COLS
        return QRectF((i % self.COLS) * w + 1, (i // self.COLS) * (self.SW + 2) + 1, w - 2, self.SW)

    def paintEvent(self, _):
        p = QPainter(self)
        for i in range(self.count()):
            r = self.swatch(i)
            p.fillRect(r, QColor(*PAL[self.colour(i)]))
            ink = ink_on(self.colour(i))
            if self.note(i):
                p.setPen(ink)
                p.drawText(r.adjusted(3, 0, 0, 0), Qt.AlignLeft | Qt.AlignBottom, self.note(i))
            for label in self.marks(i):
                p.setPen(QPen(ink, 2))
                p.drawRect(r.adjusted(1, 1, -1, -1))
                p.drawText(r.adjusted(0, 0, -3, 0), Qt.AlignRight | Qt.AlignTop, label)

    def mousePressEvent(self, e):
        for i in range(self.count()):
            if self.swatch(i).contains(e.position()):
                self.clicked(i, e.button() == Qt.RightButton)
                self.update()
                self.changed.emit()


# -------------------------------------------------------------------------------------------------------------
# sheet
# -------------------------------------------------------------------------------------------------------------

class SheetView(QWidget):
    """A grid of slots, cell_w x cell_h C64 pixels each, with a rectangular selection.

    The window supplies the content: sheet_rgb() is (slots, cell_h, cell_w, 3) or None, slot_shaded(slot) says which
    slots are empty, slot_name(slot) names them, move_slots(src, dst) moves them and sheet_menu(menu) fills the menu.
    """
    selectionChanged = Signal()
    Z = 2

    def __init__(self, win, cols, rows, cell_w, cell_h):
        super().__init__()
        self.win = win
        self.cols, self.rows, self.cell_w, self.cell_h = cols, rows, cell_w, cell_h
        self.sel = (0, 0, 0, 0)          # r0, c0, r1, c1 inclusive, in slots
        self.anchor = None
        self.moving = None               # (grab row, grab col, current row, current col) while Ctrl-dragging
        self.image = None
        self.setFixedSize(cols * cell_w * self.Z, rows * cell_h * self.Z)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.context_menu)

    # --- geometry ------------------------------------------------------------------------------------------

    def cell_at(self, pos):
        c = int(pos.x() // (self.cell_w * self.Z))
        r = int(pos.y() // (self.cell_h * self.Z))
        return min(max(r, 0), self.rows - 1), min(max(c, 0), self.cols - 1)

    def rect_of(self, r0, c0, r1, c1):
        tw, th = self.cell_w * self.Z, self.cell_h * self.Z
        return QRectF(c0 * tw, r0 * th, (c1 - c0 + 1) * tw, (r1 - r0 + 1) * th)

    def slots(self, sel=None):
        r0, c0, r1, c1 = sel or self.sel
        return [[r * self.cols + c for c in range(c0, c1 + 1)] for r in range(r0, r1 + 1)]

    def selected(self):
        """The selected slots in reading order."""
        return [s for row in self.slots() for s in row]

    def first(self):
        return self.sel[0] * self.cols + self.sel[1]

    def paste_pairs(self, rows):
        """(slot, item) for a rectangle of items pasted at the selection, cut off at the sheet's edge."""
        r0, c0, _, _ = self.sel
        return [((r0 + i) * self.cols + c0 + j, item) for i, row in enumerate(rows) for j, item in enumerate(row)
                if r0 + i < self.rows and c0 + j < self.cols]

    def select(self, r0, c0, r1, c1):
        self.sel = (min(r0, r1), min(c0, c1), max(r0, r1), max(c0, c1))
        self.update()
        self.selectionChanged.emit()

    # --- drawing -------------------------------------------------------------------------------------------

    def refresh(self):
        rgb = self.win.sheet_rgb()
        if rgb is None:
            self.image = None
        else:
            t = rgb.reshape(self.rows, self.cols, self.cell_h, self.cell_w, 3)
            self.image = qimage(t.transpose(0, 2, 1, 3, 4).reshape(self.rows * self.cell_h, self.cols * self.cell_w, 3))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), PANE)
        if self.image is None:
            return
        p.drawImage(QRectF(self.rect()), self.image)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        for s in range(self.rows * self.cols):
            r, c = divmod(s, self.cols)
            box = self.rect_of(r, c, r, c)
            if self.win.slot_shaded(s):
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
        return (min(max(dr, -r0), self.rows - 1 - r1), min(max(dc, -c0), self.cols - 1 - c1))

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
        if self.image is not None:
            slot = r * self.cols + c
            self.win.status(f"slot {slot}  {self.win.slot_name(slot)}", 0)

    def mouseReleaseEvent(self, e):
        if self.moving:
            gr, gc, cr, cc = self.moving
            self.moving = None
            dr, dc = self.clamp_shift(cr - gr, cc - gc)
            if self.image is not None and (dr or dc):
                r0, c0, r1, c1 = self.sel
                target = (r0 + dr, c0 + dc, r1 + dr, c1 + dc)
                self.win.move_slots(self.selected(), [s for row in self.slots(target) for s in row])
                self.select(*target)
            self.update()
        self.anchor = None

    def context_menu(self, pos):
        m = QMenu(self)
        self.win.sheet_menu(m)
        m.exec(self.mapToGlobal(pos))


# -------------------------------------------------------------------------------------------------------------
# pixel editor
# -------------------------------------------------------------------------------------------------------------

class PixelEditor(QWidget):
    """The sheet's selection, edited as one picture: cell_cols x cell_rows pixels a slot, pixel_w C64 pixels wide each.

    Left paints the primary ink and right the secondary, Ctrl picks and Shift flood fills.
    What an ink is and what painting one does is the subclass's.
    """
    ATTRS = ()                           # the attributes of document() a stroke can change, for undo

    def __init__(self, win, cell_cols, cell_rows, pixel_w):
        super().__init__()
        self.win = win
        self.cell_cols, self.cell_rows, self.pixel_w = cell_cols, cell_rows, pixel_w
        self.before = None
        self.setMinimumSize(300, 220)
        self.setMouseTracking(True)

    # --- hooks ---------------------------------------------------------------------------------------------

    def document(self):
        """The object being edited, or None."""
        raise NotImplementedError

    def pick(self, y, x, right):
        raise NotImplementedError

    def paint(self, y, x, right):
        raise NotImplementedError

    def flood(self, y, x, right):
        raise NotImplementedError

    def hover(self, y, x):
        """The mouse is over canvas pixel (y, x)."""

    # --- geometry: the selection is edited as one picture ---------------------------------------------------

    def block(self):
        r0, c0, r1, c1 = self.win.sheet.sel
        return r0, c0, r1 - r0 + 1, c1 - c0 + 1

    def size_px(self):
        """The canvas in its own pixels: (rows, columns)."""
        _, _, h, w = self.block()
        return h * self.cell_rows, w * self.cell_cols

    def scale(self):
        """Screen pixels per C64 pixel, and the canvas' top left corner."""
        rows, cols = self.size_px()
        width = cols * self.pixel_w
        s = max(2, int(min(self.width() / width, self.height() / rows)))
        return s, (self.width() - width * s) / 2, (self.height() - rows * s) / 2

    def pixel_at(self, pos):
        s, ox, oy = self.scale()
        rows, cols = self.size_px()
        x, y = int((pos.x() - ox) // (self.pixel_w * s)), int((pos.y() - oy) // s)
        return (y, x) if 0 <= x < cols and 0 <= y < rows else None

    def locate(self, y, x):
        """Canvas pixel -> (slot, row within the slot, column within the slot)."""
        r0, c0, _, _ = self.block()
        slot = (r0 + y // self.cell_rows) * self.win.sheet.cols + c0 + x // self.cell_cols
        return slot, y % self.cell_rows, x % self.cell_cols

    def join(self, cells):
        """The selected slots of a (slots, rows, columns, ...) array as one picture."""
        return np.concatenate([np.concatenate([cells[s] for s in row], axis=1) for row in self.win.sheet.slots()])

    # --- drawing -------------------------------------------------------------------------------------------

    def draw_canvas(self, p, rgb):
        """Draw a picture with one array element per C64 pixel."""
        s, ox, oy = self.scale()
        h, w = rgb.shape[:2]
        p.drawImage(QRectF(ox, oy, w * s, h * s), qimage(rgb))

    def draw_grid(self, p, step_x, step_y, colour):
        s, ox, oy = self.scale()
        rows, cols = self.size_px()
        sx = self.pixel_w * s
        p.setPen(QPen(colour, 1))
        for x in range(0, cols + 1, step_x):
            p.drawLine(QPointF(ox + x * sx, oy), QPointF(ox + x * sx, oy + rows * s))
        for y in range(0, rows + 1, step_y):
            p.drawLine(QPointF(ox, oy + y * s), QPointF(ox + cols * sx, oy + y * s))

    # --- editing -------------------------------------------------------------------------------------------

    def snapshot(self):
        doc = self.document()
        return [(doc, attr, getattr(doc, attr).copy()) for attr in self.ATTRS]

    def commit(self, text):
        """Turn whatever changed since the button went down into one undo step."""
        changes = [(doc, attr, old, getattr(doc, attr).copy()) for doc, attr, old in self.before or []
                   if (old != getattr(doc, attr)).any()]
        self.before = None
        if changes:
            self.win.push(text, changes)

    def mousePressEvent(self, e):
        hit = self.pixel_at(e.position())
        if hit is None or self.document() is None:
            return
        right = e.button() == Qt.RightButton
        if e.modifiers() & Qt.ControlModifier:
            self.pick(*hit, right)
            return
        if self.before is None:          # a second button going down mid-stroke belongs to the same step
            self.before = self.snapshot()
        if e.modifiers() & Qt.ShiftModifier:
            self.flood(*hit, right)
            self.commit("flood fill")
        else:
            self.paint(*hit, right)

    def mouseMoveEvent(self, e):
        hit = self.pixel_at(e.position())
        if hit is None or self.document() is None:
            return
        self.hover(*hit)
        if self.before is not None and e.buttons() & (Qt.LeftButton | Qt.RightButton):
            self.paint(*hit, bool(e.buttons() & Qt.RightButton))

    def mouseReleaseEvent(self, e):
        self.commit("paint")


# -------------------------------------------------------------------------------------------------------------
# main window
# -------------------------------------------------------------------------------------------------------------

class DocumentList(QListWidget):
    """The documents to choose from, by name."""
    picked = Signal(str)

    def __init__(self):
        super().__init__()
        self.currentItemChanged.connect(lambda item, _: item and self.picked.emit(item.data(Qt.UserRole)))

    def fill(self, labels, select=None):
        """Show {name: label} and pick `select`, or else the first."""
        self.blockSignals(True)
        self.clear()
        names = sorted(labels)
        for n in names:
            item = QListWidgetItem(labels[n])
            item.setData(Qt.UserRole, n)
            self.addItem(item)
        self.blockSignals(False)
        if names:
            self.setCurrentRow(names.index(select) if select in names else 0)


class EditorWindow(QMainWindow):
    """Undo stack, docks, menus and the save question.  self.project has a save() that writes everything."""
    TITLE = "Rasterfahndung"    # each editor sets its own

    def __init__(self, project):
        super().__init__()
        self.project = project
        self.undo = QUndoStack(self)
        self.undo.cleanChanged.connect(self.update_title)

    # --- hooks ---------------------------------------------------------------------------------------------

    def document_name(self):
        raise NotImplementedError

    def refresh(self, *_):
        raise NotImplementedError

    # --- building ------------------------------------------------------------------------------------------

    def dock(self, title, widget, where):
        d = QDockWidget(title, self)
        d.setObjectName(title)
        d.setWidget(widget)
        self.addDockWidget(where, d)
        return d

    def act(self, menu, text, slot, key=None):
        a = QAction(text, self)
        if key:
            a.setShortcut(QKeySequence(key))
        if slot:
            a.triggered.connect(slot)
        menu.addAction(a)
        return a

    def toggle(self, menu, text, key, checked):
        """A checkable action that redraws everything when it changes."""
        a = self.act(menu, text, None, key)
        a.setCheckable(True)
        a.setChecked(checked)
        a.toggled.connect(lambda _: self.refresh())
        return a

    def file_menu(self, export_text):
        m = self.menuBar().addMenu("&File")
        self.act(m, "&Save all", self.save, QKeySequence.Save)
        self.act(m, export_text, self.export, "Ctrl+E")
        m.addSeparator()
        self.act(m, "&Quit", self.close, QKeySequence.Quit)
        return m

    def edit_menu(self):
        m = self.menuBar().addMenu("&Edit")
        for a, key in ((self.undo.createUndoAction(self, "&Undo"), QKeySequence.Undo),
                       (self.undo.createRedoAction(self, "&Redo"), QKeySequence.Redo)):
            a.setShortcut(QKeySequence(key))
            m.addAction(a)
        m.addSeparator()
        return m

    # --- state ---------------------------------------------------------------------------------------------

    def status(self, text, timeout=6000):
        self.statusBar().showMessage(text, timeout)

    def update_title(self, *_):
        self.setWindowTitle(f"{self.TITLE} — {self.document_name()}{'' if self.undo.isClean() else ' *'}")

    def push(self, text, changes):
        self.undo.push(Snapshot(text, changes, self.refresh))

    # --- dialogs -------------------------------------------------------------------------------------------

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

    def ask_slot_name(self, title, slot, names):
        """The names with `slot` renamed to what the user typed -- an empty name removes it -- or None."""
        text, ok = QInputDialog.getText(self, title, f"Name of slot {slot}:", QLineEdit.Normal, names.get(slot, ""))
        if not ok:
            return None
        names = dict(names)
        names.pop(slot, None)
        if text.strip():
            names[slot] = text.strip()
        return names

    def save(self):
        self.project.save()
        self.undo.setClean()
        self.status("saved")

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


def run(window, project):
    """Load the project and show the window; both are classes."""
    app = QApplication(sys.argv)
    try:
        win = window(project())
    except FormatError as e:
        QMessageBox.critical(None, window.TITLE, str(e))
        return 1
    win.show()
    return app.exec()
