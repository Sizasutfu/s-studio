"""Mini piano roll for the active pattern of the selected track.

Shows a window of pitches (C1..C8 available); scroll vertically to reach the rest:
  - mouse wheel / trackpad swipe
  - drag the scrollbar on the right (works with touch too)
  - drag up/down on the piano keys column
  - right- or middle-button drag anywhere
Notes: click an empty cell to add one (keep dragging to place it), drag a note to move
it to another step / pitch, click a note without dragging to delete it.
Selection: Shift+drag on empty space draws a selection box, Ctrl+click adds / removes a
note, Ctrl+A selects all. Dragging any selected note moves the whole selection;
Delete removes it, Esc clears it. Dragging near the top / bottom edge auto-scrolls.
Length: drag the right edge of a note to resize it (the sample is cut off after that
many steps; length 1 plays the whole sample). New notes reuse the last length you set.
Green ticks on the scrollbar show where notes exist, even when off-screen.
Zoom: Ctrl+wheel zooms horizontally and Alt+wheel zooms vertically, both anchored on the
mouse pointer (pinch on a trackpad zooms both). Ctrl +/- zoom horizontally, Ctrl+Shift +/-
vertically, Ctrl+0 resets the zoom.
"""
import math

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from engine import MAX_STEPS, STEPS, step_notes_ex

LOW_MIDI = 24             # C1
HIGH_MIDI = 108           # C8
PITCH_COUNT = HIGH_MIDI - LOW_MIDI + 1
ROOT_MIDI = 60            # semitone 0 in the engine = C4
START_TOP_MIDI = 84       # highest pitch visible when the app opens
ROW_H = 14.0              # fixed row height; a taller panel shows more rows
SB_W = 12                 # scrollbar width
HSB_H = 12                # horizontal scrollbar height (pattern length)
VIEW_STEPS = STEPS        # steps visible at once (one bar); longer patterns scroll sideways
HANDLE_W = 7              # px at a note's right edge that grab it for resizing
MIN_ROW_H = 6.0           # vertical zoom limits (row height in px)
MAX_ROW_H = 44.0
MIN_VIEW_STEPS = 4.0      # horizontal zoom-in limit (fewest steps across the grid)
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
ZOOM_STEP = 1.15          # zoom factor per mouse-wheel notch
DRAG_THRESHOLD = 6        # px of vertical movement before a keys-column press becomes a scroll


class PianoRoll(QWidget):
    noteToggled = Signal(int, int, bool)
    notePreview = Signal(int)
    notesMoved = Signal(list)    # [(old step, old semitone, new step, new semitone), ...]
    notesResized = Signal(list)  # [(step, semitone, new length in steps), ...]
    hscrollChanged = Signal(float)   # first visible step changed (kept in sync with the rack)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.selected_track = 0
        self.playing = False
        self.recording = False
        self.playhead_step = -1
        self.playhead_progress = 0.0
        self._epoch_seen = -1

        self.keys_w = 44
        self.row_h = ROW_H                # current row height (vertical zoom)
        self.vis_steps = float(VIEW_STEPS)   # steps across the grid (horizontal zoom)
        self._hover = None
        self.offset = float(HIGH_MIDI - START_TOP_MIDI)   # rows scrolled off the top
        self._pan = None          # (start y, start offset) for right/middle drag
        self._key_press = None    # [start y, start offset, row, moved] for the keys column
        self._sb_grab = None      # grab offset inside the scrollbar thumb while dragging
        self._sel = set()         # selected notes as (step, semitone)
        self._drag = None         # dict describing the note drag in progress
        self._band = None         # [x0, row0, x1, row1, base selection] while box-selecting
        self._resize = None       # dict describing a note-length drag in progress
        self._default_len = 1     # length given to new notes (the last one you set)
        self.hscroll = 0.0        # first visible step (float)
        self._hsb_grab = None     # grab offset inside the horizontal thumb while dragging
        self._follow_bar = -1     # bar the playhead was last seen in (auto-scroll on change)
        self._last_pos = None
        self._timer = QTimer(self)            # edge auto-scroll while dragging
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._autoscroll_tick)

        self.setFocusPolicy(Qt.ClickFocus)
        self.setMouseTracking(True)
        self.setMinimumHeight(100)        # height is set by the bottom panel
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    def set_selected(self, index):
        if index != self.selected_track:
            self._sel = set()
        self.selected_track = index
        self.update()

    def set_recording(self, on):
        if self.recording != on:
            self.recording = on
            self.update()

    def update_playhead(self, step, playing, progress, epoch):
        if epoch != self._epoch_seen:
            self._epoch_seen = epoch
            self.playhead_step = -1
            self._follow_bar = -1
        if playing and step is not None and step >= 0:
            bar = step // STEPS          # page to the playhead's bar whenever it enters a new one
            if bar != self._follow_bar:
                self._follow_bar = bar
                if not (self.hscroll <= step < self.hscroll + self.vis_steps):
                    self.set_hscroll(bar * STEPS)
        elif not playing:
            self._follow_bar = -1
        changed = (self.playing != playing
                   or self.playhead_step != step
                   or abs(self.playhead_progress - progress) > 1e-3)
        self.playing = playing
        self.playhead_step = step
        self.playhead_progress = progress
        if changed:
            self.update()

    def _current_index(self):
        if not self.engine.tracks:
            return None
        return max(0, min(self.selected_track, len(self.engine.tracks) - 1))

    # ---------- scrolling ----------
    def _grid_bottom(self):
        return float(self.height() - HSB_H)

    def _visible_rows(self):
        return self._grid_bottom() / self.row_h

    def _max_offset(self):
        return max(0.0, PITCH_COUNT - self._visible_rows())

    def _set_offset(self, v):
        v = max(0.0, min(float(v), self._max_offset()))
        if abs(v - self.offset) > 1e-6:
            self.offset = v
            self.update()

    # ---------- zoom ----------
    def _min_row_h(self):
        # never zoom out further than "every pitch fits in the panel"
        return max(MIN_ROW_H, min(MAX_ROW_H, self._grid_bottom() / PITCH_COUNT))

    def _max_vis_steps(self):
        return float(max(STEPS, self._view_steps()))

    def zoom_x(self, factor, anchor_x=None):
        """Horizontal zoom (factor > 1 zooms in), keeping the step under anchor_x fixed."""
        if anchor_x is None:
            anchor_x = (self.keys_w + self._grid_right()) / 2.0
        anchor_x = max(float(self.keys_w), min(float(anchor_x), float(self._grid_right())))
        sf = self._step_f(anchor_x)
        frac = (anchor_x - self.keys_w) / max(1.0, self._grid_right() - self.keys_w)
        new_vis = max(MIN_VIEW_STEPS, min(self._max_vis_steps(), self.vis_steps / factor))
        if abs(new_vis - self.vis_steps) < 1e-9:
            return
        self.vis_steps = new_vis
        self.set_hscroll(sf - frac * new_vis)
        self.update()

    def zoom_y(self, factor, anchor_y=None):
        """Vertical zoom (factor > 1 zooms in), keeping the pitch under anchor_y fixed."""
        if anchor_y is None:
            anchor_y = self._grid_bottom() / 2.0
        anchor_y = max(0.0, min(float(anchor_y), self._grid_bottom()))
        rf = anchor_y / self.row_h + self.offset
        new_h = max(self._min_row_h(), min(MAX_ROW_H, self.row_h * factor))
        if abs(new_h - self.row_h) < 1e-9:
            return
        self.row_h = new_h
        self.offset = rf - anchor_y / new_h
        self._set_offset(self.offset)
        self.update()

    def reset_zoom(self):
        self.row_h = max(self._min_row_h(), ROW_H)
        self.vis_steps = float(max(MIN_VIEW_STEPS, min(self._max_vis_steps(), VIEW_STEPS)))
        self._set_offset(self.offset)
        self.set_hscroll(self.hscroll)
        self.update()

    # ---------- horizontal scrolling (long patterns) ----------
    def _view_steps(self):
        return self.engine.pattern_view_bars() * STEPS

    def _max_hscroll(self):
        return float(max(0, self._view_steps() - self.vis_steps))

    def set_hscroll(self, v, emit=True):
        v = max(0.0, min(float(v), self._max_hscroll()))
        if abs(v - self.hscroll) > 1e-6:
            self.hscroll = v
            self.update()
            if emit:
                self.hscrollChanged.emit(v)

    def _hsb_rect(self):
        return QRectF(self.keys_w, self.height() - HSB_H, self._grid_right() - self.keys_w, HSB_H)

    def _hthumb(self):
        """(left, width) of the horizontal scrollbar thumb, in widget x."""
        r = self._hsb_rect()
        total = float(max(self.vis_steps, self._view_steps()))
        tw = max(18.0, r.width() * self.vis_steps / total)
        mx = self._max_hscroll()
        left = r.left() + (r.width() - tw) * (self.hscroll / mx) if mx > 0 else r.left()
        return left, tw

    def _hsb_set_thumb_left(self, left):
        r = self._hsb_rect()
        _, tw = self._hthumb()
        span = r.width() - tw
        if span <= 0:
            return
        self.set_hscroll(max(0.0, min(1.0, (left - r.left()) / span)) * self._max_hscroll())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.row_h < self._min_row_h():
            self.row_h = self._min_row_h()
        self._set_offset(self.offset)
        self.set_hscroll(self.hscroll)

    def _thumb(self):
        """(top, height) of the scrollbar thumb."""
        H = self._grid_bottom()
        th = max(18.0, min(H, H * self._visible_rows() / PITCH_COUNT))
        mo = self._max_offset()
        top = (H - th) * (self.offset / mo) if mo > 0 else 0.0
        return top, th

    def _sb_set_thumb_top(self, top):
        H = self._grid_bottom()
        _, th = self._thumb()
        span = H - th
        if span <= 0:
            return
        self._set_offset(max(0.0, min(1.0, top / span)) * self._max_offset())

    # ---------- geometry ----------
    def _grid_right(self):
        return self.width() - SB_W

    def _col_w(self):
        return max(1.0, (self._grid_right() - self.keys_w) / float(self.vis_steps))

    def _col_at(self, x):
        return int((x - self.keys_w) / self._col_w() + self.hscroll)

    def _step_f(self, x):
        """Widget x -> fractional step."""
        return (x - self.keys_w) / self._col_w() + self.hscroll

    def _x_of(self, step):
        return self.keys_w + (step - self.hscroll) * self._col_w()

    def _row_to_semitone(self, row):
        return (HIGH_MIDI - row) - ROOT_MIDI

    def _semitone_to_row(self, semis):
        return HIGH_MIDI - (semis + ROOT_MIDI)

    def _row_at(self, y):
        return int(y / self.row_h + self.offset)

    def _hit(self, pos):
        if pos.x() < self.keys_w or pos.x() >= self._grid_right() or pos.y() >= self._grid_bottom():
            return None
        col = self._col_at(pos.x())
        row = self._row_at(pos.y())
        if not (0 <= col < self._view_steps()) or not (0 <= row < PITCH_COUNT):
            return None
        return col, row

    # ---------- notes / selection helpers ----------
    def _row_f(self, y):
        return y / self.row_h + self.offset

    def _notes_map(self):
        """{(step, semitone): length} for the selected track in the active pattern."""
        idx = self._current_index()
        out = {}
        if idx is None:
            return out
        for step, entry in self.engine.iter_notes(idx):
            for s, v, l in step_notes_ex(entry):
                out[(step, s)] = l
        return out

    @staticmethod
    def _covering(m, col, semis):
        """Start step of the note at this pitch that covers step `col`, or None."""
        for c in range(col, -1, -1):
            l = m.get((c, semis))
            if l is not None:
                return c if c + l > col else None
        return None

    @staticmethod
    def _max_len(m, start, semis):
        """Longest the note at (start, semis) can be without reaching the next one."""
        limit = MAX_STEPS
        for (c, s) in m:
            if s == semis and start < c < limit:
                limit = c
        return limit - start

    def _on_handle(self, pos, start, length):
        """True if pos is on the right-edge resize handle of a note."""
        x_end = self._x_of(start + length)
        handle = min(float(HANDLE_W), max(2.0, self._col_w() * length / 3.0))
        return 0 <= x_end - pos.x() <= handle

    def _note_at(self, col, semis):
        return (col, semis) in self._notes_map()

    def _all_notes(self):
        return set(self._notes_map())

    def _shift_group(self, d, dc, dr):
        """Move every note of the drag group by (dc steps, dr rows). False if blocked."""
        m = self._notes_map()
        old = d["notes"]
        group = set(old)
        occupied = set()                  # cells covered by notes that are NOT moving
        for (c, s), l in m.items():
            if (c, s) not in group:
                for st in range(c, c + l):
                    occupied.add((st, s))
        new = []
        for c, s in old:
            l = m.get((c, s), 1)
            nc = c + dc
            ns = s - dr
            if nc < 0 or nc + l > MAX_STEPS or not (0 <= self._semitone_to_row(ns) < PITCH_COUNT):
                return False
            if any((st, ns) in occupied for st in range(nc, nc + l)):
                return False
            new.append((nc, ns))
        self.notesMoved.emit([(o[0], o[1], n[0], n[1]) for o, n in zip(old, new)])
        if self._sel == group:
            self._sel = set(new)
        d["notes"] = new
        return True

    def _drag_to(self, pos):
        d = self._drag
        col = max(0, min(MAX_STEPS - 1, self._col_at(pos.x())))
        row = max(0, min(PITCH_COUNT - 1, self._row_at(pos.y())))
        sdc = col - d["press"][0] - d["cur"][0]
        sdr = row - d["press"][1] - d["cur"][1]
        if sdc == 0 and sdr == 0:
            return
        # try the full step, then each axis alone (so a note can slide along a wall)
        for dc, dr in ((sdc, sdr), (sdc, 0), (0, sdr)):
            if (dc or dr) and self._shift_group(d, dc, dr):
                d["cur"] = (d["cur"][0] + dc, d["cur"][1] + dr)
                d["moved"] = True
                self._hover = (col, row)
                self.setCursor(Qt.ClosedHandCursor)
                self.update()
                return

    def _resize_to(self, pos):
        r = self._resize
        col = max(0, min(MAX_STEPS - 1, self._col_at(pos.x())))
        gc, gs = r["grab"]
        delta = max(1, col - gc + 1) - r["orig"][r["grab"]]
        m = self._notes_map()
        out = []
        for (c, s), ol in r["orig"].items():
            out.append((c, s, max(1, min(ol + delta, self._max_len(m, c, s)))))
        if all(m.get((c, s)) == nl for c, s, nl in out):
            return
        self.notesResized.emit(out)
        self._default_len = next(nl for c, s, nl in out if (c, s) == r["grab"])
        self.update()

    def _band_update(self, pos):
        self._band[2] = self._step_f(pos.x())
        self._band[3] = self._row_f(pos.y())
        self.update()

    def _select_in_band(self, b):
        xa, xb = sorted((b[0], b[2]))
        ra, rb = sorted((b[1], b[3]))
        ca = math.floor(xa)
        cb = math.floor(xb)
        r0, r1 = math.floor(ra), math.floor(rb)
        sel = set(b[4])
        for (c, s), l in self._notes_map().items():
            row = self._semitone_to_row(s)
            if c <= cb and c + l - 1 >= ca and r0 <= row <= r1:
                sel.add((c, s))
        self._sel = sel

    def _autoscroll_tick(self):
        pos = self._last_pos
        if pos is None or (self._drag is None and self._band is None and self._resize is None):
            return
        x, y = pos.x(), pos.y()
        H = self._grid_bottom()
        m = self.row_h * 1.5
        vspeed = 0.0
        if self._resize is None:                      # resizing only scrolls sideways
            if y < m:
                vspeed = max(-1.0, (y - m) / m)
            elif y > H - m:
                vspeed = min(1.0, (y - (H - m)) / m)
        mx = self._col_w() * 1.5
        hspeed = 0.0
        if x > self._grid_right() - mx:
            hspeed = min(1.0, (x - (self._grid_right() - mx)) / mx)
        elif x < self.keys_w + mx:
            hspeed = max(-1.0, (x - (self.keys_w + mx)) / mx)
        if vspeed == 0.0 and hspeed == 0.0:
            return
        before = (self.offset, self.hscroll)
        if vspeed:
            self._set_offset(self.offset + vspeed * 0.4)
        if hspeed:
            self.set_hscroll(self.hscroll + hspeed * 0.5)
        if (self.offset, self.hscroll) == before:
            return
        if self._resize is not None:
            self._resize_to(pos)
        elif self._drag is not None:
            self._drag_to(pos)
        else:
            self._band_update(pos)

    # ---------- mouse ----------
    def mousePressEvent(self, e):
        pos = e.position()
        if e.button() in (Qt.RightButton, Qt.MiddleButton):
            self._pan = (pos.y(), self.offset)
            self.setCursor(Qt.ClosedHandCursor)
            return
        if e.button() != Qt.LeftButton:
            return
        if pos.y() >= self._grid_bottom():                # horizontal scrollbar
            r = self._hsb_rect()
            if r.left() <= pos.x() < r.right():
                left, tw = self._hthumb()
                if left <= pos.x() <= left + tw:
                    self._hsb_grab = pos.x() - left
                else:
                    self._hsb_grab = tw / 2.0
                    self._hsb_set_thumb_left(pos.x() - self._hsb_grab)
            return
        if pos.x() >= self._grid_right():                 # scrollbar
            top, th = self._thumb()
            if top <= pos.y() <= top + th:
                self._sb_grab = pos.y() - top
            else:
                self._sb_grab = th / 2.0
                self._sb_set_thumb_top(pos.y() - self._sb_grab)
            return
        if pos.x() < self.keys_w:                         # keys: click = preview, drag = scroll
            self._key_press = [pos.y(), self.offset, self._row_at(pos.y()), False]
            return
        hit = self._hit(pos)
        if hit is None or self._current_index() is None:
            return
        self.setFocus()
        col, row = hit
        semis = self._row_to_semitone(row)
        mods = e.modifiers()
        ctrl = bool(mods & (Qt.ControlModifier | Qt.MetaModifier))
        shift = bool(mods & Qt.ShiftModifier)
        m = self._notes_map()
        start = self._covering(m, col, semis)             # note under the cursor (any of its steps)
        self._last_pos = pos

        if shift and start is None:                       # rubber-band select
            base = set(self._sel) if ctrl else set()
            rf = self._row_f(pos.y())
            sf0 = self._step_f(pos.x())
            self._band = [sf0, rf, sf0, rf, base]
            self._sel = set(base)
            self._timer.start()
            self.update()
            return
        if start is not None:
            key = (start, semis)
            if ctrl:                                      # ctrl+click: add/remove from selection
                self._sel ^= {key}
                self.update()
                return
            if key not in self._sel:
                self._sel = {key}
            group = [n for n in sorted(self._sel) if n in m]
            if self._on_handle(pos, start, m[key]):       # right edge: resize
                self._resize = {"grab": key, "orig": {n: m[n] for n in group}}
                self._last_pos = pos
                self._timer.start()
                self.setCursor(Qt.SizeHorCursor)
                self.update()
                return
            self._drag = {"notes": group, "press": (col, row), "cur": (0, 0),
                          "moved": False, "created": False, "key": key}
        else:                                             # empty cell: add a note, keep dragging
            self._sel = set()
            key = (col, semis)
            self.noteToggled.emit(col, semis, True)
            if self._default_len > 1:                     # new notes reuse the last length
                n = min(self._default_len, self._max_len(self._notes_map(), col, semis))
                if n > 1:
                    self.notesResized.emit([(col, semis, n)])
            self._drag = {"notes": [key], "press": (col, row), "cur": (0, 0),
                          "moved": False, "created": True, "key": key}
        self._timer.start()
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._hsb_grab is not None:
            self._hsb_set_thumb_left(pos.x() - self._hsb_grab)
            return
        if self._resize is not None:
            self._last_pos = pos
            self._resize_to(pos)
            return
        if self._drag is not None:
            self._last_pos = pos
            self._drag_to(pos)
            return
        if self._band is not None:
            self._last_pos = pos
            self._band_update(pos)
            return
        if self._pan is not None:
            y0, o0 = self._pan
            self._set_offset(o0 - (pos.y() - y0) / self.row_h)
            return
        if self._sb_grab is not None:
            self._sb_set_thumb_top(pos.y() - self._sb_grab)
            return
        if self._key_press is not None:
            y0, o0, _, moved = self._key_press
            if moved or abs(pos.y() - y0) > DRAG_THRESHOLD:
                self._key_press[3] = True
                self._set_offset(o0 - (pos.y() - y0) / self.row_h)
            return
        hit = self._hit(pos)
        cursor = Qt.ArrowCursor
        if hit:
            semis = self._row_to_semitone(hit[1])
            m = self._notes_map()
            start = self._covering(m, hit[0], semis)
            if start is None:
                cursor = Qt.PointingHandCursor
            elif self._on_handle(pos, start, m[(start, semis)]):
                cursor = Qt.SizeHorCursor
            else:
                cursor = Qt.OpenHandCursor
        self.setCursor(cursor)
        if hit != self._hover:
            self._hover = hit
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() in (Qt.RightButton, Qt.MiddleButton):
            self._pan = None
            self.setCursor(Qt.ArrowCursor)
        elif e.button() == Qt.LeftButton:
            self._sb_grab = None
            self._hsb_grab = None
            self._timer.stop()
            if self._resize is not None:
                self._resize = None
                self.setCursor(Qt.ArrowCursor)
                self.update()
            d, self._drag = self._drag, None
            if d is not None:
                if not d["moved"] and not d["created"]:
                    c, s = d["key"]
                    if len(d["notes"]) == 1:              # plain click on a note: delete it
                        self._sel.discard((c, s))
                        self.noteToggled.emit(c, s, False)
                    else:                                 # click inside a group: just select it
                        self._sel = {d["key"]}
                self.setCursor(Qt.PointingHandCursor)
                self.update()
            b, self._band = self._band, None
            if b is not None:
                self._select_in_band(b)
                self.update()
            kp, self._key_press = self._key_press, None
            if kp is not None and not kp[3] and 0 <= kp[2] < PITCH_COUNT:
                self.notePreview.emit(self._row_to_semitone(kp[2]))

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key_Delete, Qt.Key_Backspace):
            m = self._notes_map()
            notes = [n for n in sorted(self._sel) if n in m]
            self._sel = set()
            for c, s in notes:
                self.noteToggled.emit(c, s, False)
            self.update()
            e.accept()
        elif k == Qt.Key_Escape:
            self._sel = set()
            self.update()
            e.accept()
        elif k == Qt.Key_A and (e.modifiers() & (Qt.ControlModifier | Qt.MetaModifier)):
            self._sel = self._all_notes()
            self.update()
            e.accept()
        elif (e.modifiers() & (Qt.ControlModifier | Qt.MetaModifier)) and k in (
                Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus, Qt.Key_Underscore, Qt.Key_0):
            if k == Qt.Key_0:
                self.reset_zoom()
            else:
                factor = ZOOM_STEP ** 2 if k in (Qt.Key_Plus, Qt.Key_Equal) else 1 / ZOOM_STEP ** 2
                if e.modifiers() & Qt.ShiftModifier:
                    self.zoom_y(factor)
                else:
                    self.zoom_x(factor)
            e.accept()
        else:
            super().keyPressEvent(e)

    def wheelEvent(self, e):
        mods = e.modifiers()
        zoom_h = bool(mods & (Qt.ControlModifier | Qt.MetaModifier))
        zoom_v = bool(mods & Qt.AltModifier)
        if zoom_h or zoom_v:
            ang = e.angleDelta()
            d = ang.y() or ang.x()                    # Alt can turn a vertical wheel sideways
            if d == 0:
                px = e.pixelDelta()
                d = (px.y() or px.x()) * 2.0          # smooth trackpads: no angle delta
            if d:
                factor = ZOOM_STEP ** (d / 120.0)
                pos = e.position()
                if zoom_h and zoom_v:
                    self.zoom_x(factor, pos.x())
                    self.zoom_y(factor, pos.y())
                elif zoom_h:
                    self.zoom_x(factor, pos.x())
                else:
                    self.zoom_y(factor, pos.y())
            e.accept()
            return
        px = e.pixelDelta()
        sideways = bool(mods & Qt.ShiftModifier)
        if not px.isNull():
            if px.x() or sideways:
                self.set_hscroll(self.hscroll - (px.x() or px.y()) / self._col_w())
            else:
                self._set_offset(self.offset - px.y() / self.row_h)
        else:
            dx = e.angleDelta().x()
            d = e.angleDelta().y()
            if dx or (d and sideways):                 # shift+wheel / sideways swipe
                self.set_hscroll(self.hscroll - (dx or d) / 120.0 * 8.0)
            elif d == 0:
                e.ignore()
                return
            else:
                self._set_offset(self.offset - d / 120.0 * 3.0)
        e.accept()

    def event(self, e):
        if e.type() == QEvent.NativeGesture and e.gestureType() == Qt.ZoomNativeGesture:
            factor = 1.0 + e.value()
            if factor > 0:
                pos = e.position()
                self.zoom_x(factor, pos.x())
                self.zoom_y(factor, pos.y())
            e.accept()
            return True
        return super().event(e)

    def leaveEvent(self, e):
        if self._hover is not None:
            self._hover = None
            self.update()

    # ---------- painting ----------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#24272a"))

        self.hscroll = max(0.0, min(self.hscroll, self._max_hscroll()))   # pattern may have shrunk
        col_w = self._col_w()
        grid_x0 = self.keys_w
        grid_x1 = self._grid_right()
        GB = self._grid_bottom()                  # grid area ends above the horizontal scrollbar
        first = max(0, int(self.offset))
        last = min(PITCH_COUNT - 1, int(self.offset + GB / self.row_h))
        s_first = int(self.hscroll)
        s_last = min(self._view_steps(), s_first + int(math.ceil(self.vis_steps)) + 2)  # exclusive

        p.save()
        p.setClipRect(QRectF(0, 0, W, GB))
        # piano keys column
        p.fillRect(QRectF(0, 0, self.keys_w, H), QColor("#1e2226"))
        f = QFont(self.font())
        f.setPixelSize(9)
        p.setFont(f)
        for row in range(first, last + 1):
            midi = HIGH_MIDI - row
            y = (row - self.offset) * self.row_h
            r = QRectF(0, y, self.keys_w, self.row_h)
            is_black = (midi % 12) in (1, 3, 6, 8, 10)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#262a2e") if is_black else QColor("#c9cdd2"))
            p.drawRect(r)
            if midi % 12 == 0:
                p.setPen(QColor("#1e2226"))
                p.drawText(r.adjusted(3, 0, -2, 0),
                           Qt.AlignVCenter | Qt.AlignLeft, f"C{midi // 12 - 1}")
            elif self.row_h >= 18:                    # zoomed in: label every key
                p.setPen(QColor("#8d949b") if is_black else QColor("#4a5057"))
                p.drawText(r.adjusted(3, 0, -2, 0), Qt.AlignVCenter | Qt.AlignLeft,
                           f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}")
            p.setPen(QPen(QColor("#2f3338"), 1))
            p.drawLine(QPointF(0, y + self.row_h), QPointF(self.keys_w, y + self.row_h))

        p.setClipRect(QRectF(grid_x0, 0, grid_x1 - grid_x0, GB))   # grid never spills over the keys
        # grid rows
        for row in range(first, last + 1):
            midi = HIGH_MIDI - row
            is_black = (midi % 12) in (1, 3, 6, 8, 10)
            p.fillRect(QRectF(grid_x0, (row - self.offset) * self.row_h, grid_x1 - grid_x0, self.row_h),
                       QColor("#262a2e") if is_black else QColor("#2d3135"))

        for c in range(s_first, s_last + 1):
            x = self._x_of(c)
            if x < grid_x0 - 0.5 or x > grid_x1 + 0.5:
                continue
            if c % STEPS == 0:
                pen = QPen(QColor("#6a737b"), 1.8)          # bar line
            elif c % 4 == 0:
                if col_w < 3.0:
                    continue
                pen = QPen(QColor("#4c5258"), 1.4)
            else:
                if col_w < 6.0:
                    continue
                pen = QPen(QColor("#3a3f44"), 1.0)
            p.setPen(pen)
            p.drawLine(QPointF(x, 0), QPointF(x, H))

        p.setPen(QPen(QColor("#363a3e"), 1))
        for row in range(first, last + 2):
            y = (row - self.offset) * self.row_h
            p.drawLine(QPointF(grid_x0, y), QPointF(grid_x1, y))

        # notes (+ collect which rows hold notes for the scrollbar ticks)
        note_rows = set()
        present = set()
        idx = self._current_index()
        if idx is not None:
            tr = self.engine.tracks[idx]
            color = QColor("#3f7d44") if tr.mute else QColor("#5cf05c")
            for step, entry in self.engine.iter_notes(idx):
                for semis, vel, length in step_notes_ex(entry):
                    row = self._semitone_to_row(semis)
                    if not (0 <= row < PITCH_COUNT):
                        continue
                    note_rows.add(row)
                    present.add((step, semis))
                    if row < first or row > last:
                        continue
                    if step + length < s_first or step > s_last:     # off-screen sideways
                        continue
                    x = self._x_of(step)
                    y = (row - self.offset) * self.row_h
                    rect = QRectF(x + 1.5, y + 1.0, col_w * length - 3, self.row_h - 2)
                    selected = (step, semis) in self._sel
                    p.setPen(QPen(QColor("#ffffff"), 1.6) if selected else Qt.NoPen)
                    p.setBrush(QColor("#b8ffae") if selected else color)
                    p.drawRoundedRect(rect, 2, 2)
        self._sel &= present      # forget selected notes that no longer exist

        if self._hover is not None and self._band is None:
            col, row = self._hover
            x = self._x_of(col)
            y = (row - self.offset) * self.row_h
            rect = QRectF(x + 1.5, y + 1.0, col_w - 3, self.row_h - 2)
            p.setPen(QPen(QColor(255, 255, 255, 140), 1.2))
            p.setBrush(QColor(255, 255, 255, 22))
            p.drawRoundedRect(rect, 2, 2)

        if self._band is not None:
            b = self._band
            xa, xb = sorted((self._x_of(b[0]), self._x_of(b[2])))
            ya, yb = sorted(((b[1] - self.offset) * self.row_h, (b[3] - self.offset) * self.row_h))
            p.setPen(QPen(QColor(255, 255, 255, 200), 1))
            p.setBrush(QColor(255, 255, 255, 30))
            p.drawRect(QRectF(xa, ya, xb - xa, yb - ya))

        if self.playing and self.playhead_step >= 0:
            if self.recording:
                p.fillRect(
                    QRectF(self._x_of(self.playhead_step), 0, col_w, H),
                    QColor(255, 90, 90, 35))
            pos = self.playhead_step + self.playhead_progress
            px = self._x_of(pos)
            p.setPen(QPen(QColor(255, 255, 255, 220), 2.0))
            p.drawLine(QPointF(px, 0), QPointF(px, H))

        p.restore()                                   # end of grid clip
        p.setPen(QPen(QColor("#3f4449"), 1.4))
        p.drawLine(QPointF(grid_x0, 0), QPointF(grid_x0, GB))

        # scrollbar
        p.fillRect(QRectF(grid_x1, 0, SB_W, H), QColor("#1b1e21"))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(92, 240, 92, 150))
        for row in note_rows:
            ty = (row + 0.5) / PITCH_COUNT * GB
            p.drawRect(QRectF(grid_x1 + 1, ty - 1, SB_W - 2, 2))
        top, th = self._thumb()
        p.setBrush(QColor(110, 118, 126, 150))
        p.drawRoundedRect(QRectF(grid_x1 + 2, top, SB_W - 4, th), 3, 3)

        # horizontal scrollbar (pattern length): bars that hold notes + draggable thumb
        p.fillRect(QRectF(0, GB, W, HSB_H), QColor("#1b1e21"))
        sb = self._hsb_rect()
        pat = self.engine._pattern()
        total = float(max(self.vis_steps, self._view_steps()))
        used = pat.used_bars() if pat is not None else 0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(92, 240, 92, 150))
        for b in range(used):
            p.drawRect(QRectF(sb.left() + b * STEPS / total * sb.width() + 1, sb.bottom() - 2,
                              max(1.0, STEPS / total * sb.width() - 2), 2))
        tl, tw = self._hthumb()
        p.setBrush(QColor(110, 118, 126, 150))
        p.drawRoundedRect(QRectF(tl, sb.top() + 2, tw, HSB_H - 4), 3, 3)