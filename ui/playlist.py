"""Playlist: bars × rows grid. Patterns in the same bar stack and play together; audio rows
under the patterns hold sample loops.

Zoom: Ctrl+wheel (or pinch) zooms the bars around the mouse; Ctrl+= / Ctrl+- step the zoom,
Ctrl+0 resets it. Shift+wheel (or the scrollbar on the right) scrolls the rows up / down.

Paint like FL: left-click (or left-drag along a row) places the pattern, right-click (or
right-drag) erases blocks. Right-click the ruler to clear a whole bar.

Starts with 4 bars and has no end: scroll right (mouse wheel, or drag the ruler) and more
bars appear. The arrangement loops up to the last bar that holds a pattern or a loop.

A pattern is as long as its notes: click once and an 8-bar pattern fills 8 playlist bars as a
single block (a 1-bar pattern fills 1). Click a block to remove it. Blocks placed back to back
keep looping the pattern, exactly like the engine plays them.

Sample loops: drag audio files from the samples browser (or from the file explorer) onto the
playlist. Drop on an audio row to put the loop at that bar, or on any other row / the empty
"+ Loop track" row to start a new audio row. A loop is as long as the sample (rounded up to
whole bars) and repeats if you stretch it. On a loop: drag to move it (also between audio
rows), drag its right edge to make it longer / shorter, right-click to delete it, double-click to open the
preview + tools (sync to tempo). Click an
empty bar of an audio row to place another copy of that row's last loop. The M button on an
audio row mutes it; right-click the row header to rename or remove it.
"""
import math
import os

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QInputDialog, QMenu, QMessageBox, QPushButton, QWidget,
)

from engine import MAX_PLAYLIST_BARS, PEAKS_PER_SEC

from .icons import IconButton
from .theme import AUDIO_EXTS, SAMPLE_MIME, TRACK_COLORS

BAR_W = 110.0       # default bar width; the playlist scrolls sideways and grows without limit
MIN_BAR_W = 22.0    # most zoomed out
MAX_BAR_W = 360.0   # most zoomed in
ROW_MIN = 28.0      # smallest row height; more rows than fit scroll vertically
SB_W = 10           # vertical scrollbar width
HANDLE_W = 8        # px at a loop's right edge that grab it for resizing
MUTE_W = 22         # width of the M button in an audio row header


def _row_chunks(engine, row):
    """[(start bar, bars)] blocks for pattern `row`.

    The engine plays a run of consecutive playlist bars holding a pattern as that pattern's
    bars in order, looping every `play_bars`. So a run is cut into blocks of that length (the
    last block is shorter when the run ends mid-pattern)."""
    n = max(1, engine.patterns[row].play_bars)
    pl = engine.playlist
    out = []
    b = 0
    while b < len(pl):
        if row in pl[b]:
            s = b
            while b < len(pl) and row in pl[b]:
                b += 1
            c = s
            while c < b:
                out.append((c, min(n, b - c)))
                c += n
        else:
            b += 1
    return out


def _chunk_at(engine, bar, row):
    for s, l in _row_chunks(engine, row):
        if s <= bar < s + l:
            return s, l
    return None


def _place_range(engine, bar, row):
    """(start, bars) a click on empty cell (bar, row) would fill: the pattern's full length,
    cut short at the arrangement cap or at the next bar that already holds the pattern."""
    n = max(1, engine.patterns[row].play_bars)
    end = min(bar + n, MAX_PLAYLIST_BARS)
    for b in range(bar + 1, end):
        if b < len(engine.playlist) and row in engine.playlist[b]:
            end = b
            break
    return bar, max(1, end - bar)


def _stem(path):
    return os.path.splitext(os.path.basename(path))[0]


class PlaylistWidget(QWidget):
    patternSelected = Signal(int)      # active pattern changed via row header
    playlistChanged = Signal()
    clipOpened = Signal(object)        # double-clicked a loop: open its preview / tools

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.header_w = 120
        self.ruler_h = 38
        self._hover = None
        self._scroll_x = 0.0
        self._scroll_y = 0.0      # rows scrolled off the top, in px
        self._bar_w = BAR_W       # current bar width in px (zoom)
        self._pan = None          # (start x, start scroll) while dragging the ruler
        self._paint = None        # {"mode": "add"|"erase", "row": int, "last": bar} while painting
        self._clip_drag = None    # {"lane", "clip", "mode": "move"|"resize", "grab"} on a loop
        self._vs_grab = None      # grab offset inside the vertical thumb while dragging
        self._drag_paths = []     # audio files being dragged over the playlist
        self._drop = None         # {"bar", "lane" (None = new row), "bars"} drop preview
        self._playing = False
        self._bar = 0
        self._step = 0
        self._progress = 0.0

        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMinimumHeight(200)

        self.play_from_start_btn = IconButton("play", 54, 54, circle=True, filled=True)
        self.play_from_start_btn.setParent(self)
        self.play_from_start_btn.setToolTip("Play from start")
        self.menu_btn = IconButton("logo", 54, 54, circle=True, filled=True)
        self.menu_btn.setParent(self)
        self.menu_btn.setToolTip("Pattern menu")
        self._place_buttons()

    def _place_buttons(self):
        self.play_from_start_btn.move(6, 5)
        self.menu_btn.move(max(6, self.width() - 6 - 54), 5)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_buttons()
        self._fit_bars()
        self._set_scroll_y(self._scroll_y)

    # ---------- scrolling ----------
    def _fit_bars(self):
        """Keep enough (empty) bars in the engine to fill the visible area plus one."""
        vw = max(1.0, self.width() - self.header_w)
        self.engine.ensure_bars(int((self._scroll_x + vw) // self._col_w()) + 2)

    def _set_scroll(self, v):
        v = max(0.0, float(v))
        if abs(v - self._scroll_x) > 1e-6:
            self._scroll_x = v
            self._fit_bars()
            self.update()

    def _set_scroll_y(self, v):
        v = max(0.0, min(float(v), self._max_scroll_y()))
        if abs(v - self._scroll_y) > 1e-6:
            self._scroll_y = v
            self.update()

    # ---------- geometry ----------
    def _col_w(self):
        return self._bar_w

    def _rows(self):
        """[(kind, index)] top to bottom: patterns, audio lanes, then the "new loop" row."""
        rows = [("pat", i) for i in range(len(self.engine.patterns))]
        rows += [("lane", j) for j in range(len(self.engine.lanes))]
        rows.append(("new", 0))
        return rows

    def _row_h(self):
        n = max(1, len(self._rows()))
        return max(ROW_MIN, (self.height() - self.ruler_h) / float(n))

    def _view_h(self):
        return max(1.0, float(self.height() - self.ruler_h))

    def _content_h(self):
        return len(self._rows()) * self._row_h()

    def _max_scroll_y(self):
        over = self._content_h() - self._view_h()
        return over if over > 0.5 else 0.0

    def _row_y(self, r):
        return self.ruler_h + r * self._row_h() - self._scroll_y

    def _ridx_at(self, y):
        """Row index under widget y, or None above the first / below the last row."""
        if y < self.ruler_h:
            return None
        r = int(math.floor((y - self.ruler_h + self._scroll_y) / self._row_h()))
        return r if 0 <= r < len(self._rows()) else None

    def _bar_of_x(self, x):
        return int(math.floor((x - self.header_w + self._scroll_x) / self._col_w()))

    def _bx(self, bar):
        """Widget x of the left edge of a bar."""
        return self.header_w + bar * self._col_w() - self._scroll_x

    # ---------- zoom ----------
    def set_zoom(self, bar_w, anchor_x=None):
        """Set the bar width, keeping the bar under `anchor_x` (widget x) where it is."""
        bar_w = max(MIN_BAR_W, min(MAX_BAR_W, float(bar_w)))
        if abs(bar_w - self._bar_w) < 1e-6:
            return
        vw = max(1.0, self.width() - self.header_w)
        ax = vw / 2.0 if anchor_x is None else max(0.0, min(vw, anchor_x - self.header_w))
        world = (self._scroll_x + ax) / self._bar_w          # bars from the start at the anchor
        self._bar_w = bar_w
        self._scroll_x = max(0.0, world * bar_w - ax)
        self._fit_bars()
        self.update()

    def zoom_by(self, factor, anchor_x=None):
        self.set_zoom(self._bar_w * factor, anchor_x)

    def keyPressEvent(self, e):
        if e.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            if e.key() in (Qt.Key_Equal, Qt.Key_Plus):
                self.zoom_by(1.25)
                e.accept()
                return
            if e.key() in (Qt.Key_Minus, Qt.Key_Underscore):
                self.zoom_by(1 / 1.25)
                e.accept()
                return
            if e.key() == Qt.Key_0:
                self.set_zoom(BAR_W)
                e.accept()
                return
        super().keyPressEvent(e)

    def _cell_at(self, pos):
        """(bar, row index) under pos, or None (header, ruler, outside the rows)."""
        if pos.y() < self.ruler_h or pos.x() < self.header_w:
            return None
        col = self._bar_of_x(pos.x())
        r = self._ridx_at(pos.y())
        if col >= 0 and r is not None:
            return col, r
        return None

    def _row_at(self, y):
        """Pattern row under widget y (clamped to the pattern rows) for erase strokes."""
        n = len(self.engine.patterns)
        if n <= 0:
            return None
        r = int(math.floor((y - self.ruler_h + self._scroll_y) / self._row_h()))
        return max(0, min(n - 1, r))

    # ---------- vertical scrollbar ----------
    def _vs_visible(self):
        return self._max_scroll_y() > 0

    def _vs_thumb(self):
        view = self._view_h()
        content = max(view, self._content_h())
        th = max(24.0, view * view / content)
        mx = self._max_scroll_y()
        top = self.ruler_h + (view - th) * (self._scroll_y / mx) if mx > 0 else float(self.ruler_h)
        return top, th

    def _vs_set_top(self, top):
        view = self._view_h()
        _, th = self._vs_thumb()
        span = view - th
        if span <= 0:
            return
        frac = max(0.0, min(1.0, (top - self.ruler_h) / span))
        self._set_scroll_y(frac * self._max_scroll_y())

    # ---------- patterns ----------
    def _place_at(self, bar, row):
        """Place pattern `row` as a full-length block at `bar`. True if anything changed."""
        if bar < 0 or bar >= MAX_PLAYLIST_BARS or _chunk_at(self.engine, bar, row) is not None:
            return False
        s, l = _place_range(self.engine, bar, row)
        self.engine.ensure_bars(s + l)
        for b in range(s, min(s + l, len(self.engine.playlist))):
            if row not in self.engine.playlist[b]:
                self.engine.playlist[b].append(row)
                self.engine.playlist[b].sort()
        return True

    def _erase_at(self, bar, row):
        """Remove the whole block of pattern `row` under `bar`. True if anything changed."""
        chunk = _chunk_at(self.engine, bar, row)
        if chunk is None:
            return False
        s, l = chunk
        for b in range(s, s + l):
            if row in self.engine.playlist[b]:
                self.engine.playlist[b].remove(row)
        return True

    def _paint_to(self, pos):
        """Apply the paint/erase stroke from its last bar up to the bar under `pos`."""
        st = self._paint
        col = self._bar_of_x(pos.x())
        bar = max(0, min(MAX_PLAYLIST_BARS - 1, col))
        row = st["row"] if st["mode"] == "add" else self._row_at(pos.y())
        if row is None:
            return
        last = st["last"]
        if st["mode"] == "add":                                 # painting runs rightward only, so
            if bar <= last:                                     # blocks never get clipped against
                return                                          # the one just placed
            step = 1
        else:
            step = 1 if bar >= last else -1
        changed = False
        for b in range(last + step, bar + step, step):          # don't skip bars on fast drags
            if st["mode"] == "add":
                changed |= self._place_at(b, row)
            else:
                changed |= self._erase_at(b, row)
        st["last"] = bar
        if changed:
            self.playlistChanged.emit()
            self.update()

    def _bar_at(self, pos):
        if pos.x() < self.header_w:
            return None
        col = self._bar_of_x(pos.x())
        return col if col >= 0 else None

    # ---------- audio loops ----------
    def _warn_later(self, title, text):
        """Show a warning after the current event returns (a modal box inside a drop handler
        would block the app the file is being dragged from)."""
        QTimer.singleShot(0, lambda: QMessageBox.warning(self, title, text))

    def _lane_press(self, pos, bar, lane_i):
        eng = self.engine
        clip = eng.lane_clip_at(lane_i, bar)
        if clip is None:                                  # empty bar: another copy of the last loop
            path = eng.lanes[lane_i].last_path
            if path and bar < MAX_PLAYLIST_BARS:
                try:
                    placed = eng.add_clip(lane_i, path, bar)
                except Exception as exc:
                    self._warn_later("Couldn't load sample", f"{os.path.basename(path)}\n\n{exc}")
                    return
                if placed is not None:
                    self.playlistChanged.emit()
                    self.update()
            return
        handle = min(float(HANDLE_W), max(3.0, clip.bars * self._col_w() / 3.0))
        on_edge = 0 <= self._bx(clip.end) - pos.x() <= handle
        self._clip_drag = {"lane": lane_i, "clip": clip, "grab": bar - clip.start,
                           "mode": "resize" if on_edge else "move"}
        self.setCursor(Qt.SizeHorCursor if on_edge else Qt.ClosedHandCursor)

    def _clip_drag_to(self, pos):
        d = self._clip_drag
        clip, lane = d["clip"], d["lane"]
        if pos.x() > self.width() - SB_W - 24:               # edge auto-scroll
            self._set_scroll(self._scroll_x + 14)
        elif pos.x() < self.header_w + 24:
            self._set_scroll(self._scroll_x - 14)
        if pos.y() > self.height() - 24:
            self._set_scroll_y(self._scroll_y + 10)
        elif pos.y() < self.ruler_h + 24:
            self._set_scroll_y(self._scroll_y - 10)
        bar = max(0, self._bar_of_x(pos.x()))
        changed = False
        if d["mode"] == "resize":
            changed = self.engine.resize_clip(lane, clip, max(1, bar - clip.start + 1))
        else:
            start = max(0, bar - d["grab"])
            r = self._ridx_at(max(float(self.ruler_h), min(pos.y(), self.height() - 1.0)))
            kind, ref = self._rows()[r] if r is not None else ("new", 0)
            target = ref if kind == "lane" else lane
            # try the full move, then each axis alone (so a loop can slide along a wall)
            for tl, ts in ((target, start), (lane, start), (target, clip.start)):
                if (tl, ts) == (lane, clip.start):
                    break
                if self.engine.move_clip(clip, lane, tl, ts):
                    d["lane"] = tl
                    changed = True
                    break
        if changed:
            self.playlistChanged.emit()
            self.update()

    def _lane_menu(self, lane_i, global_pos):
        lane = self.engine.lanes[lane_i]
        menu = QMenu(self)
        a_rename = menu.addAction("Rename…")
        a_mute = menu.addAction("Unmute" if lane.mute else "Mute")
        menu.addSeparator()
        a_remove = menu.addAction("Remove audio row")
        chosen = menu.exec(global_pos)
        if chosen == a_rename:
            text, ok = QInputDialog.getText(self, "Rename audio row", "Name:", text=lane.name)
            if ok and text.strip():
                lane.name = text.strip()
        elif chosen == a_mute:
            lane.mute = not lane.mute
        elif chosen == a_remove:
            self.engine.remove_lane(lane_i)
        else:
            return
        self.playlistChanged.emit()
        self.update()

    # ---------- drag & drop (samples from the browser / explorer) ----------
    @staticmethod
    def _mime_paths(md):
        paths = []
        if md.hasFormat(SAMPLE_MIME):
            raw = bytes(md.data(SAMPLE_MIME)).decode("utf-8", "ignore")
            paths = [p for p in raw.split("\n") if p]
        elif md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        return [p for p in paths
                if os.path.isfile(p) and os.path.splitext(p)[1].lower() in AUDIO_EXTS]

    def _drop_target(self, pos):
        """{"bar", "lane", "bars"} for a drop at pos (lane None = start a new audio row)."""
        if pos.x() < self.header_w or pos.y() < self.ruler_h:
            return None
        bar = self._bar_of_x(pos.x())
        if not (0 <= bar < MAX_PLAYLIST_BARS):
            return None
        r = self._ridx_at(pos.y())
        kind, ref = self._rows()[r] if r is not None else ("new", 0)
        lane = ref if kind == "lane" and self.engine.lane_room(ref, bar) > 0 else None
        room = MAX_PLAYLIST_BARS - bar if lane is None else self.engine.lane_room(lane, bar)
        try:
            n = self.engine.default_clip_bars(self._drag_paths[0]) if self._drag_paths else 1
        except Exception:
            n = 1
        return {"bar": bar, "lane": lane, "bars": max(1, min(n, room))}

    def _drag_scroll(self, pos):
        if pos.x() > self.width() - SB_W - 24:
            self._set_scroll(self._scroll_x + 14)
        elif pos.x() < self.header_w + 24:
            self._set_scroll(self._scroll_x - 14)
        if pos.y() > self.height() - 24:
            self._set_scroll_y(self._scroll_y + 10)
        elif pos.y() < self.ruler_h + 24:
            self._set_scroll_y(self._scroll_y - 10)

    def dragEnterEvent(self, e):
        paths = self._mime_paths(e.mimeData())
        if paths:
            self._drag_paths = paths
            self._drop = None
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if not self._drag_paths:
            e.ignore()
            return
        pos = e.position()
        self._drag_scroll(pos)
        self._drop = self._drop_target(pos)
        if self._drop is None:
            e.ignore()
        else:
            e.acceptProposedAction()
        self.update()

    def dragLeaveEvent(self, e):
        self._drag_paths = []
        self._drop = None
        self.update()

    def dropEvent(self, e):
        paths = self._mime_paths(e.mimeData()) or self._drag_paths
        tgt = self._drop_target(e.position())
        self._drag_paths = []
        self._drop = None
        if not paths or tgt is None:
            self.update()
            e.ignore()
            return
        eng = self.engine
        bar = tgt["bar"]
        errors = []
        placed = False
        for k, path in enumerate(paths):
            try:
                eng.audio_data(path)                       # decode first: nothing is added on failure
            except Exception as exc:
                errors.append(f"{os.path.basename(path)}: {exc}")
                continue
            clip = None
            if k == 0 and tgt["lane"] is not None:
                clip = eng.add_clip(tgt["lane"], path, bar)
            if clip is None:                               # new audio row (extra files stack below)
                li = eng.add_lane(_stem(path))
                clip = eng.add_clip(li, path, bar)
                if clip is None:
                    eng.remove_lane(li)
                    continue
            placed = True
        if placed:
            self.playlistChanged.emit()
            self._fit_bars()
            self._set_scroll_y(self._max_scroll_y() if tgt["lane"] is None else self._scroll_y)
            e.acceptProposedAction()
        else:
            e.ignore()
        self.update()
        if errors:
            self._warn_later("Couldn't load some samples", "\n\n".join(errors))

    # ---------- mouse ----------
    def mousePressEvent(self, e):
        pos = e.position()
        if (e.button() == Qt.LeftButton and self._vs_visible()
                and pos.x() >= self.width() - SB_W and pos.y() >= self.ruler_h):
            top, th = self._vs_thumb()
            self._vs_grab = pos.y() - top if top <= pos.y() <= top + th else th / 2.0
            self._vs_set_top(pos.y() - self._vs_grab)
            return
        rows = self._rows()
        if e.button() == Qt.RightButton:
            if pos.y() < self.ruler_h:                    # right-click the ruler → clear that bar
                bar = self._bar_at(pos)
                if bar is not None:
                    self.engine.clear_bar(bar)
                    self.playlistChanged.emit()
                    self.update()
                return
            if pos.x() < self.header_w:                   # audio row header → row menu
                r = self._ridx_at(pos.y())
                if r is not None and rows[r][0] == "lane":
                    self._lane_menu(rows[r][1], e.globalPosition().toPoint())
                return
            cell = self._cell_at(pos)                     # right-click / right-drag → erase
            if cell is None:
                return
            bar, r = cell
            kind, ref = rows[r]
            if kind == "pat":
                self._paint = {"mode": "erase", "row": ref, "last": bar}
                if self._erase_at(bar, ref):
                    self.playlistChanged.emit()
                    self.update()
            elif kind == "lane":                          # right-click a loop → delete it
                clip = self.engine.lane_clip_at(ref, bar)
                if clip is not None:
                    self.engine.remove_clip(ref, clip)
                    self.playlistChanged.emit()
                    self.update()
            return
        if e.button() != Qt.LeftButton:
            return
        if pos.y() < self.ruler_h:                        # drag the ruler to scroll
            self._pan = (pos.x(), self._scroll_x)
            self.setCursor(Qt.ClosedHandCursor)
            return
        if pos.x() < self.header_w:
            r = self._ridx_at(pos.y())
            if r is None:
                return
            kind, ref = rows[r]
            if kind == "pat":
                self.engine.set_active_pattern(ref)
                self.patternSelected.emit(ref)
                self.update()
            elif kind == "lane" and self.header_w - MUTE_W - 6 <= pos.x() <= self.header_w - 6:
                lane = self.engine.lanes[ref]
                lane.mute = not lane.mute
                self.playlistChanged.emit()
                self.update()
            return
        cell = self._cell_at(pos)
        if cell is None:
            return
        bar, r = cell
        kind, ref = rows[r]
        if kind == "lane":
            self._lane_press(pos, bar, ref)
            return
        if kind != "pat":
            return
        if _chunk_at(self.engine, bar, ref) is not None:  # start on a block → erase stroke
            self._paint = {"mode": "erase", "row": ref, "last": bar}
            self._erase_at(bar, ref)
        else:                                             # start on empty → paint stroke
            self._paint = {"mode": "add", "row": ref, "last": bar}
            self._place_at(bar, ref)
        self.playlistChanged.emit()
        self.update()

    def _hover_cursor(self, pos, cell):
        if pos.y() < self.ruler_h:
            return Qt.OpenHandCursor
        if cell is None:
            return Qt.ArrowCursor
        bar, r = cell
        kind, ref = self._rows()[r]
        if kind == "pat":
            return Qt.PointingHandCursor
        if kind == "lane":
            clip = self.engine.lane_clip_at(ref, bar)
            if clip is None:
                return Qt.PointingHandCursor if self.engine.lanes[ref].last_path else Qt.ArrowCursor
            handle = min(float(HANDLE_W), max(3.0, clip.bars * self._col_w() / 3.0))
            if 0 <= self._bx(clip.end) - pos.x() <= handle:
                return Qt.SizeHorCursor
            return Qt.OpenHandCursor
        return Qt.ArrowCursor

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            cell = self._cell_at(e.position())
            if cell is not None:
                bar, r = cell
                kind, ref = self._rows()[r]
                if kind == "lane":
                    clip = self.engine.lane_clip_at(ref, bar)
                    if clip is not None:
                        self._clip_drag = None
                        self.clipOpened.emit(clip)
                        return
        super().mouseDoubleClickEvent(e)

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._vs_grab is not None:
            self._vs_set_top(pos.y() - self._vs_grab)
            return
        if self._paint is not None:
            if pos.x() > self.width() - 24:                # edge auto-scroll while painting
                self._set_scroll(self._scroll_x + 14)
            elif pos.x() < self.header_w + 24:
                self._set_scroll(self._scroll_x - 14)
            self._paint_to(pos)
            return
        if self._clip_drag is not None:
            self._clip_drag_to(pos)
            return
        if self._pan is not None:
            x0, s0 = self._pan
            self._set_scroll(s0 - (pos.x() - x0))
            return
        cell = self._cell_at(pos)
        self.setCursor(self._hover_cursor(pos, cell))
        if cell != self._hover:
            self._hover = cell
            self.update()

    def mouseReleaseEvent(self, e):
        if self._vs_grab is not None and e.button() == Qt.LeftButton:
            self._vs_grab = None
            return
        if self._paint is not None and e.button() in (Qt.LeftButton, Qt.RightButton):
            self._paint = None
            return
        if self._clip_drag is not None and e.button() == Qt.LeftButton:
            self._clip_drag = None
            self.setCursor(self._hover_cursor(e.position(), self._cell_at(e.position())))
            return
        if e.button() == Qt.LeftButton and self._pan is not None:
            self._pan = None
            self.setCursor(Qt.ArrowCursor)

    def wheelEvent(self, e):
        mods = e.modifiers()
        if mods & (Qt.ControlModifier | Qt.MetaModifier):      # zoom around the mouse
            ad = e.angleDelta().y() or e.angleDelta().x()
            px = e.pixelDelta().y() or e.pixelDelta().x()
            if ad:
                self.zoom_by(1.18 ** (ad / 120.0), e.position().x())
            elif px:
                self.zoom_by(1.006 ** px, e.position().x())
            else:
                e.ignore()
                return
            e.accept()
            return
        if mods & Qt.ShiftModifier:                            # shift+wheel → rows up / down
            ad = e.angleDelta().y() or e.angleDelta().x()
            px = e.pixelDelta().y() or e.pixelDelta().x()
            if ad:
                self._set_scroll_y(self._scroll_y - ad / 120.0 * self._row_h())
            elif px:
                self._set_scroll_y(self._scroll_y - px)
            else:
                e.ignore()
                return
            e.accept()
            return
        px = e.pixelDelta()
        if not px.isNull():
            d = px.x() if abs(px.x()) > abs(px.y()) else px.y()
            self._set_scroll(self._scroll_x - d)
        else:
            ad = e.angleDelta()
            d = ad.x() if abs(ad.x()) > abs(ad.y()) else ad.y()
            if d == 0:
                e.ignore()
                return
            self._set_scroll(self._scroll_x - d / 120.0 * self._col_w() * 0.75)
        e.accept()

    def leaveEvent(self, e):
        if self._hover is not None:
            self._hover = None
            self.update()

    def update_playhead(self, bar, step, playing, progress, epoch):
        if playing and bar >= 0 and bar != self._bar:      # keep the playing bar in view
            vw = max(1.0, self.width() - self.header_w)
            cw = self._col_w()
            if bar * cw < self._scroll_x or (bar + 1) * cw > self._scroll_x + vw:
                self._set_scroll(bar * cw)
        changed = (self._playing != playing or self._bar != bar
                   or self._step != step or abs(self._progress - progress) > 1e-3)
        self._playing = playing
        self._bar = bar
        self._step = step
        self._progress = progress
        if changed:
            self.update()

    # ---------- painting ----------
    def _pattern_row(self, p, r, i, y, row_h, col_w, sx, vw, first, last):
        W = self.width()
        pat = self.engine.patterns[i]
        active = (i == self.engine.active_pattern)
        p.fillRect(QRectF(0, y, W, row_h),
                   QColor("#33383c") if active else
                   (QColor("#2f3337") if r % 2 else QColor("#2b2f33")))
        p.fillRect(QRectF(0, y, self.header_w, row_h), QColor("#282c30"))

        # pattern chip
        color = QColor(TRACK_COLORS[pat.color_index % len(TRACK_COLORS)])
        chip = QRectF(10, y + (row_h - 24) / 2.0, 24, 24)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(chip, 5, 5)
        nf = QFont(self.font())
        nf.setPixelSize(12)
        if active:
            nf.setBold(True)
        p.setFont(nf)
        p.setPen(QColor("#eef1f4") if active else QColor("#a9aeb4"))
        p.drawText(QRectF(42, y, self.header_w - 46, row_h),
                   Qt.AlignVCenter | Qt.AlignLeft, f"Pattern {pat.name}")

        # cells: empty slots first, then the pattern blocks on top
        p.save()
        p.setClipRect(QRectF(self.header_w, y, vw, row_h))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1f2327"))
        for b in range(first, last + 1):
            x = self.header_w + b * col_w - sx
            p.drawRoundedRect(QRectF(x + 2.5, y + 4, col_w - 5, row_h - 8), 4, 4)

        full = max(1, pat.play_bars)
        lf = QFont(self.font())
        lf.setPixelSize(10)
        lf.setBold(True)
        for s, l in _row_chunks(self.engine, i):
            if s + l < first or s > last + 1:
                continue
            x = self.header_w + s * col_w - sx
            blk = QRectF(x + 2.5, y + 4, l * col_w - 5, row_h - 8)
            c = QColor(color)
            if l < full:                      # run ends mid-pattern: plays only part of it
                c.setAlpha(170)
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(blk, 4, 4)
            if l > 1:                         # faint bar dividers inside the block
                p.setPen(QPen(QColor(0, 0, 0, 55), 1))
                for k in range(1, l):
                    bx = x + k * col_w
                    p.drawLine(QPointF(bx, y + 8), QPointF(bx, y + row_h - 8))
            p.setPen(QColor("#1c2023"))
            p.setFont(lf)
            if l == 1:
                p.drawText(blk, Qt.AlignCenter, pat.name)
            else:                             # label sticks to the visible left edge
                tx = max(blk.left(), float(self.header_w)) + 8
                label = pat.name if l == full else f"{pat.name}  {l}/{full}"
                p.drawText(QRectF(tx, blk.top(), max(0.0, blk.right() - tx - 4), blk.height()),
                           Qt.AlignVCenter | Qt.AlignLeft, label)

        if self._hover and self._hover[1] == r:
            hb, _ = self._hover
            chunk = _chunk_at(self.engine, hb, i)
            hs, hl = chunk if chunk else _place_range(self.engine, hb, i)
            x = self.header_w + hs * col_w - sx
            cell = QRectF(x + 2.5, y + 4, hl * col_w - 5, row_h - 8)
            p.setPen(QPen(QColor(255, 255, 255, 140), 1.2))
            p.setBrush(QColor(255, 255, 255, 22) if not chunk else Qt.NoBrush)
            p.drawRoundedRect(cell, 4, 4)
        p.restore()

    def _draw_clip(self, p, lane, clip, y, row_h, col_w, sx, lf):
        W = self.width()
        x = self.header_w + clip.start * col_w - sx
        blk = QRectF(x + 2.5, y + 4, clip.bars * col_w - 5, row_h - 8)
        if blk.right() < self.header_w or blk.left() > W:
            return
        color = QColor(TRACK_COLORS[lane.color_index % len(TRACK_COLORS)])
        if lane.mute:
            color = QColor(color.red() // 2 + 40, color.green() // 2 + 40, color.blue() // 2 + 40)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(blk, 4, 4)

        # waveform, repeated for every pass of the loop
        peaks = self.engine.audio_peaks(clip.path)
        try:
            raw_dur = self.engine.audio_seconds(clip.path)
            dur = self.engine.clip_seconds(clip)       # one pass of the loop, after tempo sync
        except Exception:
            raw_dur = dur = 0.0
        if peaks is not None and peaks.size and dur > 0:
            bar_sec = 240.0 / max(1, self.engine.bpm)
            left = max(blk.left() + 1.0, float(self.header_w))
            right = min(blk.right() - 1.0, float(W))
            xs = np.arange(left, right, 2.0)
            if xs.size:
                t = (xs - x) / col_w * bar_sec
                raw_t = np.mod(t, dur) * (raw_dur / dur)  # position inside the unstretched file
                idx = np.minimum((raw_t * PEAKS_PER_SEC).astype(np.int64), peaks.size - 1)
                amp = np.minimum(1.0, peaks[idx] / 0.9) * max(1.0, blk.height() / 2.0 - 3.0)
                cy = blk.center().y()
                p.setPen(QPen(QColor(0, 0, 0, 120), 1.4))
                p.drawLines([QLineF(float(a), cy - float(h), float(a), cy + float(h))
                             for a, h in zip(xs, amp)])
            # where the sample starts over inside a stretched clip
            loop_px = dur / bar_sec * col_w
            if loop_px > 4.0:
                k = 1
                p.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.DashLine))
                while k < 200:
                    lx = x + k * loop_px
                    if lx >= blk.right() - 2:
                        break
                    if lx > self.header_w:
                        p.drawLine(QPointF(lx, blk.top() + 2), QPointF(lx, blk.bottom() - 2))
                    k += 1
        p.fillRect(QRectF(blk.right() - 3, blk.top() + 4, 2, max(0.0, blk.height() - 8)),
                   QColor(255, 255, 255, 90))                      # resize handle
        p.setPen(QColor("#1c2023"))
        p.setFont(lf)
        tx = max(blk.left(), float(self.header_w)) + 6
        p.drawText(QRectF(tx, blk.top() + 1, max(0.0, blk.right() - tx - 6), 14),
                   Qt.AlignVCenter | Qt.AlignLeft,
                   _stem(clip.path) + ("  · sync" if clip.sync else ""))

    def _lane_row(self, p, r, j, y, row_h, col_w, sx, vw, first, last):
        W = self.width()
        lane = self.engine.lanes[j]
        color = QColor(TRACK_COLORS[lane.color_index % len(TRACK_COLORS)])
        p.fillRect(QRectF(0, y, W, row_h), QColor("#2f3337") if r % 2 else QColor("#2b2f33"))
        p.fillRect(QRectF(0, y, self.header_w, row_h), QColor("#282c30"))

        chip = QRectF(10, y + (row_h - 24) / 2.0, 24, 24)
        p.setPen(Qt.NoPen)
        p.setBrush(color if not lane.mute else QColor("#555b61"))
        p.drawRoundedRect(chip, 5, 5)
        p.setPen(QPen(QColor("#1c2023"), 1.6))                      # little waveform glyph
        for k, hh in enumerate((3, 7, 11, 6, 9, 4, 2)):
            gx = chip.left() + 5 + k * 2.4
            p.drawLine(QPointF(gx, chip.center().y() - hh / 2.0),
                       QPointF(gx, chip.center().y() + hh / 2.0))

        nf = QFont(self.font())
        nf.setPixelSize(12)
        p.setFont(nf)
        name_w = int(self.header_w - 42 - MUTE_W - 10)
        text = QFontMetrics(nf).elidedText(lane.name, Qt.ElideRight, max(10, name_w))
        p.setPen(QColor("#a9aeb4") if not lane.mute else QColor("#6d737a"))
        p.drawText(QRectF(42, y, name_w, row_h), Qt.AlignVCenter | Qt.AlignLeft, text)
        mbox = QRectF(self.header_w - MUTE_W - 6, y + (row_h - 18) / 2.0, MUTE_W, 18)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#c98a2b") if lane.mute else QColor("#3a3f44"))
        p.drawRoundedRect(mbox, 4, 4)
        mf = QFont(self.font())
        mf.setPixelSize(10)
        mf.setBold(True)
        p.setFont(mf)
        p.setPen(QColor("#1c2023") if lane.mute else QColor("#9aa0a6"))
        p.drawText(mbox, Qt.AlignCenter, "M")

        p.save()
        p.setClipRect(QRectF(self.header_w, y, vw, row_h))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1f2327"))
        for b in range(first, last + 1):
            x = self.header_w + b * col_w - sx
            p.drawRoundedRect(QRectF(x + 2.5, y + 4, col_w - 5, row_h - 8), 4, 4)
        lf = QFont(self.font())
        lf.setPixelSize(10)
        lf.setBold(True)
        for clip in lane.clips:
            if clip.end < first or clip.start > last + 1:
                continue
            self._draw_clip(p, lane, clip, y, row_h, col_w, sx, lf)
        if self._hover and self._hover[1] == r:
            hb, _ = self._hover
            clip = self.engine.lane_clip_at(j, hb)
            if clip is not None:
                hs, hl = clip.start, clip.bars
            else:
                hs, hl = hb, 1
            x = self.header_w + hs * col_w - sx
            p.setPen(QPen(QColor(255, 255, 255, 140), 1.2))
            p.setBrush(QColor(255, 255, 255, 22) if clip is None else Qt.NoBrush)
            p.drawRoundedRect(QRectF(x + 2.5, y + 4, hl * col_w - 5, row_h - 8), 4, 4)
        p.restore()

    def _new_row(self, p, r, y, row_h, vw):
        W = self.width()
        dropping = self._drop is not None and self._drop["lane"] is None
        p.fillRect(QRectF(0, y, W, row_h), QColor("#2b2f33") if r % 2 == 0 else QColor("#2f3337"))
        p.fillRect(QRectF(0, y, self.header_w, row_h), QColor("#282c30"))
        nf = QFont(self.font())
        nf.setPixelSize(12)
        p.setFont(nf)
        p.setPen(QColor("#7b8188"))
        p.drawText(QRectF(14, y, self.header_w - 18, row_h), Qt.AlignVCenter | Qt.AlignLeft,
                   "+ Loop track")
        box = QRectF(self.header_w + 6, y + 4, max(0.0, vw - 12 - SB_W), row_h - 8)
        p.setBrush(QColor(92, 240, 92, 26) if dropping else Qt.NoBrush)
        p.setPen(QPen(QColor("#5cf05c") if dropping else QColor("#3c4146"), 1.2, Qt.DashLine))
        p.drawRoundedRect(box, 6, 6)
        p.setPen(QColor("#7b8188"))
        p.drawText(box, Qt.AlignCenter, "Drop a sample here to add a loop track")

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#2d3135"))

        self._set_scroll_y(self._scroll_y)            # rows may have been removed
        col_w = self._col_w()
        row_h = self._row_h()
        sx = self._scroll_x
        vw = W - self.header_w
        first = int(sx // col_w)
        last = int((sx + vw) // col_w) + 1

        # ruler
        p.fillRect(QRectF(0, 0, W, self.ruler_h), QColor("#2a2e32"))
        f = QFont(self.font())
        f.setPixelSize(10)
        f.setBold(True)
        p.setFont(f)
        p.save()
        p.setClipRect(QRectF(self.header_w, 0, vw, self.ruler_h))
        for b in range(first, last + 1):
            x = self.header_w + b * col_w - sx
            narrow = col_w < 36
            cx = x + (col_w / 2.0 if narrow else 20)
            cy = 16
            rad = 9 if not narrow else max(5.0, min(9.0, col_w / 2.0 - 2))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#c9cdd2"))
            p.drawEllipse(QPointF(cx, cy), rad, rad)
            p.setPen(QColor("#1e2226"))
            p.setFont(f)
            p.drawText(QRectF(cx - 12, cy - 9, 24, 18), Qt.AlignCenter, str(b + 1))
            n = len(self.engine.playlist[b]) if b < len(self.engine.playlist) else 0
            if n > 1 and col_w >= 44:
                sf = QFont(self.font())
                sf.setPixelSize(8)
                sf.setBold(True)
                p.setFont(sf)
                p.setPen(QColor("#5cf05c"))
                p.drawText(QRectF(cx - 14, cy + 10, 28, 10),
                           Qt.AlignCenter, f"×{n}")
            p.setPen(QPen(QColor("#3c4146"), 1))
            p.drawLine(QPointF(x, 0), QPointF(x, self.ruler_h))
        p.restore()

        # rows: patterns, audio lanes, then the "new loop track" row (scrolls under the ruler)
        p.save()
        p.setClipRect(QRectF(0, self.ruler_h, W, H - self.ruler_h))
        for r, (kind, ref) in enumerate(self._rows()):
            y = self._row_y(r)
            if y + row_h < self.ruler_h or y > H:
                continue
            if kind == "pat":
                self._pattern_row(p, r, ref, y, row_h, col_w, sx, vw, first, last)
            elif kind == "lane":
                self._lane_row(p, r, ref, y, row_h, col_w, sx, vw, first, last)
            else:
                self._new_row(p, r, y, row_h, vw)
            p.setPen(QPen(QColor("#262a2d"), 1))
            p.drawLine(QPointF(0, y + row_h), QPointF(W, y + row_h))

        # grid lines
        p.save()
        p.setClipRect(QRectF(self.header_w, self.ruler_h, vw, H - self.ruler_h))
        p.setPen(QPen(QColor("#363a3e"), 1))
        for b in range(first, last + 2):
            x = self.header_w + b * col_w - sx
            p.drawLine(QPointF(x, self.ruler_h), QPointF(x, H))

        # drop preview while a sample is dragged over the playlist
        if self._drop is not None:
            d = self._drop
            n_rows = len(self._rows())
            gr = len(self.engine.patterns) + (d["lane"] if d["lane"] is not None
                                              else len(self.engine.lanes))
            gy = self._row_y(min(gr, n_rows - 1))
            gx = self.header_w + d["bar"] * col_w - sx
            ghost = QRectF(gx + 2.5, gy + 4, d["bars"] * col_w - 5, row_h - 8)
            p.setPen(QPen(QColor("#5cf05c"), 1.4, Qt.DashLine))
            p.setBrush(QColor(92, 240, 92, 60))
            p.drawRoundedRect(ghost, 4, 4)
        p.restore()
        p.restore()

        p.setPen(QPen(QColor("#3f4449"), 1))
        p.drawLine(QPointF(self.header_w, self.ruler_h),
                   QPointF(self.header_w, H))
        p.drawLine(QPointF(0, self.ruler_h), QPointF(W, self.ruler_h))

        # playhead
        if self._playing and self._bar >= 0:
            p.save()
            p.setClipRect(QRectF(self.header_w, 0, vw, H))
            x0 = self.header_w + self._bar * col_w - sx
            p.fillRect(QRectF(x0, self.ruler_h, col_w, H - self.ruler_h),
                       QColor(255, 255, 255, 16))
            px = self.header_w + (self._bar + (self._step + self._progress) / 16.0) * col_w - sx
            px = min(max(px, self.header_w), W - 1)
            p.setPen(QPen(QColor(255, 255, 255, 230), 2.2))
            p.drawLine(QPointF(px, 0), QPointF(px, H))
            p.restore()

        # vertical scrollbar (only when the rows don't fit)
        if self._vs_visible():
            p.fillRect(QRectF(W - SB_W, self.ruler_h, SB_W, H - self.ruler_h), QColor("#1b1e21"))
            top, th = self._vs_thumb()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(110, 118, 126, 170))
            p.drawRoundedRect(QRectF(W - SB_W + 2, top, SB_W - 4, th), 3, 3)


class PlusArea(QWidget):
    plusClicked = Signal()
    sideClicked = Signal()
    modeChanged = Signal(str)      # "keys" or "roll"
    viewChanged = Signal(str)      # "rack" or "playlist"
    mixerClicked = Signal()        # open / close the mixer window

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("plusArea")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(58)

        self.plus_btn = IconButton("plus", 50, 50, circle=True, filled=True)
        self.plus_btn.setParent(self)
        self.plus_btn.setToolTip("Add track")
        self.side_btn = IconButton("chevron_left", 50, 50, circle=True, filled=True)
        self.side_btn.setParent(self)
        self.side_btn.setToolTip("Samples browser")
        self.plus_btn.clicked.connect(self.plusClicked)
        self.side_btn.clicked.connect(self.sideClicked)

        self.keys_btn = QPushButton("Keys")
        self.keys_btn.setObjectName("small")
        self.keys_btn.setCheckable(True)
        self.keys_btn.setChecked(True)
        self.keys_btn.setFixedSize(64, 32)
        self.keys_btn.setParent(self)
        self.keys_btn.setFocusPolicy(Qt.NoFocus)
        self.keys_btn.setToolTip("Live piano keyboard")

        self.roll_btn = QPushButton("Roll")
        self.roll_btn.setObjectName("small")
        self.roll_btn.setCheckable(True)
        self.roll_btn.setFixedSize(64, 32)
        self.roll_btn.setParent(self)
        self.roll_btn.setFocusPolicy(Qt.NoFocus)
        self.roll_btn.setToolTip("Piano roll editor")

        self.mixer_btn = QPushButton("Mixer")
        self.mixer_btn.setObjectName("small")
        self.mixer_btn.setFixedSize(64, 32)
        self.mixer_btn.setParent(self)
        self.mixer_btn.setFocusPolicy(Qt.NoFocus)
        self.mixer_btn.setToolTip("Mixer window (F9)")
        self.mixer_btn.clicked.connect(self.mixerClicked)

        grp = QButtonGroup(self)
        grp.setExclusive(True)
        grp.addButton(self.keys_btn)
        grp.addButton(self.roll_btn)
        self.keys_btn.clicked.connect(lambda: self.modeChanged.emit("keys"))
        self.roll_btn.clicked.connect(lambda: self.modeChanged.emit("roll"))

        self.playlist_btn = QPushButton("Playlist")
        self.playlist_btn.setObjectName("small")
        self.playlist_btn.setCheckable(True)
        self.playlist_btn.setFixedSize(74, 32)
        self.playlist_btn.setParent(self)
        self.playlist_btn.setFocusPolicy(Qt.NoFocus)
        self.playlist_btn.setToolTip("Playlist: arrange patterns by bar")

        self.rack_btn = QPushButton("Rack")
        self.rack_btn.setObjectName("small")
        self.rack_btn.setCheckable(True)
        self.rack_btn.setChecked(True)
        self.rack_btn.setFixedSize(56, 32)
        self.rack_btn.setParent(self)
        self.rack_btn.setFocusPolicy(Qt.NoFocus)
        self.rack_btn.setToolTip("Channel rack: edit the active pattern")

        grp2 = QButtonGroup(self)
        grp2.setExclusive(True)
        grp2.addButton(self.playlist_btn)
        grp2.addButton(self.rack_btn)
        self.playlist_btn.clicked.connect(lambda: self.viewChanged.emit("playlist"))
        self.rack_btn.clicked.connect(lambda: self.viewChanged.emit("rack"))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cw = self.width()
        self.plus_btn.move(int((cw - self.plus_btn.width()) / 2),
                           int((self.height() - self.plus_btn.height()) / 2))
        self.side_btn.move(cw - self.side_btn.width() - 10,
                           int((self.height() - self.side_btn.height()) / 2))
        y = int((self.height() - 32) / 2)
        self.keys_btn.move(10, y)
        self.roll_btn.move(10 + 64 + 6, y)
        self.mixer_btn.move(10 + 64 + 6 + 64 + 6, y)
        right = cw - self.side_btn.width() - 10 - 8
        self.rack_btn.move(right - self.rack_btn.width(), y)
        self.playlist_btn.move(
            right - self.rack_btn.width() - 6 - self.playlist_btn.width(), y)

    def set_side_open(self, open_):
        self.side_btn.kind = "chevron_right" if open_ else "chevron_left"
        self.side_btn.update()