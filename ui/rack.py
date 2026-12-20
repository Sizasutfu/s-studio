"""Channel rack: pattern chips + FL-style step rows for the active pattern."""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from engine import MAX_STEPS, STEPS, step_notes
from .dnd import paths_from_mime
from .icons import IconButton
from .theme import TRACK_COLORS

HEADER_H = 24
ROW_H = 48
MUTE_W = 26
STEPS_X = 176
VOL_W = 70
VIEW_STEPS = STEPS        # steps visible at once (one bar); longer patterns scroll sideways
HSB_H = 12                # height of the horizontal scrollbar strip


class PatternBar(QWidget):
    patternSelected = Signal(int)
    newPatternRequested = Signal()

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(12, 6, 12, 6)
        self._lay.setSpacing(6)
        self.rebuild()

    def rebuild(self):
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for i, p in enumerate(self.engine.patterns):
            btn = QPushButton(p.name)
            btn.setCheckable(True)
            btn.setChecked(i == self.engine.active_pattern)
            btn.setFocusPolicy(Qt.NoFocus)
            color = TRACK_COLORS[p.color_index % len(TRACK_COLORS)]
            btn.setStyleSheet(
                f"QPushButton {{ background:#2e3236; color:{color};"
                f" border:1px solid {color}; border-radius:6px;"
                f" padding:5px 14px; font-weight:600; font-size:12px; }}"
                f" QPushButton:checked {{ background:{color}; color:#1c2023; }}"
            )
            btn.setToolTip(f"Edit pattern {p.name}")
            btn.clicked.connect(lambda _=False, idx=i: self.patternSelected.emit(idx))
            self._lay.addWidget(btn)
        plus = QPushButton("＋")
        plus.setObjectName("small")
        plus.setFixedSize(34, 28)
        plus.setFocusPolicy(Qt.NoFocus)
        plus.setToolTip("New pattern")
        plus.clicked.connect(self.newPatternRequested)
        self._lay.addWidget(plus)
        self._lay.addStretch(1)


class ChannelRack(QWidget):
    trackSelected = Signal(int)
    samplesDropped = Signal(int, list)
    patternChanged = Signal()
    trackChanged = Signal(int)
    hscrollChanged = Signal(float)   # first visible step changed (kept in sync with the roll)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.selected = 0
        self._scroll = 0
        self._hscroll = 0.0         # first visible step (float)
        self._hsb_grab = None       # grab offset inside the horizontal thumb while dragging
        self._follow_bar = -1       # bar the playhead was last seen in (auto-scroll on change)
        self._hover = None
        self._drop_row = None
        self._drag_vol_row = None
        self._playing = False
        self._cur_step = 0
        self._progress = 0.0
        self._epoch_seen = -1

        self.setAcceptDrops(True)
        self.setMouseTracking(True)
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
        self._clamp_scroll()
        self.set_hscroll(self._hscroll)

    def set_selected(self, index):
        self.selected = index
        self.update()

    # ---------- geometry ----------
    def _steps_w(self):
        return max(80.0, self.width() - STEPS_X - VOL_W - 16)

    def _step_w(self):
        return self._steps_w() / float(VIEW_STEPS)

    # ---------- horizontal scrolling (long patterns) ----------
    def _view_steps(self):
        return self.engine.pattern_view_bars() * STEPS

    def _max_hscroll(self):
        return float(max(0, self._view_steps() - VIEW_STEPS))

    def hscroll(self):
        return self._hscroll

    def set_hscroll(self, v, emit=True):
        v = max(0.0, min(float(v), self._max_hscroll()))
        if abs(v - self._hscroll) > 1e-6:
            self._hscroll = v
            self.update()
            if emit:
                self.hscrollChanged.emit(v)

    def _hsb_rect(self):
        return QRectF(STEPS_X, self.height() - HSB_H, self._steps_w(), HSB_H)

    def _hthumb(self):
        """(left, width) of the horizontal scrollbar thumb, in widget x."""
        r = self._hsb_rect()
        total = float(max(VIEW_STEPS, self._view_steps()))
        tw = max(18.0, r.width() * VIEW_STEPS / total)
        mx = self._max_hscroll()
        left = r.left() + (r.width() - tw) * (self._hscroll / mx) if mx > 0 else r.left()
        return left, tw

    def _hsb_set_thumb_left(self, left):
        r = self._hsb_rect()
        _, tw = self._hthumb()
        span = r.width() - tw
        if span <= 0:
            return
        self.set_hscroll(max(0.0, min(1.0, (left - r.left()) / span)) * self._max_hscroll())

    def _col_at(self, x):
        return int((x - STEPS_X) / self._step_w() + self._hscroll)

    def _vol_x(self):
        return self.width() - VOL_W - 10

    def _content_h(self):
        return HEADER_H + max(1, len(self.engine.tracks)) * ROW_H

    def _max_scroll(self):
        return max(0, self._content_h() - (self.height() - HSB_H))

    def _clamp_scroll(self):
        self._scroll = max(0, min(self._scroll, self._max_scroll()))

    def _row_at(self, y):
        if y < HEADER_H or y >= self.height() - HSB_H:
            return None
        n = len(self.engine.tracks)
        row = int((y - HEADER_H + self._scroll) / ROW_H)
        return row if 0 <= row < n else None

    def _row_y(self, row):
        return HEADER_H + row * ROW_H - self._scroll

    # ---------- playhead ----------
    def update_playhead(self, step, playing, progress, epoch):
        if epoch != self._epoch_seen:
            self._epoch_seen = epoch
            self._cur_step = 0
            self._follow_bar = -1
        if playing and step is not None and step >= 0:
            bar = step // STEPS          # page to the playhead's bar whenever it enters a new one
            if bar != self._follow_bar:
                self._follow_bar = bar
                if not (self._hscroll <= step < self._hscroll + VIEW_STEPS):
                    self.set_hscroll(bar * STEPS)
        elif not playing:
            self._follow_bar = -1
        changed = (self._playing != playing
                   or (step is not None and step >= 0 and self._cur_step != step)
                   or abs(self._progress - progress) > 1e-3)
        self._playing = playing
        if playing and step is not None and step >= 0:
            self._cur_step = step
        self._progress = progress
        if changed:
            self.update()

    # ---------- mouse ----------
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pos = e.position()
        if pos.y() >= self.height() - HSB_H:                   # horizontal scrollbar
            r = self._hsb_rect()
            if r.left() <= pos.x() < r.right():
                left, tw = self._hthumb()
                if left <= pos.x() <= left + tw:
                    self._hsb_grab = pos.x() - left
                else:
                    self._hsb_grab = tw / 2.0
                    self._hsb_set_thumb_left(pos.x() - self._hsb_grab)
            return
        row = self._row_at(pos.y())
        if row is None:
            return
        tr = self.engine.tracks[row]
        x = pos.x()

        if x < MUTE_W:
            tr.mute = not tr.mute
            self.trackChanged.emit(row)
            self.update()
            return

        if x < STEPS_X:
            self.selected = row
            self.trackSelected.emit(row)
            self.engine.preview(row)
            self.update()
            return

        if x >= self._vol_x():
            self._drag_vol_row = row
            self._apply_vol_from_x(row, x)
            return

        if x >= STEPS_X + self._steps_w():
            return
        col = self._col_at(x)
        if not (0 <= col < MAX_STEPS):
            return
        entry = self.engine.get_step(row, col)
        currently_on = bool(step_notes(entry))
        self.engine.set_step(row, col, not currently_on)
        self.selected = row
        self.trackSelected.emit(row)
        if not currently_on and not self.engine.playing:
            self.engine.preview(row)
        self.patternChanged.emit()
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._hsb_grab is not None:
            self._hsb_set_thumb_left(pos.x() - self._hsb_grab)
            return
        if self._drag_vol_row is not None:
            self._apply_vol_from_x(self._drag_vol_row, pos.x())
            return
        row = self._row_at(pos.y())
        hover = None
        cursor = Qt.ArrowCursor
        if row is not None:
            x = pos.x()
            if STEPS_X <= x < self._vol_x():
                col = self._col_at(x)
                if 0 <= col < self._view_steps():
                    hover = (row, col)
                    cursor = Qt.PointingHandCursor
            elif x >= self._vol_x():
                cursor = Qt.SizeHorCursor
            elif x < STEPS_X:
                cursor = Qt.PointingHandCursor
        self.setCursor(cursor)
        if hover != self._hover:
            self._hover = hover
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_vol_row = None
            self._hsb_grab = None

    def leaveEvent(self, e):
        if self._hover is not None:
            self._hover = None
            self.update()

    def _apply_vol_from_x(self, row, x):
        vx = self._vol_x()
        frac = (x - vx) / float(VOL_W)
        frac = max(0.0, min(1.0, frac))
        self.engine.tracks[row].volume = frac
        self.trackChanged.emit(row)
        self.update()

    def wheelEvent(self, e):
        dx = e.angleDelta().x()
        delta = e.angleDelta().y()
        if dx or (delta and (e.modifiers() & Qt.ShiftModifier)):   # sideways: shift+wheel / swipe
            self.set_hscroll(self._hscroll - (dx or delta) / 120.0 * 8.0)
            e.accept()
            return
        if delta:
            self._scroll -= int(delta / 2)
            self._clamp_scroll()
            self.update()

    # ---------- drag & drop ----------
    def dragEnterEvent(self, e):
        if paths_from_mime(e.mimeData()):
            e.acceptProposedAction()
            self._drop_row = self._row_at(e.position().y())
            self.update()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if paths_from_mime(e.mimeData()):
            e.acceptProposedAction()
            row = self._row_at(e.position().y())
            if row != self._drop_row:
                self._drop_row = row
                self.update()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self._drop_row = None
        self.update()

    def dropEvent(self, e):
        paths = paths_from_mime(e.mimeData())
        row = self._row_at(e.position().y())
        self._drop_row = None
        self.update()
        if paths:
            e.acceptProposedAction()
            self.samplesDropped.emit(row if row is not None else 0, paths)

    # ---------- painting ----------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#2d3135"))

        step_w = self._step_w()
        pat = self.engine._pattern()
        self._hscroll = max(0.0, min(self._hscroll, self._max_hscroll()))   # pattern may have shrunk
        hs = self._hscroll
        first = int(hs)
        last = min(self._view_steps(), first + VIEW_STEPS + 2)     # exclusive
        steps_clip_x, steps_clip_w = STEPS_X, self._steps_w()

        # header step numbers
        p.fillRect(QRectF(0, 0, W, HEADER_H), QColor("#2a2e32"))
        f = QFont(self.font())
        f.setPixelSize(9)
        p.setFont(f)
        p.save()
        p.setClipRect(QRectF(steps_clip_x, 0, steps_clip_w, HEADER_H), Qt.IntersectClip)
        for s in range(first, last):
            cx = STEPS_X + (s - hs) * step_w + step_w / 2.0
            if self._playing and s == self._cur_step:
                p.setPen(QColor("#ffffff"))
            elif s % STEPS == 0:
                p.setPen(QColor("#5cf05c"))          # first step of each bar
            elif s % 4 == 0:
                p.setPen(QColor("#a9aeb4"))
            else:
                p.setPen(QColor("#6f757c"))
            p.drawText(QRectF(cx - 10, 0, 20, HEADER_H), Qt.AlignCenter, str(s + 1))
        for s in range(first - first % 4, last + 1, 4):
            x = STEPS_X + (s - hs) * step_w
            p.setPen(QPen(QColor("#5a6168") if s % STEPS == 0 else QColor("#3c4146"), 1))
            p.drawLine(QPointF(x, 0), QPointF(x, HEADER_H))
        p.restore()

        p.save()
        p.setClipRect(QRectF(0, HEADER_H, W, H - HEADER_H - HSB_H))

        for i, tr in enumerate(self.engine.tracks):
            y = self._row_y(i)
            if y + ROW_H < HEADER_H or y > H:
                continue
            selected = (i == self.selected)
            row_bg = QColor("#33383c") if selected else (
                QColor("#2f3337") if i % 2 else QColor("#2b2f33"))
            p.fillRect(QRectF(0, y, W, ROW_H), row_bg)

            p.save()
            p.setClipRect(QRectF(steps_clip_x, y, steps_clip_w, ROW_H), Qt.IntersectClip)
            for g in range(first // 4, last // 4 + 1):
                if g % 2 == 1:
                    gx = STEPS_X + (g * 4 - hs) * step_w
                    p.fillRect(QRectF(gx, y, 4 * step_w, ROW_H), QColor(255, 255, 255, 8))
            p.restore()

            # mute LED
            cx = MUTE_W / 2.0
            cy = y + ROW_H / 2.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#4a4f55") if tr.mute else QColor("#5cf05c"))
            p.drawEllipse(QPointF(cx, cy), 5.5, 5.5)

            # icon
            s_size = 28.0
            ix = MUTE_W + 4.0
            iy = y + (ROW_H - s_size) / 2.0
            icon_rect = QRectF(ix, iy, s_size, s_size)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#5cf05c") if selected else QColor("#1b1f22"))
            p.drawRoundedRect(icon_rect, 6, 6)
            p.setBrush(QColor("#1b1f22") if selected else
                       QColor(TRACK_COLORS[i % len(TRACK_COLORS)]))
            inner = icon_rect.adjusted(6, 6, -6, -6)
            bw = inner.width() / 4.0
            for k, frac in enumerate([0.45, 0.95, 0.7, 0.35]):
                bh = inner.height() * frac
                bx = inner.left() + k * bw + bw * 0.15
                p.drawRoundedRect(QRectF(bx, inner.bottom() - bh, bw * 0.7, bh), 1.5, 1.5)

            # name
            name_x = ix + s_size + 8
            name_w = STEPS_X - name_x - 8
            nf = QFont(self.font())
            nf.setPixelSize(11)
            if selected:
                nf.setBold(True)
            if tr.mute:
                nf.setStrikeOut(True)
            p.setFont(nf)
            p.setPen(QColor("#eef1f4") if selected else
                     QColor("#6d7379") if tr.mute else QColor("#a9aeb4"))
            elided = p.fontMetrics().elidedText(tr.name, Qt.ElideRight, int(name_w))
            p.drawText(QRectF(name_x, y, name_w, ROW_H),
                       Qt.AlignVCenter | Qt.AlignLeft, elided)

            # steps
            p.save()
            p.setClipRect(QRectF(steps_clip_x, y, steps_clip_w, ROW_H), Qt.IntersectClip)
            for s in range(first, last):
                entry = self.engine.get_step(i, s)
                notes = step_notes(entry)
                on = bool(notes)
                cell = QRectF(STEPS_X + (s - hs) * step_w + 2.5, y + 7,
                              step_w - 5, ROW_H - 14)
                if on:
                    color = QColor("#5cf05c") if not tr.mute else QColor("#3f7d44")
                    p.setPen(Qt.NoPen)
                    p.setBrush(color)
                    p.drawRoundedRect(cell, 4, 4)
                    if isinstance(entry, list):
                        p.setBrush(QColor("#1b1f22") if not tr.mute else QColor("#2a4a2c"))
                        for semis, vel in notes:
                            frac = max(0.0, min(1.0, semis / 29.0))
                            cy2 = cell.bottom() - cell.height() * frac
                            p.drawEllipse(QPointF(cell.center().x(), cy2), 2.2, 2.2)
                else:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#1f2327"))
                    p.drawRoundedRect(cell, 4, 4)

            if self._hover and self._hover[0] == i:
                s = self._hover[1]
                cell = QRectF(STEPS_X + (s - hs) * step_w + 2.5, y + 7,
                              step_w - 5, ROW_H - 14)
                p.setPen(QPen(QColor(255, 255, 255, 140), 1.2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(cell, 4, 4)

            # bar lines
            p.setPen(QPen(QColor(255, 255, 255, 28), 1))
            for b in range(first - first % STEPS, last + 1, STEPS):
                bx = STEPS_X + (b - hs) * step_w
                p.drawLine(QPointF(bx, y), QPointF(bx, y + ROW_H))
            p.restore()

            if self._drop_row == i:
                p.setPen(QPen(QColor("#5cf05c"), 2))
                p.setBrush(QColor(92, 240, 92, 24))
                p.drawRect(QRectF(0, y, W, ROW_H))

            # volume
            vx = self._vol_x()
            vy = y + ROW_H / 2.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#1f2327"))
            p.drawRoundedRect(QRectF(vx, vy - 2.5, VOL_W, 5), 2.5, 2.5)
            frac = max(0.0, min(1.0, tr.volume))
            if frac > 0.01:
                p.setBrush(QColor("#5cf05c"))
                p.drawRoundedRect(QRectF(vx, vy - 2.5, VOL_W * frac, 5), 2.5, 2.5)
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(vx + VOL_W * frac, vy), 5.0, 5.0)

            p.setPen(QPen(QColor("#262a2d"), 1))
            p.drawLine(QPointF(0, y + ROW_H), QPointF(W, y + ROW_H))

        if self._playing:
            cur = max(0, self._cur_step)
            p.save()
            p.setClipRect(QRectF(steps_clip_x, HEADER_H, steps_clip_w, H - HEADER_H - HSB_H),
                          Qt.IntersectClip)
            px0 = STEPS_X + (cur - hs) * step_w
            p.fillRect(QRectF(px0, HEADER_H, step_w, H - HEADER_H),
                       QColor(255, 255, 255, 18))
            px = STEPS_X + (cur + self._progress - hs) * step_w
            p.setPen(QPen(QColor(255, 255, 255, 220), 2.0))
            p.drawLine(QPointF(px, HEADER_H), QPointF(px, H))
            p.restore()

        p.restore()

        # horizontal scrollbar (pattern length): bar ticks + draggable thumb
        sb = self._hsb_rect()
        p.fillRect(QRectF(0, sb.top(), W, HSB_H), QColor("#2d3135"))
        p.fillRect(sb, QColor("#1b1e21"))
        total = float(max(VIEW_STEPS, self._view_steps()))
        used = pat.used_bars() if pat is not None else 0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(92, 240, 92, 150))
        for b in range(used):                                   # bars that hold notes
            p.drawRect(QRectF(sb.left() + b * STEPS / total * sb.width() + 1, sb.bottom() - 2,
                              max(1.0, STEPS / total * sb.width() - 2), 2))
        tl, tw = self._hthumb()
        p.setBrush(QColor(110, 118, 126, 150))
        p.drawRoundedRect(QRectF(tl, sb.top() + 2, tw, HSB_H - 4), 3, 3)

        p.setPen(QPen(QColor("#3f4449"), 1))
        p.drawLine(QPointF(0, HEADER_H), QPointF(W, HEADER_H))


class RackView(QWidget):
    """Pattern chips on top + channel rack below."""

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.pattern_bar = PatternBar(engine)
        v.addWidget(self.pattern_bar)
        self.rack = ChannelRack(engine)
        v.addWidget(self.rack, 1)