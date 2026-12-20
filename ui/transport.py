"""Transport bar: record, rewind, play, BPM, preview, CPU/RAM."""
import sys
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractSpinBox, QHBoxLayout, QLabel, QSpinBox, QVBoxLayout, QWidget,
)

from .icons import IconButton

try:
    import psutil as _psutil
except Exception:
    _psutil = None


def _ram_mb():
    if _psutil is not None:
        try:
            return _psutil.Process().memory_info().rss / (1024 * 1024)
        except Exception:
            pass
    try:
        import resource
        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform == "darwin":
            return ru / (1024 * 1024)
        return ru / 1024
    except Exception:
        return 0.0


class LevelBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(44, 5)
        self.value = 0.0

    def set_value(self, v):
        self.value = max(0.0, min(1.0, v))
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1e2226"))
        p.drawRoundedRect(r, 2, 2)
        if self.value > 0.01:
            w = max(2.0, r.width() * self.value)
            p.setBrush(QColor("#5cf05c"))
            p.drawRoundedRect(QRectF(r.left(), r.top(), w, r.height()), 2, 2)


class TransportBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("transport")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(86)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(10)

        self.sliders_btn = IconButton("sliders", 46, 46, circle=True, checkable=True)
        self.sliders_btn.setToolTip("Sound controls")
        self.mixer_btn = IconButton("mixer", 46, 46, circle=True, checkable=True)
        self.mixer_btn.setToolTip("Samples")
        self.fx_btn = IconButton("fx", 46, 46, circle=True, checkable=True)
        self.fx_btn.setToolTip("Effects")
        lay.addWidget(self.sliders_btn, 0, Qt.AlignVCenter)
        lay.addWidget(self.mixer_btn, 0, Qt.AlignVCenter)
        lay.addWidget(self.fx_btn, 0, Qt.AlignVCenter)
        lay.addStretch(1)

        self.rec_btn = IconButton("rec", 48, 58, circle=False, label="REC", checkable=True)
        self.rec_btn.setToolTip("Record: piano keys write the current step")
        self.rev_btn = IconButton("rev", 48, 58, circle=False, label="REV")
        self.rev_btn.setToolTip("Rewind")
        self.play_btn = IconButton("play", 64, 64, circle=True)
        self.play_btn.setToolTip("Play / Stop")

        bpm_w = QWidget()
        bpm_w.setFixedWidth(76)
        bv = QVBoxLayout(bpm_w)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(0)
        self.bpm_box = QSpinBox()
        self.bpm_box.setObjectName("bpm")
        self.bpm_box.setRange(40, 240)
        self.bpm_box.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.bpm_box.setKeyboardTracking(False)
        self.bpm_box.setAlignment(Qt.AlignCenter)
        self.bpm_box.setFixedHeight(30)
        self.bpm_box.setToolTip("Tempo (BPM)")
        bpm_lbl = QLabel("BPM")
        bpm_lbl.setObjectName("bpmLabel")
        bpm_lbl.setAlignment(Qt.AlignCenter)
        bv.addWidget(self.bpm_box)
        bv.addWidget(bpm_lbl)

        self.ctrl_btn = IconButton("dots", 48, 58, circle=False, label="CTRL")
        self.ctrl_btn.setToolTip("Pattern menu")

        lay.addWidget(self.rec_btn, 0, Qt.AlignVCenter)
        lay.addSpacing(4)
        lay.addWidget(self.rev_btn, 0, Qt.AlignVCenter)
        lay.addWidget(self.play_btn, 0, Qt.AlignVCenter)
        lay.addWidget(bpm_w, 0, Qt.AlignVCenter)
        lay.addWidget(self.ctrl_btn, 0, Qt.AlignVCenter)
        lay.addStretch(1)

        self.preview_btn = IconButton("preview", 64, 64, circle=True, text_inside="Preview")
        self.preview_btn.setToolTip("Preview selected track")
        lay.addWidget(self.preview_btn, 0, Qt.AlignVCenter)

        cpu_w = QWidget()
        ch = QHBoxLayout(cpu_w)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.setSpacing(14)
        cpu_col = QVBoxLayout()
        cpu_col.setSpacing(2)
        cpu_lbl = QLabel("CPU")
        cpu_lbl.setObjectName("statLabel")
        self.cpu_bar = LevelBar()
        cpu_col.addWidget(cpu_lbl)
        cpu_col.addWidget(self.cpu_bar)
        ram_col = QVBoxLayout()
        ram_col.setSpacing(2)
        ram_lbl = QLabel("RAM")
        ram_lbl.setObjectName("statLabel")
        self.ram_val = QLabel("— MB")
        self.ram_val.setObjectName("statValue")
        self.ram_val.setMinimumWidth(56)
        ram_col.addWidget(ram_lbl)
        ram_col.addWidget(self.ram_val)
        ch.addLayout(cpu_col)
        ch.addLayout(ram_col)
        lay.addWidget(cpu_w, 0, Qt.AlignVCenter)

        self._last_cpu_t = time.process_time()
        self._last_wall = time.monotonic()
        if _psutil is not None:
            try:
                _psutil.cpu_percent(interval=None)
            except Exception:
                pass

        self._stats_timer = QTimer(self)
        self._stats_timer.timeout.connect(self._update_stats)
        self._stats_timer.start(1000)
        self._update_stats()

    def set_playing(self, playing):
        self.play_btn.kind = "pause" if playing else "play"
        self.play_btn.active = playing
        self.play_btn.update()

    def _update_stats(self):
        if _psutil is not None:
            try:
                cpu = _psutil.cpu_percent(interval=None) / 100.0
            except Exception:
                cpu = 0.0
        else:
            now_t = time.process_time()
            now_w = time.monotonic()
            dt = max(1e-6, now_w - self._last_wall)
            cpu = max(0.0, min(1.0, (now_t - self._last_cpu_t) / dt))
            self._last_cpu_t, self._last_wall = now_t, now_w
        self.cpu_bar.set_value(cpu)
        ram = _ram_mb()
        self.ram_val.setText(f"{int(ram)} MB" if ram > 0 else "— MB")