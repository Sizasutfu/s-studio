"""EQ editor: a window with an interactive frequency-response graph and per-band controls.

Graph:  drag a band's dot to change its frequency (left/right) and gain (up/down);
        mouse wheel over a dot changes its Q (width); double-click or right-click a dot
        to switch that band on / off.
Below:  exact numbers for every band (type them or use the arrows).

EqGraph(effect, interactive=False) is also used as the small read-only preview inside the
effect panel (click it to open the editor).
"""
import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from effects import Eq

BAND_COLORS = ["#ff6b6b", "#ffa94d", "#5cf05c", "#4dabf7", "#b197fc"]
F_MIN, F_MAX = 20.0, 20000.0
FREQ_LINES = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
HIT_R = 14.0

BTN_STYLE = (
    "QPushButton { background: #2a2f3a; color: #e6e8ee; border: none; "
    "border-radius: 6px; padding: 0 14px; font-size: 12px; }"
    "QPushButton:hover { background: #3a4150; }"
    "QPushButton:checked { background: #5cf05c; color: #1c2023; font-weight: 600; }"
)
SPIN_STYLE = (
    "QDoubleSpinBox { background: #1c2023; color: #e6e8ee; border: 1px solid #343a40; "
    "border-radius: 4px; padding: 2px 4px; }"
)


def _fmt_freq(f):
    return f"{f / 1000.0:.2f} kHz" if f >= 1000 else f"{f:.0f} Hz"


def _fmt_axis(f):
    return f"{int(f // 1000)}k" if f >= 1000 else str(int(f))


class EqGraph(QWidget):
    edited = Signal()              # a band was changed by the mouse
    bandSelected = Signal(int)
    clicked = Signal()             # (preview mode) the graph was clicked

    def __init__(self, effect, interactive=True, parent=None):
        super().__init__(parent)
        self.effect = effect
        self.interactive = interactive
        self.selected = 2
        self._drag = None
        self._hover = -1
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        if interactive:
            self.setMouseTracking(True)
            self.setMinimumSize(520, 280)

    # ---------- geometry ----------
    def _plot(self):
        if self.interactive:
            return QRectF(40, 12, max(10, self.width() - 54), max(10, self.height() - 38))
        return QRectF(2, 2, max(10, self.width() - 4), max(10, self.height() - 4))

    def _x(self, f):
        r = self._plot()
        return r.left() + math.log(max(f, F_MIN) / F_MIN) / math.log(F_MAX / F_MIN) * r.width()

    def _f(self, x):
        r = self._plot()
        t = max(0.0, min(1.0, (x - r.left()) / r.width()))
        return F_MIN * (F_MAX / F_MIN) ** t

    def _y(self, db):
        r = self._plot()
        R = Eq.MAX_DB
        return r.top() + (1.0 - (db + R) / (2.0 * R)) * r.height()

    def _db(self, y):
        r = self._plot()
        R = Eq.MAX_DB
        t = max(0.0, min(1.0, (y - r.top()) / r.height()))
        return (1.0 - t) * 2.0 * R - R

    def _node(self, i):
        b = self.effect.bands[i]
        return QPointF(self._x(b["freq"]), self._y(b["gain"]))

    def _band_at(self, pos):
        best, bd = -1, HIT_R
        for i in range(len(self.effect.bands)):
            n = self._node(i)
            d = math.hypot(n.x() - pos.x(), n.y() - pos.y())
            if d <= bd:
                best, bd = i, d
        return best

    # ---------- painting ----------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        eff = self.effect
        on = bool(getattr(eff, "enabled", True))
        p.fillRect(self.rect(), QColor("#1b1f22"))
        r = self._plot()

        # grid
        small = QFont(self.font())
        small.setPixelSize(10)
        p.setFont(small)
        for f in FREQ_LINES:
            x = self._x(f)
            p.setPen(QPen(QColor("#2a2f33"), 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            if self.interactive:
                p.setPen(QColor("#7d848b"))
                p.drawText(QRectF(x - 20, r.bottom() + 4, 40, 14), Qt.AlignCenter, _fmt_axis(f))
        step = 6 if self.interactive else 12
        db = -Eq.MAX_DB
        while db <= Eq.MAX_DB + 1e-6:
            y = self._y(db)
            p.setPen(QPen(QColor("#4a5056") if abs(db) < 1e-6 else QColor("#2a2f33"), 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            if self.interactive:
                p.setPen(QColor("#7d848b"))
                p.drawText(QRectF(0, y - 7, r.left() - 5, 14), Qt.AlignRight | Qt.AlignVCenter,
                           f"{int(db):+d}" if db else "0")
            db += step

        # response curve
        n = max(60, int(r.width() / 2))
        freqs = [F_MIN * (F_MAX / F_MIN) ** (k / (n - 1.0)) for k in range(n)]
        resp = eff.response_db(freqs)
        path = QPainterPath()
        zero = self._y(0.0)
        for k in range(n):
            pt = QPointF(r.left() + r.width() * k / (n - 1.0),
                         max(r.top(), min(r.bottom(), self._y(float(resp[k])))))
            if k == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        fill = QPainterPath(path)
        fill.lineTo(QPointF(r.right(), zero))
        fill.lineTo(QPointF(r.left(), zero))
        fill.closeSubpath()
        col = QColor("#5cf05c") if on else QColor("#6d7379")
        fc = QColor(col)
        fc.setAlpha(46)
        p.save()
        p.setClipRect(r)
        p.fillPath(fill, fc)
        p.setPen(QPen(col, 2 if self.interactive else 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.restore()

        # band nodes
        if self.interactive:
            for i, b in enumerate(eff.bands):
                c = QColor(BAND_COLORS[i % len(BAND_COLORS)])
                node = self._node(i)
                if i == self.selected or i == self._hover:
                    ring = QColor(c)
                    ring.setAlpha(70)
                    p.setPen(Qt.NoPen)
                    p.setBrush(ring)
                    p.drawEllipse(node, 12, 12)
                if b["on"]:
                    p.setPen(QPen(QColor("#1b1f22"), 2))
                    p.setBrush(c)
                else:
                    p.setPen(QPen(QColor("#6d7379"), 2))
                    p.setBrush(QColor("#1b1f22"))
                p.drawEllipse(node, 6, 6)
                p.setPen(QColor("#1b1f22") if b["on"] else QColor("#6d7379"))
                nf = QFont(self.font())
                nf.setPixelSize(8)
                nf.setBold(True)
                p.setFont(nf)
                p.drawText(QRectF(node.x() - 6, node.y() - 6, 12, 12), Qt.AlignCenter, str(i + 1))

            # readout for the selected band
            b = eff.bands[self.selected]
            p.setFont(small)
            p.setPen(QColor("#c9cdd2"))
            p.drawText(QRectF(r.left() + 8, r.top() + 4, 300, 14), Qt.AlignLeft,
                       f"{Eq.BAND_NAMES[self.selected]}:  {_fmt_freq(b['freq'])}   "
                       f"{b['gain']:+.1f} dB   Q {b['q']:.2f}" + ("" if b["on"] else "   (off)"))

    # ---------- mouse ----------
    def _set_band(self, i, **kw):
        b = self.effect.bands[i]
        b.update(kw)
        self.effect._clamp(b)

    def _toggle(self, i):
        b = self.effect.bands[i]
        b["on"] = not b["on"]
        self.edited.emit()
        self.update()

    def mousePressEvent(self, e):
        if not self.interactive:
            if e.button() == Qt.LeftButton:
                self.clicked.emit()
            return
        i = self._band_at(e.position())
        if i < 0:
            return
        self.selected = i
        self.bandSelected.emit(i)
        if e.button() == Qt.RightButton:
            self._toggle(i)
        elif e.button() == Qt.LeftButton:
            self._drag = i
        self.update()

    def mouseDoubleClickEvent(self, e):
        if not self.interactive:
            return
        i = self._band_at(e.position())
        if i >= 0 and e.button() == Qt.LeftButton:
            self._drag = None
            self._toggle(i)

    def mouseMoveEvent(self, e):
        if not self.interactive:
            return
        if self._drag is not None:
            pos = e.position()
            self._set_band(self._drag, freq=self._f(pos.x()), gain=self._db(pos.y()))
            self.edited.emit()
            self.update()
        else:
            h = self._band_at(e.position())
            if h != self._hover:
                self._hover = h
                self.setCursor(Qt.PointingHandCursor if h >= 0 else Qt.ArrowCursor)
                self.update()

    def mouseReleaseEvent(self, e):
        self._drag = None

    def leaveEvent(self, e):
        if self._hover != -1:
            self._hover = -1
            self.update()

    def wheelEvent(self, e):
        if not self.interactive:
            e.ignore()
            return
        i = self._band_at(e.position())
        if i < 0:
            i = self.selected
        ad = e.angleDelta().y()
        if not ad:
            e.ignore()
            return
        b = self.effect.bands[i]
        self._set_band(i, q=b["q"] * (1.12 ** (ad / 120.0)))
        self.selected = i
        self.edited.emit()
        self.update()
        e.accept()


class EqEditor(QWidget):
    """The EQ as its own window."""
    changed = Signal()

    def __init__(self, effect, title="", parent=None):
        super().__init__(parent, Qt.Window)
        self.effect = effect
        self.setObjectName("eqwin")
        self.setStyleSheet("QWidget#eqwin { background: #2d3135; } "
                           "QLabel { color: #aab0c4; background: transparent; }")
        self.set_title(title)
        self.resize(640, 470)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.on_btn = QPushButton("EQ on")
        self.on_btn.setCheckable(True)
        self.on_btn.setChecked(bool(effect.enabled))
        self.on_btn.setFixedHeight(26)
        self.on_btn.setFocusPolicy(Qt.NoFocus)
        self.on_btn.setStyleSheet(BTN_STYLE)
        self.on_btn.toggled.connect(self._on_enable)
        top.addWidget(self.on_btn)
        hint = QLabel("Drag a dot to set frequency and gain. Wheel = width (Q). "
                      "Double-click a dot = band on / off.")
        top.addWidget(hint, 1)
        reset = QPushButton("Reset")
        reset.setFixedHeight(26)
        reset.setFocusPolicy(Qt.NoFocus)
        reset.setStyleSheet(BTN_STYLE)
        reset.setToolTip("Flatten all bands")
        reset.clicked.connect(lambda _=False: self._reset())
        top.addWidget(reset)
        lay.addLayout(top)

        self.graph = EqGraph(effect)
        self.graph.edited.connect(self._on_graph_edited)
        self.graph.bandSelected.connect(lambda _i: self.graph.update())
        lay.addWidget(self.graph, 1)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self._spins = []
        for c, name in enumerate(("Freq", "Gain", "Q")):
            lbl = QLabel(name)
            lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            grid.addWidget(lbl, c + 1, 0)
        for i, b in enumerate(effect.bands):
            head = QLabel(f"{i + 1}  {Eq.BAND_NAMES[i]}")
            head.setAlignment(Qt.AlignCenter)
            head.setStyleSheet(f"color: {BAND_COLORS[i % len(BAND_COLORS)]}; "
                               "font-weight: 600; background: transparent;")
            grid.addWidget(head, 0, i + 1)
            fs = self._spin(Eq.MIN_HZ, Eq.MAX_HZ, 0, 10.0, " Hz")
            gs = self._spin(-Eq.MAX_DB, Eq.MAX_DB, 1, 0.5, " dB")
            qs = self._spin(Eq.MIN_Q, Eq.MAX_Q, 2, 0.1, "")
            for row, (sp, key) in enumerate(((fs, "freq"), (gs, "gain"), (qs, "q"))):
                sp.valueChanged.connect(lambda v, i=i, k=key: self._on_spin(i, k, v))
                grid.addWidget(sp, row + 1, i + 1)
            self._spins.append((fs, gs, qs))
        grid.setColumnStretch(0, 0)
        for i in range(len(effect.bands)):
            grid.setColumnStretch(i + 1, 1)
        lay.addLayout(grid)
        self._sync()

    @staticmethod
    def _spin(lo, hi, decimals, step, suffix):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSingleStep(step)
        s.setSuffix(suffix)
        s.setKeyboardTracking(False)
        s.setAlignment(Qt.AlignCenter)
        s.setStyleSheet(SPIN_STYLE)
        return s

    def set_title(self, text):
        self.setWindowTitle("S-Studio - EQ" + (f" - {text}" if text else ""))

    def _sync(self):
        """Pull every number from the effect into the spin boxes."""
        for b, spins in zip(self.effect.bands, self._spins):
            for sp, key in zip(spins, ("freq", "gain", "q")):
                sp.blockSignals(True)
                sp.setValue(b[key])
                sp.blockSignals(False)
        self.on_btn.blockSignals(True)
        self.on_btn.setChecked(bool(self.effect.enabled))
        self.on_btn.blockSignals(False)

    def _on_graph_edited(self):
        self._sync()
        self.changed.emit()

    def _on_spin(self, i, key, v):
        b = self.effect.bands[i]
        b[key] = float(v)
        self.graph.selected = i
        self.graph.update()
        self.changed.emit()

    def _on_enable(self, on):
        self.effect.enabled = bool(on)
        self.graph.update()
        self.changed.emit()

    def _reset(self):
        self.effect.reset_bands()
        self._sync()
        self.graph.update()
        self.changed.emit()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync()