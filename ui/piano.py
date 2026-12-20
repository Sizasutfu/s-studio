"""On-screen piano keyboard (C1..C8) with pitched preview.

Only ~18 white keys are shown at a time; scroll sideways to reach other octaves:
  - drag the strip at the top of the keyboard (works with touch too)
  - mouse wheel / trackpad swipe
  - right- or middle-button drag on the keys
Left-drag on the keys still glides across notes.
"""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

LOW_MIDI = 24             # C1
HIGH_MIDI = 108           # C8
START_MIDI = 60           # C4 is at the left edge when the app opens
VISIBLE_WHITES = 18       # white keys on screen at once
NAV_H = 16                # height of the scroll strip at the top

WHITE_PCS = {0, 2, 4, 5, 7, 9, 11}
NOTE_NAMES = {0: "C", 2: "D", 4: "E", 5: "F", 7: "G", 9: "A", 11: "B"}


class PianoKeyboard(QWidget):
    noteOn = Signal(int)
    noteOff = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(100)        # height is set by the bottom panel (drag / full size)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setToolTip("Scroll: drag the top strip, mouse wheel / swipe, or right-drag the keys.")
        self._pressed = set()
        self._last_pressed = None
        self._pan = None            # (start x, start offset) while right/middle-dragging
        self._nav_drag = False

        self.whites = []        # (midi, label)
        self.black_keys = []    # (midi, boundary position in white-key units)
        index_of = {}
        for midi in range(LOW_MIDI, HIGH_MIDI + 1):
            pc = midi % 12
            if pc in WHITE_PCS:
                index_of[midi] = len(self.whites)
                label = f"C{midi // 12 - 1}" if pc == 0 else NOTE_NAMES[pc]
                self.whites.append((midi, label))
            else:
                self.black_keys.append((midi, index_of[midi - 1] + 1))
        self.white_count = len(self.whites)
        self.visible = min(VISIBLE_WHITES, self.white_count)
        self.offset = 0.0           # first visible white key (in white-key units)
        self._set_offset(index_of.get(START_MIDI, 0))

    # ---------- scrolling ----------
    def _max_offset(self):
        return max(0.0, float(self.white_count - self.visible))

    def _set_offset(self, v):
        v = max(0.0, min(float(v), self._max_offset()))
        if abs(v - self.offset) > 1e-6:
            self.offset = v
            self.update()

    def _nav_to(self, x):
        """Centre the visible window on strip position x."""
        track_w = max(1.0, self.width() - 8.0)
        frac = (x - 4.0) / track_w
        self._set_offset(frac * self.white_count - self.visible / 2.0)

    # ---------- geometry ----------
    def _geom(self):
        return self.width() / float(self.visible), float(max(1, self.height() - NAV_H))

    def _black_rect(self, units, w, h):
        bw = w * 0.62
        bh = h * 0.62
        return QRectF((units - self.offset) * w - bw / 2.0, 0, bw, bh)

    def _hit(self, pos):
        w, h = self._geom()
        p = QPointF(pos.x(), pos.y() - NAV_H)
        for midi, units in self.black_keys:
            if self._black_rect(units, w, h).contains(p):
                return midi
        idx = int(p.x() / w + self.offset)
        idx = max(0, min(self.white_count - 1, idx))
        return self.whites[idx][0]

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._set_offset(self.offset)

    # ---------- notes ----------
    def _release_last(self):
        if self._last_pressed is not None:
            m = self._last_pressed
            self._pressed.discard(m)
            self._last_pressed = None
            self.update()
            self.noteOff.emit(m)

    def _press_midi(self, midi):
        if midi is None or midi == self._last_pressed:
            return
        if self._last_pressed is not None:
            self._release_last()
        self._last_pressed = midi
        self._pressed.add(midi)
        self.update()
        self.noteOn.emit(midi)

    # ---------- mouse ----------
    def mousePressEvent(self, e):
        pos = e.position()
        if e.button() in (Qt.RightButton, Qt.MiddleButton):
            self._pan = (pos.x(), self.offset)
            self.setCursor(Qt.ClosedHandCursor)
            return
        if e.button() != Qt.LeftButton:
            return
        if pos.y() < NAV_H:
            self._nav_drag = True
            self._nav_to(pos.x())
            return
        self._press_midi(self._hit(pos))

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._pan is not None:
            x0, o0 = self._pan
            self._set_offset(o0 - (pos.x() - x0) / self._geom()[0])
            return
        if self._nav_drag:
            self._nav_to(pos.x())
            return
        if e.buttons() & Qt.LeftButton:
            if pos.y() >= NAV_H:
                midi = self._hit(pos)
                if midi != self._last_pressed:
                    self._press_midi(midi)
            return
        self.setCursor(Qt.SizeHorCursor if pos.y() < NAV_H else Qt.PointingHandCursor)

    def mouseReleaseEvent(self, e):
        if e.button() in (Qt.RightButton, Qt.MiddleButton):
            self._pan = None
            self.setCursor(Qt.PointingHandCursor)
        elif e.button() == Qt.LeftButton:
            self._nav_drag = False
            self._release_last()

    def wheelEvent(self, e):
        px = e.pixelDelta()
        if not px.isNull():
            d = px.x() if abs(px.x()) > abs(px.y()) else px.y()
            self._set_offset(self.offset - d / self._geom()[0])
        else:
            ad = e.angleDelta()
            d = ad.x() if abs(ad.x()) > abs(ad.y()) else ad.y()
            if d == 0:
                e.ignore()
                return
            self._set_offset(self.offset - d / 120.0 * 2.5)
        e.accept()

    # ---------- painting ----------
    def _paint_nav(self, p):
        W = self.width()
        p.fillRect(QRectF(0, 0, W, NAV_H), QColor("#1b1e21"))
        track = QRectF(4, 4, max(1.0, W - 8.0), NAV_H - 8)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#2a2f3a"))
        p.drawRoundedRect(track, 3, 3)
        p.setPen(QPen(QColor("#4c5258"), 1))
        for i, (midi, _) in enumerate(self.whites):
            if midi % 12 == 0:
                x = track.left() + track.width() * i / float(self.white_count)
                p.drawLine(QPointF(x, track.top()), QPointF(x, track.bottom()))
        x0 = track.left() + track.width() * self.offset / float(self.white_count)
        wv = track.width() * self.visible / float(self.white_count)
        p.setPen(QPen(QColor("#5cf05c"), 1))
        p.setBrush(QColor(92, 240, 92, 90))
        p.drawRoundedRect(QRectF(x0, 2, wv, NAV_H - 4), 3, 3)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#24272a"))
        self._paint_nav(p)
        p.translate(0, NAV_H)
        w, h = self._geom()

        first = max(0, int(self.offset))
        last = min(self.white_count - 1, int(self.offset + self.visible) + 1)

        # white keys
        for i in range(first, last + 1):
            midi, label = self.whites[i]
            x = (i - self.offset) * w
            r = QRectF(x + 0.75, 0, w - 1.5, h)
            pressed = midi in self._pressed
            grad = QLinearGradient(r.topLeft(), r.bottomLeft())
            if pressed:
                grad.setColorAt(0, QColor("#7df77d"))
                grad.setColorAt(1, QColor("#58e858"))
            else:
                grad.setColorAt(0, QColor("#e6e9ed"))
                grad.setColorAt(1, QColor("#d3d7dc"))
            p.setPen(Qt.NoPen)
            p.setBrush(grad)
            p.drawRect(r)

            if midi % 12 == 0:      # green root marker on C keys
                p.setBrush(QColor("#5cf05c"))
                p.drawRect(QRectF(r.left(), h - 4, r.width(), 4))

            p.setPen(QColor("#1e2226") if pressed else QColor("#878d93"))
            f = QFont(self.font())
            f.setPixelSize(11)
            p.setFont(f)
            p.drawText(QRectF(r.left() + 4, h - 20, r.width() - 6, 14),
                       Qt.AlignLeft | Qt.AlignVCenter, label)

        # black keys
        for midi, units in self.black_keys:
            if units < self.offset - 1 or units > self.offset + self.visible + 1:
                continue
            r = self._black_rect(units, w, h)
            pressed = midi in self._pressed
            path = QPainterPath()
            rad = 4.0
            path.moveTo(r.left(), r.top())
            path.lineTo(r.right(), r.top())
            path.lineTo(r.right(), r.bottom() - rad)
            path.quadTo(r.right(), r.bottom(), r.right() - rad, r.bottom())
            path.lineTo(r.left() + rad, r.bottom())
            path.quadTo(r.left(), r.bottom(), r.left(), r.bottom() - rad)
            path.closeSubpath()

            grad = QLinearGradient(r.topLeft(), r.bottomLeft())
            if pressed:
                grad.setColorAt(0, QColor("#5cf05c"))
                grad.setColorAt(1, QColor("#36a836"))
            else:
                grad.setColorAt(0, QColor("#3a3f44"))
                grad.setColorAt(0.5, QColor("#282c30"))
                grad.setColorAt(1, QColor("#191c1f"))
            p.setPen(Qt.NoPen)
            p.setBrush(grad)
            p.drawPath(path)

            p.setPen(QPen(QColor(255, 255, 255, 18), 1))
            p.drawLine(QPointF(r.left() + 1, r.top() + 1),
                       QPointF(r.left() + 1, r.bottom() - rad))