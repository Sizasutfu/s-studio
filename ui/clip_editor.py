"""Audio clip preview: waveform + a small toolbox for one playlist loop.

Open it by double-clicking a loop in the playlist. Tools (kept small on purpose):
  - Preview: audition the loop on repeat, exactly as it will sound (with sync applied)
  - Sync to tempo: time-stretch the loop (pitch stays) from its own BPM to the project BPM
  - Source BPM: the loop's own tempo; "Detect" guesses it from the loop length
"""
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton,
    QVBoxLayout, QWidget,
)

from engine import PEAKS_PER_SEC

from .playlist import _stem


class WaveView(QWidget):
    """Waveform of the clip's loop (shown at its synced length) with bar / beat grid."""

    def __init__(self, engine, clip, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.clip = clip
        self.setMinimumSize(520, 150)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#1f2327"))
        eng, clip = self.engine, self.clip

        try:
            dur = eng.audio_seconds(clip.path)
        except Exception:
            dur = 0.0
        eff = dur * eng.clip_ratio(clip)
        peaks = eng.audio_peaks(clip.path)
        if dur <= 0 or eff <= 0 or peaks is None or not peaks.size:
            p.setPen(QColor("#7b8188"))
            p.drawText(self.rect(), Qt.AlignCenter, "(no audio)")
            return

        # waveform: the loop stretched across the full width
        xs = np.arange(0, W, 2)
        idx = np.minimum((xs / float(W) * dur * PEAKS_PER_SEC).astype(np.int64), peaks.size - 1)
        amp = np.minimum(1.0, peaks[idx] / 0.9) * (H / 2.0 - 6.0)
        cy = H / 2.0
        p.setPen(QPen(QColor("#5cf05c"), 1.4))
        for x, a in zip(xs, amp):
            p.drawLine(QPointF(float(x), cy - float(a)), QPointF(float(x), cy + float(a)))

        # bar + beat grid at the PROJECT tempo, so you can see how well the loop lines up
        bar_sec = 240.0 / max(1, eng.bpm)
        beat_px = bar_sec / 4.0 / eff * W
        if beat_px > 3:
            k = 0
            while k * beat_px < W:
                x = k * beat_px
                bar_line = (k % 4 == 0)
                p.setPen(QPen(QColor(255, 255, 255, 110 if bar_line else 36), 1))
                p.drawLine(QPointF(x, 0), QPointF(x, H))
                if bar_line:
                    f = QFont(self.font())
                    f.setPixelSize(10)
                    p.setFont(f)
                    p.setPen(QColor(255, 255, 255, 150))
                    p.drawText(QPointF(x + 4, 12), str(k // 4 + 1))
                k += 1

        pos = eng.clip_preview_pos()
        if pos is not None:
            p.setPen(QPen(QColor(255, 255, 255, 230), 2))
            px = pos * W
            p.drawLine(QPointF(px, 0), QPointF(px, H))


class ClipEditor(QDialog):
    changed = Signal()      # the clip's sync settings changed (playlist should repaint)

    def __init__(self, engine, clip, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.clip = clip
        self.setWindowTitle(f"Audio clip: {_stem(clip.path)}")
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._bpm_seen = int(engine.bpm)
        self._bpm_still = 10                      # 10 = settled

        lay = QVBoxLayout(self)
        self.wave = WaveView(engine, clip)
        lay.addWidget(self.wave, 1)

        row = QHBoxLayout()
        self.play_btn = QPushButton("▶  Preview")
        self.play_btn.setCheckable(True)
        self.play_btn.setFocusPolicy(Qt.NoFocus)
        self.play_btn.toggled.connect(self._on_play)
        row.addWidget(self.play_btn)
        row.addSpacing(12)

        self.sync_box = QCheckBox("Sync to tempo")
        self.sync_box.setChecked(clip.sync)
        self.sync_box.toggled.connect(self._on_sync)
        row.addWidget(self.sync_box)

        row.addWidget(QLabel("Source BPM"))
        self.src_spin = QDoubleSpinBox()
        self.src_spin.setRange(30.0, 300.0)
        self.src_spin.setDecimals(2)
        self.src_spin.setSingleStep(0.5)
        self.src_spin.setValue(clip.src_bpm or engine.guess_bpm(clip.path))
        self.src_spin.valueChanged.connect(self._on_src_bpm)
        row.addWidget(self.src_spin)

        self.detect_btn = QPushButton("Detect")
        self.detect_btn.setFocusPolicy(Qt.NoFocus)
        self.detect_btn.setToolTip("Guess the tempo from the loop's length (assumes whole 4/4 bars)")
        self.detect_btn.clicked.connect(self._on_detect)
        row.addWidget(self.detect_btn)
        row.addStretch(1)
        lay.addLayout(row)

        self.info = QLabel()
        self.info.setStyleSheet("color:#8a9097;")
        lay.addWidget(self.info)
        self._refresh_info()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(30)

    # ---------- helpers ----------
    def _refresh_info(self):
        eng = self.engine
        if self.clip.sync and self.clip.src_bpm:
            r = eng.clip_ratio(self.clip)
            self.info.setText(f"{self.clip.src_bpm:g} BPM  →  project {int(eng.bpm)} BPM   "
                              f"(length ×{r:.3f}, pitch unchanged)")
        else:
            self.info.setText(f"Plays at its original speed. Project tempo: {int(eng.bpm)} BPM.")

    def _prepare(self):
        """Stretch the loop for the current settings (can take a moment on long files)."""
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.engine.prepare_clip(self.clip)
        except Exception:
            pass
        finally:
            QApplication.restoreOverrideCursor()

    def _restart_preview(self):
        if self.play_btn.isChecked():
            self.engine.start_clip_preview(self.clip)

    # ---------- handlers ----------
    def _on_play(self, on):
        self.play_btn.setText("■  Stop" if on else "▶  Preview")
        if on:
            self._prepare()
            self.engine.start_clip_preview(self.clip)
        else:
            self.engine.stop_clip_preview()

    def _on_sync(self, on):
        self.clip.sync = on
        self.clip.src_bpm = float(self.src_spin.value())
        if on:
            self._prepare()
        self._restart_preview()
        self._refresh_info()
        self.wave.update()
        self.changed.emit()

    def _on_src_bpm(self, v):
        self.clip.src_bpm = float(v)
        if self.clip.sync:
            self._prepare()
            self._restart_preview()
            self.wave.update()
            self.changed.emit()
        self._refresh_info()

    def _on_detect(self):
        self.src_spin.setValue(self.engine.guess_bpm(self.clip.path))

    def _tick(self):
        bpm = int(self.engine.bpm)
        if bpm != self._bpm_seen:                 # project tempo moved: wait until it settles
            self._bpm_seen = bpm
            self._bpm_still = 0
            self._refresh_info()
            self.wave.update()
        elif self._bpm_still < 10:
            self._bpm_still += 1
            if self._bpm_still == 10 and self.clip.sync:     # ~0.3 s without change
                self._prepare()
                self._restart_preview()
        if self.engine.clip_preview_pos() is not None:
            self.wave.update()

    def done(self, r):
        self.timer.stop()
        self.engine.stop_clip_preview()
        super().done(r)