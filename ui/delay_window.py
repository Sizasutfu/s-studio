"""Delay editor: a window with rotary knobs, presets, tap tempo and a picture of the echoes.

Knobs:  drag up / down (hold Shift for fine control), mouse wheel, double-click = reset
        that knob to its default.
Tap:    click "Tap tempo" in time with the music (two or more taps) to set the delay time.
Graph:  every bar is one echo: how far along it sits is when you hear it, how tall it is
        is how loud. Feedback sets how fast they fade, Tone makes the later ones darker.
        The blue bar at the left is the dry sound.

DelayGraph(effect, interactive=False) is also the small read-only preview inside the
effect panel (click it to open the editor).
"""
import time

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from .reverb_window import Knob

PARAMS = [
    # label, attribute, min, max, default, formatter
    ("Time", "time_ms", 20.0, 1000.0, 350.0, lambda v: f"{int(round(v))} ms"),
    ("Feedback", "feedback", 0.0, 0.9, 0.4, lambda v: f"{int(round(v * 100))}%"),
    ("Tone", "tone", 0.0, 1.0, 0.3, lambda v: f"{int(round(v * 100))}%"),
    ("Wet", "wet", 0.0, 1.0, 0.35, lambda v: f"{int(round(v * 100))}%"),
    ("Dry", "dry", 0.0, 1.0, 1.0, lambda v: f"{int(round(v * 100))}%"),
]
PRESETS = [
    ("Slapback", dict(time_ms=90.0, feedback=0.12, tone=0.20, wet=0.30, dry=1.0)),
    ("Echo", dict(time_ms=350.0, feedback=0.40, tone=0.30, wet=0.35, dry=1.0)),
    ("Long", dict(time_ms=600.0, feedback=0.50, tone=0.50, wet=0.35, dry=1.0)),
    ("Dub", dict(time_ms=450.0, feedback=0.70, tone=0.60, wet=0.45, dry=1.0)),
    ("Ambient", dict(time_ms=750.0, feedback=0.60, tone=0.70, wet=0.40, dry=0.9)),
]

BTN_STYLE = (
    "QPushButton { background: #2a2f3a; color: #e6e8ee; border: none; "
    "border-radius: 6px; padding: 0 14px; font-size: 12px; }"
    "QPushButton:hover { background: #3a4150; }"
    "QPushButton:checked { background: #5cf05c; color: #1c2023; font-weight: 600; }"
)

_BG = QColor("#1b1f22")
_AUDIBLE = 0.01          # echoes quieter than this (-40 dB) are not drawn


def _mix(a, b, t):
    """Blend colour a towards b by t (0..1)."""
    return QColor(int(a.red() + (b.red() - a.red()) * t),
                  int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t))


def echoes(fx, max_t):
    """[(time in s, level 0..1)] of the audible echoes up to max_t seconds."""
    t = fx.time_ms / 1000.0
    fb = max(0.0, min(0.95, fx.feedback))
    level = max(0.0, min(1.0, fx.wet))
    out, k = [], 1
    while k <= 64 and k * t <= max_t:
        a = level * fb ** (k - 1)
        if a < _AUDIBLE:
            break
        out.append((k * t, a))
        k += 1
    return out


class DelayGraph(QWidget):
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
        p.fillRect(self.rect(), _BG)
        r = self._plot()

        t1 = fx.time_ms / 1000.0
        fb = max(0.0, min(0.95, fx.feedback))
        # time axis: long enough for the audible echoes, at least 1 s, at most 6 s
        last = 0.0
        a, k = max(0.0, min(1.0, fx.wet)), 1
        while k <= 64 and a >= _AUDIBLE and k * t1 <= 6.0:
            last = k * t1
            a *= fb
            k += 1
        tmax = max(1.0, min(6.0, last * 1.06 + 0.05))
        left = r.left() + (16 if self.interactive else 8)
        span = max(10.0, r.right() - left)
        X = lambda t: left + t / tmax * span
        H = lambda amp: max(0.0, min(1.0, amp)) * r.height()

        small = QFont(self.font())
        small.setPixelSize(10)
        p.setFont(small)

        # time grid
        step = 0.1
        for s in (0.1, 0.2, 0.5, 1.0, 2.0):
            step = s
            if tmax / s <= 8:
                break
        t = 0.0
        while t <= tmax + 1e-9:
            x = X(t)
            p.setPen(QPen(QColor("#2a2f33"), 1))
            p.drawLine(x, r.top(), x, r.bottom())
            if self.interactive:
                p.setPen(QColor("#7d848b"))
                p.drawText(QRectF(x - 24, r.bottom() + 4, 48, 14), Qt.AlignCenter, f"{t:g} s")
            t += step
        p.setPen(QPen(QColor("#4a5056"), 1))
        p.drawLine(r.left(), r.bottom(), r.right(), r.bottom())

        bw = 6.0 if self.interactive else 3.0
        # dry bar
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#4dabf7") if on else QColor("#6d7379"))
        h = H(fx.dry)
        p.drawRoundedRect(QRectF(r.left() + 2, r.bottom() - h, bw, h), 2, 2)

        # echoes: darker with Tone as they go on
        base = QColor("#5cf05c") if on else QColor("#6d7379")
        dark = max(0.0, min(1.0, fx.tone)) * 0.45
        prev = None
        for i, (tt, amp) in enumerate(echoes(fx, tmax)):
            col = _mix(base, _BG, 1.0 - (1.0 - dark) ** i)
            h = H(amp)
            x = X(tt)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(x - bw / 2, r.bottom() - h, bw, h), 2, 2)
            if prev is not None:
                p.setPen(QPen(_mix(col, _BG, 0.5), 1, Qt.DashLine))
                p.drawLine(prev[0], prev[1], x, r.bottom() - h)
            prev = (x, r.bottom() - h)

        if self.interactive:
            n = len(echoes(fx, 6.0))
            p.setPen(QColor("#c9cdd2"))
            p.drawText(QRectF(left + 8, r.top() + 4, 420, 14), Qt.AlignLeft,
                       f"Echo every {int(round(fx.time_ms))} ms   "
                       f"(about {int(round(60000.0 / max(1.0, fx.time_ms)))} per minute)   "
                       f"{n} audible repeat{'s' if n != 1 else ''}")
            p.setPen(QColor("#7d848b"))
            p.drawText(QRectF(r.right() - 330, r.top() + 4, 326, 14), Qt.AlignRight,
                       "blue = dry   green = echoes (darker = tone)")

    def mousePressEvent(self, e):
        if not self.interactive and e.button() == Qt.LeftButton:
            self.clicked.emit()


class DelayEditor(QWidget):
    """The delay as its own window."""
    changed = Signal()

    def __init__(self, effect, title="", parent=None):
        super().__init__(parent, Qt.Window)
        self.effect = effect
        self._taps = []
        self.setObjectName("dlwin")
        self.setStyleSheet("QWidget#dlwin { background: #2d3135; } "
                           "QLabel { color: #aab0c4; background: transparent; }")
        self.set_title(title)
        self.resize(600, 440)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.on_btn = QPushButton("Delay on")
        self.on_btn.setCheckable(True)
        self.on_btn.setChecked(bool(effect.enabled))
        self.on_btn.setFixedHeight(26)
        self.on_btn.setFocusPolicy(Qt.NoFocus)
        self.on_btn.setStyleSheet(BTN_STYLE)
        self.on_btn.toggled.connect(self._on_enable)
        top.addWidget(self.on_btn)
        top.addStretch(1)
        tap = QPushButton("Tap tempo")
        tap.setFixedHeight(26)
        tap.setFocusPolicy(Qt.NoFocus)
        tap.setCursor(Qt.PointingHandCursor)
        tap.setStyleSheet(BTN_STYLE)
        tap.setToolTip("Tap in time with the music to set the delay time")
        tap.clicked.connect(lambda _=False: self._tap())
        top.addWidget(tap)
        reset = QPushButton("Reset")
        reset.setFixedHeight(26)
        reset.setFocusPolicy(Qt.NoFocus)
        reset.setStyleSheet(BTN_STYLE)
        reset.setToolTip("Back to the default settings")
        reset.clicked.connect(
            lambda _=False: self._apply({a: d for _l, a, _lo, _hi, d, _f in PARAMS}))
        top.addWidget(reset)
        lay.addLayout(top)

        self.graph = DelayGraph(effect)
        lay.addWidget(self.graph, 1)

        pre = QHBoxLayout()
        pre.setSpacing(8)
        pre.addWidget(QLabel("Presets"))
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
        self.setWindowTitle("S-Studio - Delay" + (f" - {text}" if text else ""))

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

    def _tap(self, now=None):
        now = time.monotonic() if now is None else now
        if self._taps and now - self._taps[-1] > 2.0:      # a pause starts a new count
            self._taps = []
        self._taps = (self._taps + [now])[-5:]
        if len(self._taps) >= 2:
            ms = (self._taps[-1] - self._taps[0]) / (len(self._taps) - 1) * 1000.0
            self._apply({"time_ms": max(20.0, min(1000.0, ms))})

    def _on_enable(self, on):
        self.effect.enabled = bool(on)
        self.graph.update()
        self.changed.emit()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync()