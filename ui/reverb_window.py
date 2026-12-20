"""Reverb editor: a window with rotary knobs, presets and a picture of the reverb tail.

Knobs:  drag up / down (hold Shift for fine control), mouse wheel, double-click = reset
        that knob to its default.
Graph:  the bright curve is how the tail fades (bass / mids), the dim curve is how the
        highs fade (Damp makes them die faster). The bar at the left is the dry sound.
        The numbers are estimates from the settings, not a measurement.

ReverbGraph(effect, interactive=False) is also the small read-only preview inside the
effect panel (click it to open the editor).
"""
import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

# average comb delay: (1116 + 1188 + ... + 1617) / 8 samples at 44.1 kHz
_PASS_S = 1378.0 / 44100.0

PARAMS = [
    # label, attribute, min, max, default, formatter
    ("Room", "room_size", 0.0, 1.0, 0.7, lambda v: f"{int(round(v * 100))}%"),
    ("Damp", "damping", 0.0, 1.0, 0.3, lambda v: f"{int(round(v * 100))}%"),
    ("Pre-delay", "pre_delay_ms", 0.0, 80.0, 15.0, lambda v: f"{int(round(v))} ms"),
    ("Wet", "wet", 0.0, 1.0, 0.35, lambda v: f"{int(round(v * 100))}%"),
    ("Dry", "dry", 0.0, 1.0, 1.0, lambda v: f"{int(round(v * 100))}%"),
]
PRESETS = [
    ("Ambience", dict(room_size=0.20, damping=0.30, pre_delay_ms=0.0, wet=0.20, dry=1.0)),
    ("Room", dict(room_size=0.40, damping=0.50, pre_delay_ms=5.0, wet=0.25, dry=1.0)),
    ("Plate", dict(room_size=0.60, damping=0.15, pre_delay_ms=0.0, wet=0.35, dry=1.0)),
    ("Hall", dict(room_size=0.78, damping=0.35, pre_delay_ms=20.0, wet=0.35, dry=1.0)),
    ("Cathedral", dict(room_size=0.93, damping=0.40, pre_delay_ms=35.0, wet=0.45, dry=0.9)),
]

BTN_STYLE = (
    "QPushButton { background: #2a2f3a; color: #e6e8ee; border: none; "
    "border-radius: 6px; padding: 0 14px; font-size: 12px; }"
    "QPushButton:hover { background: #3a4150; }"
    "QPushButton:checked { background: #5cf05c; color: #1c2023; font-weight: 600; }"
)


def decay_times(fx):
    """(seconds for the lows to fall 60 dB, same for the highs). Estimated from the feedback."""
    fb = max(1e-3, min(0.999, fx.feedback))
    hf = max(1e-3, min(0.999, fb * fx.damp2 / (1.0 + fx.damp1)))   # gain of the damping filter at Nyquist

    def rt(g):
        return _PASS_S * 60.0 / max(1e-3, -20.0 * math.log10(g))
    return rt(fb), rt(hf)


def _nice_step(span):
    for s in (0.1, 0.2, 0.5, 1.0, 2.0, 5.0):
        if span / s <= 8:
            return s
    return 5.0


class ReverbGraph(QWidget):
    clicked = Signal()            # (preview mode) the graph was clicked

    def __init__(self, effect, interactive=True, parent=None):
        super().__init__(parent)
        self.effect = effect
        self.interactive = interactive
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        if interactive:
            self.setMinimumSize(520, 190)

    def _plot(self):
        if self.interactive:
            return QRectF(14, 12, max(10, self.width() - 28), max(10, self.height() - 38))
        return QRectF(2, 2, max(10, self.width() - 4), max(10, self.height() - 4))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        fx = self.effect
        on = bool(getattr(fx, "enabled", True))
        p.fillRect(self.rect(), QColor("#1b1f22"))
        r = self._plot()

        rt_lo, rt_hi = decay_times(fx)
        pre = fx.pre_delay_ms / 1000.0
        tmax = max(1.0, min(14.0, pre + rt_lo * 1.1))
        left = r.left() + (16 if self.interactive else 8)         # room for the dry bar
        span = max(10.0, r.right() - left)
        X = lambda t: left + t / tmax * span
        Y = lambda a: r.bottom() - max(0.0, min(1.0, a)) * r.height()

        small = QFont(self.font())
        small.setPixelSize(10)
        p.setFont(small)

        # time grid
        step = _nice_step(tmax)
        t = 0.0
        while t <= tmax + 1e-9:
            x = X(t)
            p.setPen(QPen(QColor("#2a2f33"), 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            if self.interactive:
                p.setPen(QColor("#7d848b"))
                p.drawText(QRectF(x - 24, r.bottom() + 4, 48, 14), Qt.AlignCenter,
                           f"{t:g} s")
            t += step
        p.setPen(QPen(QColor("#4a5056"), 1))
        p.drawLine(QPointF(r.left(), r.bottom()), QPointF(r.right(), r.bottom()))

        col = QColor("#5cf05c") if on else QColor("#6d7379")

        # dry bar
        dry = QColor("#4dabf7") if on else QColor("#6d7379")
        p.setPen(Qt.NoPen)
        p.setBrush(dry)
        bh = max(0.0, min(1.0, fx.dry)) * r.height()
        p.drawRoundedRect(QRectF(r.left() + 2, r.bottom() - bh, 6, bh), 2, 2)

        # tails: amplitude falls 60 dB (x1000) over the decay time
        def curve(rt, level):
            path = QPainterPath()
            n = max(40, int(span / 2))
            path.moveTo(QPointF(X(0), Y(0)))
            path.lineTo(QPointF(X(pre), Y(0)))
            for k in range(n + 1):
                tt = pre + (tmax - pre) * k / n
                a = level * 10.0 ** (-3.0 * (tt - pre) / max(rt, 1e-3))
                path.lineTo(QPointF(X(tt), Y(a)))
            return path

        level = max(0.04, min(1.0, fx.wet))
        lo = curve(rt_lo, level)
        hi = curve(rt_hi, level)

        fill = QPainterPath(lo)
        fill.lineTo(QPointF(X(tmax), Y(0)))
        fill.lineTo(QPointF(X(0), Y(0)))
        fill.closeSubpath()
        fc = QColor(col)
        fc.setAlpha(40)
        p.save()
        p.setClipRect(QRectF(r.left(), r.top(), r.width() + 1, r.height() + 2))
        p.fillPath(fill, fc)
        dim = QColor(col)
        dim.setAlpha(120)
        pen = QPen(dim, 1.5, Qt.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(hi)
        p.setPen(QPen(col, 2 if self.interactive else 1.5))
        p.drawPath(lo)
        p.restore()

        if self.interactive:
            p.setPen(QColor("#c9cdd2"))
            p.drawText(QRectF(left + 8, r.top() + 4, 420, 14), Qt.AlignLeft,
                       f"Decay about {rt_lo:.1f} s   (highs {rt_hi:.1f} s)   "
                       f"Pre-delay {int(round(fx.pre_delay_ms))} ms")
            p.setPen(QColor("#7d848b"))
            p.drawText(QRectF(r.right() - 330, r.top() + 4, 326, 14), Qt.AlignRight,
                       "blue bar = dry   solid = lows / mids   dashed = highs")

    def mousePressEvent(self, e):
        if not self.interactive and e.button() == Qt.LeftButton:
            self.clicked.emit()


class Knob(QWidget):
    valueChanged = Signal(float)

    def __init__(self, label, vmin, vmax, default, fmt, parent=None):
        super().__init__(parent)
        self.label, self.vmin, self.vmax, self.default, self.fmt = label, vmin, vmax, default, fmt
        self._v = default
        self._drag = None
        self.setFixedSize(92, 110)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Drag up / down (Shift = fine). Wheel works too. Double-click to reset.")

    @property
    def value(self):
        return self._v

    def _frac(self):
        return (self._v - self.vmin) / max(1e-9, self.vmax - self.vmin)

    def set_value(self, v, emit=False):
        v = max(self.vmin, min(self.vmax, float(v)))
        if v != self._v:
            self._v = v
            self.update()
            if emit:
                self.valueChanged.emit(v)

    def _set_frac(self, f):
        self.set_value(self.vmin + max(0.0, min(1.0, f)) * (self.vmax - self.vmin), emit=True)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy, R = self.width() / 2.0, 44.0, 30.0
        box = QRectF(cx - R, cy - R, 2 * R, 2 * R)
        f = self._frac()
        # body
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#24272a"))
        p.drawEllipse(box.adjusted(7, 7, -7, -7))
        # track + value arc (270 degrees, gap at the bottom)
        p.setBrush(Qt.NoBrush)
        pen = QPen(QColor("#3a4046"), 4)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(box.adjusted(2, 2, -2, -2), 225 * 16, -270 * 16)
        if f > 0.001:
            pen = QPen(QColor("#5cf05c"), 4)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawArc(box.adjusted(2, 2, -2, -2), 225 * 16, int(-270 * 16 * f))
        # pointer
        a = math.radians(225.0 - 270.0 * f)
        p.setPen(QPen(QColor("#e6e8ee"), 2.5, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx + math.cos(a) * 8, cy - math.sin(a) * 8),
                   QPointF(cx + math.cos(a) * (R - 8), cy - math.sin(a) * (R - 8)))
        # texts
        vf = QFont(self.font())
        vf.setPixelSize(11)
        vf.setBold(True)
        p.setFont(vf)
        p.setPen(QColor("#ffffff"))
        p.drawText(QRectF(0, 80, self.width(), 14), Qt.AlignCenter, self.fmt(self._v))
        lf = QFont(self.font())
        lf.setPixelSize(11)
        p.setFont(lf)
        p.setPen(QColor("#aab0c4"))
        p.drawText(QRectF(0, 94, self.width(), 14), Qt.AlignCenter, self.label)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = (e.position().y(), self._frac())

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            y0, f0 = self._drag
            per = 600.0 if (e.modifiers() & Qt.ShiftModifier) else 150.0
            self._set_frac(f0 + (y0 - e.position().y()) / per)

    def mouseReleaseEvent(self, e):
        self._drag = None

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = None
            self.set_value(self.default, emit=True)

    def wheelEvent(self, e):
        ad = e.angleDelta().y()
        if not ad:
            e.ignore()
            return
        self._set_frac(self._frac() + ad / 120.0 * 0.02)
        e.accept()


class ReverbEditor(QWidget):
    """The reverb as its own window."""
    changed = Signal()

    def __init__(self, effect, title="", parent=None):
        super().__init__(parent, Qt.Window)
        self.effect = effect
        self.setObjectName("rvwin")
        self.setStyleSheet("QWidget#rvwin { background: #2d3135; } "
                           "QLabel { color: #aab0c4; background: transparent; }")
        self.set_title(title)
        self.resize(600, 440)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.on_btn = QPushButton("Reverb on")
        self.on_btn.setCheckable(True)
        self.on_btn.setChecked(bool(effect.enabled))
        self.on_btn.setFixedHeight(26)
        self.on_btn.setFocusPolicy(Qt.NoFocus)
        self.on_btn.setStyleSheet(BTN_STYLE)
        self.on_btn.toggled.connect(self._on_enable)
        top.addWidget(self.on_btn)
        top.addStretch(1)
        reset = QPushButton("Reset")
        reset.setFixedHeight(26)
        reset.setFocusPolicy(Qt.NoFocus)
        reset.setStyleSheet(BTN_STYLE)
        reset.setToolTip("Back to the default settings")
        reset.clicked.connect(lambda _=False: self._apply(dict((a, d) for _l, a, _lo, _hi, d, _f in PARAMS)))
        top.addWidget(reset)
        lay.addLayout(top)

        self.graph = ReverbGraph(effect)
        lay.addWidget(self.graph, 1)

        pre = QHBoxLayout()
        pre.setSpacing(8)
        pl = QLabel("Presets")
        pre.addWidget(pl)
        for name, vals in PRESETS:
            b = QPushButton(name)
            b.setFixedHeight(26)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(BTN_STYLE)
            b.clicked.connect(lambda _=False, v=vals: self._apply(v))
            pre.addWidget(b)
        pre.addStretch(1)
        lay.addLayout(pre)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch(1)
        self._knobs = {}
        for label, attr, lo, hi, default, fmt in PARAMS:
            k = Knob(label, lo, hi, default, fmt)
            k.valueChanged.connect(lambda v, a=attr: self._on_knob(a, v))
            self._knobs[attr] = k
            row.addWidget(k)
        row.addStretch(1)
        lay.addLayout(row)
        self._sync()

    def set_title(self, text):
        self.setWindowTitle("S-Studio - Reverb" + (f" - {text}" if text else ""))

    def _sync(self):
        for attr, k in self._knobs.items():
            k.set_value(getattr(self.effect, attr))
        self.on_btn.blockSignals(True)
        self.on_btn.setChecked(bool(self.effect.enabled))
        self.on_btn.blockSignals(False)
        self.graph.update()

    def _on_knob(self, attr, v):
        setattr(self.effect, attr, float(v))
        self.graph.update()
        self.changed.emit()

    def _apply(self, values):
        for attr, v in values.items():
            setattr(self.effect, attr, float(v))
        self._sync()
        self.changed.emit()

    def _on_enable(self, on):
        self.effect.enabled = bool(on)
        self.graph.update()
        self.changed.emit()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync()