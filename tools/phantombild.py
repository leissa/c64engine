#!/usr/bin/env python3
"""Phantombild, "police composite sketch": the sprite editor.

It edits the engine's world sprites: a multicolour sprite with a hires overlay in front of it, drawn as one picture.

  tools/phantombild.py

The sets it loads and saves are assets/sprites/<name>.sprites, described in tools/c64sprite.py.
Export (Ctrl+E) writes the current set to spr/<name>.raw, which is what the build reads.

There is no layer to switch to: an ink belongs to one of the two halves, and painting with it touches only that half.

  - clear, %01, %10 and %11 paint the multicolour half, whose pixels are two C64 pixels wide.
    %01 and %11 are the same two colours for every sprite on screen, %10 is the sprite's own.
  - the overlay's clear and its one colour paint the hires half in front of it, at full resolution.

The two halves never constrain each other, so nothing is ever refused.

Inks:        left picks the primary ink, right the secondary; keys 1-6 pick the primary.
             The two are always of the same half, so right erases until another secondary is picked.
Colours:     left recolours the primary ink, right the secondary.  An own colour changes in every selected sprite, a
             shared one in the whole set, and a clear ink has the backdrop, which is only how the editor shows it.
Sprite:      left paints the primary ink, right the secondary, Ctrl+click picks, Shift+click flood fills.
             View > Multicolour half (M) and Overlay (O) hide one half to work on the other.
Sprites:     drag selects a rectangle, which is edited as one picture; Ctrl+drag moves it.
             Ctrl+C / Ctrl+V copy and paste, colours included.  Right click for rename and clear.
             A slot's number is its place in the export: slot n is SPRITE_FRAMES_BASE + 2n in SPRITE_FRAME.
Transform:   flips, shifts and rotates every selected sprite on its own.
             A sprite is 24x21, so a quarter turn cuts off what lies outside the middle 21 columns.
             Rotate by angle (R) shows the result while the angle is being set; turn the original once rather than
             the result again, because every odd angle costs detail, most of all in the multicolour half.
Animation:   plays the selected sprites in order; Space pauses, comma and full stop step.
             Type the slots to play, such as 0 1 2 1, or switch Follow selection off, and the animation stays while
             single frames are selected and drawn.
             + names what is playing and keeps it in the set; from then on the fields edit that animation.
             Moving sprites on the sheet renumbers every animation.  The export does not carry them.
"""
import os
import sys

import numpy as np
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QSlider, QSpinBox, QToolButton, QVBoxLayout, QWidget)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import c64area as ca
import c64gfx as gfx
import c64sprite as cs
import editorkit as kit
from editorkit import PAL

# The inks, as (half, value): the half is the attribute of SpriteSet the value is painted into.
INKS = [("mc", 0), ("mc", 1), ("mc", 2), ("mc", 3), ("hi", 0), ("hi", 1)]
INK_NAMES = ["clear", "%01 shared", "%10 own", "%11 shared", "clear", "overlay"]
INK_TITLES = ["multicolour clear", "%01", "%10", "%11", "overlay clear", "overlay"]
CLEAR = {"mc": 0, "hi": 4}


class Project:
    def __init__(self):
        self.sets = {n: cs.load(n) for n in ca.list_names(cs.SPRITE_DIR, ".sprites")}

    def save(self):
        for s in self.sets.values():
            s.save()


# -------------------------------------------------------------------------------------------------------------
# inks and colours
# -------------------------------------------------------------------------------------------------------------

class InkBar(kit.SwatchBar):
    """The multicolour half's four inks over the overlay's two, in the colours of the first selected sprite."""
    COLS = 4

    def __init__(self, win):
        super().__init__(win)
        self.primary, self.secondary = 5, 4
        self.setToolTip("left: primary ink, right: secondary.  Top row: the multicolour half, below: the overlay.")

    def count(self):
        return len(INKS)

    def colour(self, i):
        return self.win.ink_colour(i)

    def note(self, i):
        return INK_NAMES[i]

    def marks(self, i):
        return "P" * (i == self.primary) + "S" * (i == self.secondary)

    def clicked(self, i, right):
        # Both inks stay in one half: a stroke that erased the other one would be a surprise.
        half = INKS[i][0]
        if right:
            self.secondary = i
            if INKS[self.primary][0] != half:
                self.primary = i + 1 if i == CLEAR[half] else i
        else:
            self.primary = i
            if INKS[self.secondary][0] != half:
                self.secondary = CLEAR[half]
        self.win.status(f"{'secondary' if right else 'primary'}: {INK_TITLES[i]}, "
                        f"{gfx.COLOR_NAMES[self.colour(i)]}")

    def choose(self, i):
        self.clicked(i, False)
        self.update()
        self.changed.emit()

    def ink(self, right):
        return self.secondary if right else self.primary


class ColourBar(kit.SwatchBar):
    """The sixteen colours; clicking one gives it to an ink."""

    def __init__(self, win):
        super().__init__(win)
        self.setToolTip("left: recolour the primary ink, right: the secondary.  A clear ink's colour is the backdrop.")

    def marks(self, i):
        inks = self.win.inks
        return "P" * (i == inks.colour(inks.primary)) + "S" * (i == inks.colour(inks.secondary))

    def clicked(self, i, right):
        self.win.recolour(self.win.inks.ink(right), i)


# -------------------------------------------------------------------------------------------------------------
# sprite editor
# -------------------------------------------------------------------------------------------------------------

class SpriteEditor(kit.PixelEditor):
    ATTRS = ("mc", "hi")

    def __init__(self, win):
        super().__init__(win, cs.HI_WIDTH, cs.HEIGHT, 1)

    def document(self):
        return self.win.sprites

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), kit.PANE)
        if self.document() is None:
            return
        shown = self.document().composite(self.win.backdrop, self.win.act_mc.isChecked(), self.win.act_hi.isChecked())
        self.draw_canvas(p, PAL[self.join(shown)])
        if self.win.act_grid.isChecked():
            if self.scale()[0] >= 6:
                # The grid of the half being painted.
                wide = 2 if INKS[self.win.inks.primary][0] == "mc" else 1
                self.draw_grid(p, wide, 1, QColor(0, 0, 0, 45))
            self.draw_grid(p, 8, cs.HEIGHT, QColor(255, 255, 255, 60))
        self.draw_grid(p, cs.HI_WIDTH, cs.HEIGHT, QColor(255, 255, 255, 150))

    # --- editing -------------------------------------------------------------------------------------------

    def put(self, pixels, right):
        """Paint canvas pixels with an ink, in the half it belongs to; the other half is left alone."""
        half, value = INKS[self.win.inks.ink(right)]
        doc = self.document()
        cells = getattr(doc, half).copy()
        for y, x in pixels:
            slot, ly, lx = self.locate(y, x)
            cells[slot, ly, lx // 2 if half == "mc" else lx] = value
        if (cells != getattr(doc, half)).any():
            setattr(doc, half, cells)
            self.win.refresh()

    def paint(self, y, x, right):
        self.put([(y, x)], right)

    def flood(self, y, x, right):
        half = INKS[self.win.inks.ink(right)][0]
        wide = 2 if half == "mc" else 1
        found = kit.region(self.join(getattr(self.document(), half)), y, x // wide)
        self.put([(cy, cx * wide) for cy, cx in found], right)

    def ink_at(self, y, x):
        """The ink that is visible at a canvas pixel, going by the halves that are shown."""
        slot, ly, lx = self.locate(y, x)
        doc = self.document()
        if self.win.act_hi.isChecked() and (doc.hi[slot, ly, lx] or not self.win.act_mc.isChecked()):
            return INKS.index(("hi", int(doc.hi[slot, ly, lx])))
        return INKS.index(("mc", int(doc.mc[slot, ly, lx // 2])))

    def pick(self, y, x, right):
        self.win.inks.clicked(self.ink_at(y, x), right)
        self.win.inks.update()
        self.win.inks.changed.emit()

    def hover(self, y, x):
        slot, ly, lx = self.locate(y, x)
        doc = self.document()
        under = INKS.index(("mc", int(doc.mc[slot, ly, lx // 2])))
        text = f"slot {slot} {doc.names.get(slot, '')}  ({lx},{ly})  multicolour: "
        text += f"{INK_TITLES[under]} {gfx.COLOR_NAMES[self.win.ink_colour(under, slot)]}" if under else "clear"
        text += f"  overlay: {gfx.COLOR_NAMES[doc.colors[slot, 1]] if doc.hi[slot, ly, lx] else 'clear'}"
        self.win.status(text, 0)


# -------------------------------------------------------------------------------------------------------------
# animation
# -------------------------------------------------------------------------------------------------------------

def parse_frames(text):
    """The slots in a list like "0 1 2 1" or "0-3, 2"; a range may run backwards.  None if it is not one."""
    out = []
    for word in text.replace(",", " ").split():
        ends = word.split("-")
        if len(ends) > 2 or not all(e.isdecimal() and int(e) < cs.SLOTS for e in ends):
            return None
        a, b = int(ends[0]), int(ends[-1])
        out += range(a, b + 1) if a <= b else range(a, b - 1, -1)
    return out or None


class Screen(QWidget):
    """One sprite, as large as fits."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.slot = 0
        self.setMinimumSize(cs.HI_WIDTH * 6, cs.HEIGHT * 6)

    def show_slot(self, slot):
        self.slot = slot
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(*PAL[self.win.backdrop]))
        rgb = self.win.sheet_rgb()
        if rgb is None:
            return
        s = max(1, min(self.width() // cs.HI_WIDTH, self.height() // cs.HEIGHT))
        w, h = cs.HI_WIDTH * s, cs.HEIGHT * s
        p.drawImage(QRectF((self.width() - w) // 2, (self.height() - h) // 2, w, h), kit.qimage(rgb[self.slot]))


class Animation(QWidget):
    """Plays a list of slots at a rate counted in PAL frames.

    The list follows the sheet's selection until it is typed in or Follow is switched off, so that one frame can be
    selected and drawn while the whole animation keeps playing.

    `current` names one of the set's animations, or is None for a list that is only being tried out.
    A named one lives in the set: the fields write to it as undo steps, and refresh() reads it back.
    """
    UNNAMED = "(not named)"

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.frames = [0]
        self.step = 0
        self.current = None
        self.pending = False                    # typed in the slot list, not yet written to the set

        self.screen = Screen(win)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.advance(1))
        self.play = self.button("", "Play or pause (Space)", self.toggle_play)
        self.where = QLabel()
        self.choice = QComboBox()
        self.choice.setToolTip("The set's animations")
        self.choice.setFocusPolicy(Qt.NoFocus)
        self.choice.activated.connect(lambda i: self.choose(self.choice.itemData(i)))
        self.rate = QSpinBox()
        self.rate.setRange(1, cs.RATE_MAX)
        self.rate.setValue(8)
        self.rate.setPrefix("every ")
        self.rate.setSuffix(" frames")
        self.rate.setToolTip("How long each sprite stays, in PAL frames of 1/50 s")
        self.rate.setFocusPolicy(Qt.ClickFocus)
        self.rate.setKeyboardTracking(False)    # a typed number counts once it is complete
        self.rate.valueChanged.connect(self.rate_changed)
        self.bounce = QCheckBox("Ping-pong")
        self.bounce.setToolTip("Play forwards, then backwards")
        self.bounce.setFocusPolicy(Qt.NoFocus)
        self.bounce.toggled.connect(self.bounce_changed)
        self.follow = QCheckBox("Follow selection")
        self.follow.setToolTip("Off: keep playing these frames whatever is selected")
        self.follow.setFocusPolicy(Qt.NoFocus)
        self.follow.setChecked(True)
        self.follow.toggled.connect(self.follow_changed)
        self.list = QLineEdit()
        self.list.setToolTip("The slots to play, in order: 0 1 2 1, or 0-3")
        self.list.setFocusPolicy(Qt.ClickFocus)
        self.list.textEdited.connect(self.typed)
        self.list.returnPressed.connect(win.focus_canvas)
        self.list.editingFinished.connect(self.finish)

        lay = QVBoxLayout(self)
        lay.addWidget(self.screen, 1)
        for widgets in ((self.choice, self.button("+", "Name this animation and keep it in the set", self.add),
                         self.button("−", "Delete this animation", self.delete)),
                        (self.button("⏮", "Previous frame (,)", lambda: self.single_step(-1)), self.play,
                         self.button("⏭", "Next frame (.)", lambda: self.single_step(1)), self.where),
                        (self.rate, self.bounce), (QLabel("Slots"), self.list), (self.follow,)):
            row = QHBoxLayout()
            for w in widgets:
                row.addWidget(w, 1 if w in (self.list, self.where, self.choice) else 0)
            lay.addLayout(row)
        self.set_playing(True)
        self.show_names()
        self.show_frames()

    def button(self, text, tip, slot):
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(lambda _=False: slot())
        return b

    # --- the frames ----------------------------------------------------------------------------------------

    def sequence(self):
        """The slots in playing order, once round."""
        return self.frames + self.frames[-2:0:-1] if self.bounce.isChecked() else self.frames

    def follow_changed(self, on):
        if on:
            self.current = None                 # the selection must not overwrite a named animation
            self.show_names()
            self.selection_changed()

    def selection_changed(self):
        if self.follow.isChecked():
            self.frames = self.win.sheet.selected()
            self.show_frames()
            self.restart()

    def typed(self, text):
        frames = parse_frames(text)
        self.list.setStyleSheet("" if frames else "color: #d03030")
        self.pending = True
        if frames:
            self.follow.setChecked(False)
            self.frames = frames
            self.restart()

    def finish(self):
        """Take what is still being typed in the fields."""
        self.rate.interpretText()
        if self.pending:
            self.pending = False
            self.store("animation slots")
        self.show_frames()

    def show_frames(self):
        """Write the list out, which also drops anything typed that is not one."""
        self.list.setStyleSheet("")
        self.list.setText(" ".join(map(str, self.frames)))

    def refresh(self):
        """The sprites changed, or an undo put other frames in the list."""
        if self.current not in self.stored():
            self.current = None
        self.show_names()
        if not self.pending:
            if self.current is not None:
                self.load(self.stored()[self.current])
            self.show_frames()
        self.advance(0)

    # --- named animations ----------------------------------------------------------------------------------

    def stored(self):
        return self.win.sprites.animations if self.win.sprites else {}

    def show_names(self):
        self.choice.clear()                     # only activated is connected, which filling it does not emit
        self.choice.addItem(self.UNNAMED, None)
        for name in self.stored():
            self.choice.addItem(name, name)
        self.choice.setCurrentIndex(self.choice.findData(self.current) if self.current is not None else 0)

    def load(self, animation):
        """Put an animation into the fields without that counting as an edit."""
        self.frames = list(animation["frames"])
        for widget, put, value in ((self.rate, self.rate.setValue, animation["rate"]),
                                   (self.bounce, self.bounce.setChecked, animation["pingpong"]),
                                   (self.follow, self.follow.setChecked, False)):
            widget.blockSignals(True)
            put(value)
            widget.blockSignals(False)
        self.set_interval()

    def value(self):
        return {"frames": list(self.frames), "rate": self.rate.value(), "pingpong": self.bounce.isChecked()}

    def store(self, text):
        """Write the fields to the current animation, if it is a named one."""
        if self.current is not None:
            self.win.change(text, animations={**self.stored(), self.current: self.value()})

    def choose(self, name):
        self.finish()
        self.current = name
        if name is None:
            self.follow.setChecked(True)
        self.step = 0
        self.refresh()

    def set_opened(self):
        """Another set: start with its first animation, or with the selection if it has none."""
        self.pending = False
        self.choose(next(iter(self.stored()), None))

    def add(self):
        if self.win.sprites is None:
            return
        self.finish()
        name = self.win.ask_name("Name animation", self.stored())
        if name:
            self.current = name
            self.store("new animation")

    def rename(self):
        if self.current is None:
            self.win.status("this animation has no name yet; + gives it one")
            return
        self.finish()
        name = self.win.ask_name(f"Rename animation {self.current}", self.stored())
        if name:
            old, self.current = self.current, name
            self.win.change("rename animation", animations={name if n == old else n: a
                                                            for n, a in self.stored().items()})

    def delete(self):
        if self.current is None:
            return
        self.finish()
        old, self.current = self.current, None
        self.win.change("delete animation", animations={n: a for n, a in self.stored().items() if n != old})
        self.win.status(f"deleted animation {old}; undo brings it back")

    # --- playing -------------------------------------------------------------------------------------------

    def advance(self, by):
        sequence = self.sequence()
        self.step = (self.step + by) % len(sequence)
        self.screen.show_slot(sequence[self.step])
        self.where.setText(f"{self.step + 1}/{len(sequence)}, slot {sequence[self.step]}")

    def restart(self, *_):
        self.step = 0
        self.advance(0)

    def set_interval(self):
        if self.timer.interval() != self.rate.value() * 20:     # setting it restarts the timer, even to the same
            self.timer.setInterval(self.rate.value() * 20)

    def rate_changed(self, _):
        self.set_interval()
        self.store("animation speed")

    def bounce_changed(self, _):
        self.restart()
        self.store("animation ping-pong")

    def set_playing(self, on):
        if on:
            self.timer.start(self.rate.value() * 20)
        else:
            self.timer.stop()
        self.play.setText("⏸" if on else "▶")

    def toggle_play(self):
        self.set_playing(not self.timer.isActive())

    def single_step(self, by):
        self.set_playing(False)
        self.advance(by)


# -------------------------------------------------------------------------------------------------------------
# rotation
# -------------------------------------------------------------------------------------------------------------

class AngleDialog(QDialog):
    """Asks for an angle; angleChanged fires while it is being set, for a live view."""
    angleChanged = Signal(int)

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Rotate")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(-180, 180)
        self.slider.setPageStep(15)
        self.slider.setTickInterval(45)
        self.slider.setTickPosition(QSlider.TicksBelow)
        self.slider.setMinimumWidth(361)
        self.spin = QSpinBox()
        self.spin.setRange(-180, 180)
        self.spin.setSuffix("°")
        self.slider.valueChanged.connect(self.spin.setValue)
        self.spin.valueChanged.connect(self.slider.setValue)
        self.spin.valueChanged.connect(self.angleChanged)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(self.slider, 1)
        row.addWidget(self.spin)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Clockwise, each selected sprite about its own centre:"))
        lay.addLayout(row)
        lay.addWidget(buttons)
        self.spin.setFocus()
        self.spin.selectAll()


# -------------------------------------------------------------------------------------------------------------
# main window
# -------------------------------------------------------------------------------------------------------------

class Window(kit.EditorWindow):
    TITLE = "Phantombild"

    def __init__(self, project):
        super().__init__(project)
        self.sprites = None
        self.clipboard = None
        background = ca.engine_color("AREA_BACKGROUND")
        self.backdrop = background if background is not None else 0      # what most of the area looks like

        self.make_actions()
        self.sheet = kit.SheetView(self, cs.SHEET_COLS, cs.SHEET_ROWS, cs.HI_WIDTH, cs.HEIGHT)
        self.inks = InkBar(self)
        self.colours = ColourBar(self)
        self.editor = SpriteEditor(self)
        self.animation = Animation(self)
        self.setCentralWidget(self.editor)
        for w in (self.editor, self.sheet):
            w.setFocusPolicy(Qt.ClickFocus)     # takes the keyboard back from the animation's fields

        self.set_list = kit.DocumentList()
        self.set_list.picked.connect(self.set_selected)
        self.dock("Sprite sets", self.set_list, Qt.LeftDockWidgetArea)
        self.dock("Animation", self.animation, Qt.LeftDockWidgetArea)
        self.sheet_dock = self.dock("Sprites", self.sheet, Qt.RightDockWidgetArea)
        bars = QWidget()
        lay = QVBoxLayout(bars)
        lay.addWidget(self.inks)
        lay.addWidget(self.colours)
        lay.addStretch(1)
        self.dock("Inks and colours", bars, Qt.RightDockWidgetArea)

        self.sheet.selectionChanged.connect(self.editor.update)
        self.sheet.selectionChanged.connect(self.update_bars)
        self.sheet.selectionChanged.connect(self.animation.selection_changed)
        self.inks.changed.connect(self.colours.update)
        self.inks.changed.connect(self.editor.update)

        self.fill_set_list()
        self.resize(1400, 900)
        self.update_title()

    def make_actions(self):
        mb, act = self.menuBar(), self.act
        self.file_menu("&Export set to spr/")

        e = self.edit_menu()
        act(e, "&Copy sprites", self.copy_sprites, QKeySequence.Copy)
        act(e, "&Paste sprites", self.paste_sprites, QKeySequence.Paste)
        act(e, "C&lear sprites", self.clear_sprites, QKeySequence.Delete)
        act(e, "Re&name sprite…", self.rename_sprite, "F2")

        s = mb.addMenu("&Set")
        act(s, "&New set…", self.new_set, QKeySequence.New)
        act(s, "&Import .spd or raw frames…", self.import_set)

        t = mb.addMenu("&Transform")
        act(t, "Flip &horizontally", lambda: self.transform("flip", lambda a, wide: a[:, :, ::-1]), "H")
        act(t, "Flip &vertically", lambda: self.transform("flip", lambda a, wide: a[:, ::-1]), "V")
        t.addSeparator()
        act(t, "Rotate 90° &clockwise", lambda: self.rotate(90), "]")
        act(t, "Rotate 90° c&ounterclockwise", lambda: self.rotate(-90), "[")
        act(t, "Rotate &180°", lambda: self.rotate(180))
        act(t, "&Rotate by angle…", self.rotate_by_angle, "R")
        t.addSeparator()
        # Sideways by a multicolour pixel, so both halves can follow.  What leaves on one side comes back on the other.
        for text, key, dy, dx in (("&Left", "Ctrl+Left", 0, -2), ("&Right", "Ctrl+Right", 0, 2),
                                  ("&Up", "Ctrl+Up", -1, 0), ("&Down", "Ctrl+Down", 1, 0)):
            act(t, f"Shift {text}", lambda _=False, dy=dy, dx=dx: self.transform(
                "shift", lambda a, wide: np.roll(a, (dy, dx // wide), axis=(1, 2))), key)

        i = mb.addMenu("&Ink")
        for n, title in enumerate(INK_TITLES):
            act(i, title[0].upper() + title[1:], lambda _=False, n=n: self.inks.choose(n), str(n + 1))

        n = mb.addMenu("&Animation")
        act(n, "&Play or pause", lambda: self.animation.toggle_play(), "Space")
        act(n, "P&revious frame", lambda: self.animation.single_step(-1), ",")
        act(n, "&Next frame", lambda: self.animation.single_step(1), ".")
        act(n, "Play the &selection", self.play_selection, "A")
        n.addSeparator()
        act(n, "N&ame animation…", lambda: self.animation.add(), "Ctrl+Shift+N")
        act(n, "Rena&me animation…", lambda: self.animation.rename())
        act(n, "&Delete animation", lambda: self.animation.delete())

        v = mb.addMenu("&View")
        self.act_mc = self.toggle(v, "&Multicolour half", "M", True)
        self.act_hi = self.toggle(v, "&Overlay", "O", True)
        self.act_grid = self.toggle(v, "Pixel &grid", "G", True)

    # --- state ---------------------------------------------------------------------------------------------

    def document_name(self):
        return self.sprites.name if self.sprites else "no sprite set"

    def fill_set_list(self, select=None):
        self.set_list.fill({n: n for n in self.project.sets}, select)

    def set_selected(self, name):
        self.animation.finish()         # into the set it belongs to
        self.sprites = self.project.sets[name]
        self.sheet_dock.setWindowTitle(f"Sprites — {name}")
        self.update_title()
        self.refresh()
        self.animation.set_opened()

    def save(self):
        self.animation.finish()
        super().save()

    def closeEvent(self, e):
        self.animation.finish()
        super().closeEvent(e)

    def refresh(self, *_):
        self.sheet.refresh()
        self.editor.update()
        self.animation.refresh()
        self.update_bars()

    def focus_canvas(self):
        self.editor.setFocus()

    def play_selection(self):
        """Play what is selected now and keep it, so that the selection is free for drawing."""
        self.animation.follow.setChecked(True)
        self.animation.follow.setChecked(False)
        self.animation.set_playing(True)

    def update_bars(self):
        self.inks.update()
        self.colours.update()

    # --- what the sheet shows ------------------------------------------------------------------------------

    def sheet_rgb(self):
        return PAL[self.sprites.composite(self.backdrop)] if self.sprites else None

    def slot_shaded(self, slot):
        return not self.sprites.used(slot) and slot not in self.sprites.names

    def slot_name(self, slot):
        return self.sprites.names.get(slot, "")

    def sheet_menu(self, m):
        m.addAction("Rename sprite…", self.rename_sprite)
        m.addAction("Clear selection", self.clear_sprites)
        m.addSeparator()
        m.addAction("Copy", self.copy_sprites)
        m.addAction("Paste", self.paste_sprites)

    # --- colours -------------------------------------------------------------------------------------------

    def ink_colour(self, i, slot=None):
        """The colour ink i has in a slot, by default the first selected one."""
        s = self.sprites
        half, value = INKS[i]
        if s is None or value == 0:
            return self.backdrop
        if half == "mc" and value != 2:
            return int(s.shared[value // 2])
        return int(s.colors[self.sheet.first() if slot is None else slot, 0 if half == "mc" else 1])

    def recolour(self, i, colour):
        half, value = INKS[i]
        if value == 0:
            self.backdrop = colour
            self.refresh()
            self.status(f"backdrop: {gfx.COLOR_NAMES[colour]}")
            return
        s = self.sprites
        if s is None:
            return
        if half == "mc" and value != 2:
            attr, after = "shared", s.shared.copy()
            after[value // 2] = colour
            whose = "every sprite of the set"
        else:
            attr, after = "colors", s.colors.copy()
            slots = self.sheet.selected()
            after[slots, 0 if half == "mc" else 1] = colour
            whose = f"{len(slots)} sprite(s)"
        if (after != getattr(s, attr)).any():
            self.push("recolour", [(s, attr, getattr(s, attr).copy(), after)])
        self.status(f"{INK_TITLES[i]} is {gfx.COLOR_NAMES[colour]} in {whose}")

    # --- sprite operations ---------------------------------------------------------------------------------

    def change(self, text, **after):
        """Push new values of the set's attributes as one undo step, if any of them differs."""
        s = self.sprites
        changes = [(s, attr, getattr(s, attr).copy(), new) for attr, new in after.items()
                   if not np.array_equal(getattr(s, attr), new)]
        if changes:
            self.push(text, changes)

    def transformed(self, fn):
        """Both halves with fn(cells, width of a pixel) applied to every selected sprite, each on its own."""
        s = self.sprites
        slots = self.sheet.selected()
        mc, hi = s.mc.copy(), s.hi.copy()
        mc[slots], hi[slots] = fn(s.mc[slots], 2), fn(s.hi[slots], 1)
        return {"mc": mc, "hi": hi}

    def transform(self, text, fn):
        if self.sprites is not None:
            self.change(text, **self.transformed(fn))

    def rotate(self, angle):
        self.transform("rotate", lambda a, wide: cs.rotate(a, angle, wide))

    def rotate_by_angle(self):
        """Rotate with the result on the canvas while the angle is chosen, always from the original."""
        s = self.sprites
        if s is None:
            return
        original = s.mc, s.hi

        def show(angle):
            s.mc, s.hi = original
            if angle:
                turned = self.transformed(lambda a, wide: cs.rotate(a, angle, wide))
                s.mc, s.hi = turned["mc"], turned["hi"]
            self.refresh()

        dialog = AngleDialog(self)
        dialog.angleChanged.connect(show)
        accepted = dialog.exec() == QDialog.Accepted
        show(0)
        if accepted:
            self.rotate(dialog.spin.value())

    def move_slots(self, src, dst):
        s = self.sprites
        perm = ca.permutation_for_move(src, dst, cs.SLOTS)
        source = np.argsort(perm)
        # Animations go by slot too, so they move along, and an undo takes them back.
        self.animation.finish()
        moved = {n: {**a, "frames": [perm[slot] for slot in a["frames"]]} for n, a in s.animations.items()}
        self.push("move sprites", [(s, "mc", s.mc.copy(), s.mc[source]), (s, "hi", s.hi.copy(), s.hi[source]),
                                   (s, "colors", s.colors.copy(), s.colors[source]),
                                   (s, "names", dict(s.names), {perm[slot]: n for slot, n in s.names.items()}),
                                   (s, "animations", dict(s.animations), moved),
                                   (self.animation, "frames", list(self.animation.frames),
                                    [perm[slot] for slot in self.animation.frames])])
        self.status(f"moved {len(src)} sprite(s); SPRITE_FRAME in src/sprites.acme goes by slot")

    def copy_sprites(self):
        s = self.sprites
        if s is None:
            return
        self.clipboard = [[(s.mc[i].copy(), s.hi[i].copy(), s.colors[i].copy()) for i in row]
                          for row in self.sheet.slots()]
        self.status(f"copied {sum(len(r) for r in self.clipboard)} sprite(s)")

    def paste_sprites(self):
        s = self.sprites
        if s is None or self.clipboard is None:
            return
        mc, hi, colors = s.mc.copy(), s.hi.copy(), s.colors.copy()
        for slot, sprite in self.sheet.paste_pairs(self.clipboard):
            mc[slot], hi[slot], colors[slot] = sprite
        self.change("paste sprites", mc=mc, hi=hi, colors=colors)

    def clear_sprites(self):
        s = self.sprites
        if s is None:
            return
        slots = self.sheet.selected()
        mc, hi, colors = s.mc.copy(), s.hi.copy(), s.colors.copy()
        mc[slots], hi[slots], colors[slots] = 0, 0, (cs.COLOR_MC, cs.COLOR_HI)
        self.change("clear sprites", mc=mc, hi=hi, colors=colors,
                    names={i: n for i, n in s.names.items() if i not in slots})

    def rename_sprite(self):
        if self.sprites is None:
            return
        names = self.ask_slot_name("Rename sprite", self.sheet.first(), self.sprites.names)
        if names is not None:
            self.change("rename sprite", names=names)

    # --- project operations --------------------------------------------------------------------------------

    def add_set(self, sprites):
        self.project.sets[sprites.name] = sprites
        sprites.save()                  # a set exists on disk from the start, like an area
        self.fill_set_list(sprites.name)

    def new_set(self):
        name = self.ask_name("New sprite set", self.project.sets)
        if name:
            engine = cs.engine_shared()
            self.add_set(cs.SpriteSet(name, (engine[1] or 0, engine[3] or 0)))

    def import_set(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import sprites", cs.RAW_DIR, "Sprite frames (*.spd *.raw *.bin)")
        if not path:
            return
        name = self.ask_name("Import sprites", self.project.sets)
        if not name:
            return
        try:
            self.add_set(cs.import_frames(path, name))
        except (ca.FormatError, OSError) as e:
            QMessageBox.warning(self, "Import", str(e))

    def export(self):
        s = self.sprites
        if s is None:
            return
        wrong = cs.shared_mismatches(s)
        if wrong:
            r = QMessageBox.question(self, "Export", "\n".join(cs.describe_mismatch(s, *m) for m in wrong)
                                     + "\n\nSet src/config.acme to the set's colours?",
                                     QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Yes:
                for constant, _, want in wrong:
                    ca.set_engine_color(constant, want)
        try:
            path, warnings = cs.export(s)
        except (ca.FormatError, OSError) as e:
            QMessageBox.warning(self, "Export", str(e))
            return
        self.status(f"exported {s.count()} sprite(s) to {os.path.relpath(path, ca.ROOT)}"
                    + ("; " + "; ".join(warnings) if warnings else ""))


if __name__ == "__main__":
    sys.exit(kit.run(Window, Project))
