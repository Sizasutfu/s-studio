"""Bottom panel: wraps the piano / piano-roll stack so it can be resized by
dragging, made full size, or closed (a slim 'Show piano' strip stays so you can
bring it back; Ctrl+K also toggles it)."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

MIN_H = 110            # smallest the piano area can be dragged to
DEFAULT_H = 300
HEADER_OPEN_H = 32
HEADER_CLOSED_H = 26

BTN_STYLE = (
    "QPushButton { background: #2a2f3a; color: #e6e8ee; border: none; "
    "border-radius: 6px; padding: 0 12px; font-size: 12px; }"
    "QPushButton:hover { background: #3a4150; }"
)
CLOSE_STYLE = (
    "QPushButton { background: #3a2230; color: #ff8fa3; border: none; "
    "border-radius: 6px; padding: 0 12px; font-size: 12px; font-weight: 600; }"
    "QPushButton:hover { background: #ff4d6d; color: #ffffff; }"
)


class _Header(QWidget):
    """Title bar. Drag it up/down to resize; double-click for full size."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self._start = None
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setCursor(Qt.SizeVerCursor)
        self.setToolTip("Drag to resize. Double-click for full size.")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.panel.is_open:
            self._start = (e.globalPosition().y(), self.panel.height_px)

    def mouseMoveEvent(self, e):
        if self._start is not None:
            y0, h0 = self._start
            self.panel.set_height(h0 + (y0 - e.globalPosition().y()))

    def mouseReleaseEvent(self, e):
        self._start = None

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton and self.panel.is_open:
            self._start = None
            self.panel.toggle_full()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#1b1e21"))
        p.fillRect(0, 0, self.width(), 1, QColor("#2f3338"))
        if self.panel.is_open:                       # grip handle
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#4c5258"))
            p.drawRoundedRect(QRectF(self.width() / 2.0 - 22, self.height() / 2.0 - 2, 44, 4), 2, 2)


class BottomPanel(QWidget):
    def __init__(self, stack, settings=None, parent=None):
        super().__init__(parent)
        self.stack = stack
        self.settings = settings
        self._limit_fn = None
        self._title = "Piano"
        self.is_open = True
        self.is_full = False
        self._wanted = DEFAULT_H          # the height the user chose
        self._restore = DEFAULT_H         # height to go back to from full size
        self.height_px = DEFAULT_H        # height actually used (clamped to the window)
        self._busy = False

        if settings is not None:
            try:
                self._wanted = max(MIN_H, int(settings.value("bottom/height", DEFAULT_H, int)))
                self.is_open = bool(settings.value("bottom/open", True, bool))
            except Exception:
                pass
        # start conservative; refit() grows to the saved height once the window is
        # shown, so a tall saved panel can't push a small window off the screen
        self.height_px = min(self._wanted, DEFAULT_H)

        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.header = _Header(self)
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(12, 1, 10, 0)
        hl.setSpacing(8)
        self.title = QLabel(self._title)
        self.title.setStyleSheet("color: #aab0c4; font-weight: 600; background: transparent;")
        hl.addWidget(self.title)
        hl.addStretch(1)

        self.full_btn = QPushButton("Full size")
        self.full_btn.setToolTip("Make the piano as tall as the window allows")
        self.close_btn = QPushButton("Close")
        self.close_btn.setToolTip("Close the piano (Ctrl+K brings it back)")
        self.open_btn = QPushButton("Show piano")
        for b, style in ((self.full_btn, BTN_STYLE), (self.close_btn, CLOSE_STYLE),
                         (self.open_btn, BTN_STYLE)):
            b.setFixedHeight(22)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setStyleSheet(style)
            hl.addWidget(b)
        self.full_btn.clicked.connect(lambda _=False: self.toggle_full())
        self.close_btn.clicked.connect(lambda _=False: self.set_open(False))
        self.open_btn.clicked.connect(lambda _=False: self.set_open(True))

        lay.addWidget(self.header)
        lay.addWidget(self.stack)
        self._apply()

    # ---------- public ----------
    def set_limit_provider(self, fn):
        """fn() -> the tallest the piano area may be right now (px)."""
        self._limit_fn = fn

    def set_title(self, text):
        self._title = text
        self._apply()

    def max_height(self):
        m = self._limit_fn() if self._limit_fn else 600
        return max(MIN_H, int(m))

    def set_height(self, h):
        """User resized by dragging."""
        h = int(max(MIN_H, min(h, self.max_height())))
        self.is_full = False
        self._wanted = h
        self.height_px = h
        self._apply()
        self._save()

    def toggle_full(self):
        if self.is_full:
            self.is_full = False
            self._wanted = max(MIN_H, self._restore)
        else:
            self._restore = self.height_px
            self.is_full = True
        self.refit()
        self._save()

    def set_open(self, on):
        on = bool(on)
        if on == self.is_open:
            return
        self.is_open = on
        self.refit()
        self._save()

    def toggle_open(self):
        self.set_open(not self.is_open)

    def refit(self):
        """Re-clamp to the window (call whenever the window is resized)."""
        if self._busy:
            return
        self._busy = True
        try:
            m = self.max_height()
            self.height_px = m if self.is_full else int(max(MIN_H, min(self._wanted, m)))
            self._apply()
        finally:
            self._busy = False

    # ---------- internals ----------
    def _apply(self):
        opened = self.is_open
        self.stack.setVisible(opened)
        self.header.setFixedHeight(HEADER_OPEN_H if opened else HEADER_CLOSED_H)
        if opened:
            self.stack.setFixedHeight(self.height_px)
        self.full_btn.setVisible(opened)
        self.close_btn.setVisible(opened)
        self.open_btn.setVisible(not opened)
        self.full_btn.setText("Restore" if self.is_full else "Full size")
        self.title.setText(self._title if opened else f"{self._title} (closed)")
        self.header.setCursor(Qt.SizeVerCursor if opened else Qt.ArrowCursor)
        self.header.update()

    def _save(self):
        if self.settings is None:
            return
        try:
            self.settings.setValue("bottom/open", self.is_open)
            if not self.is_full:
                self.settings.setValue("bottom/height", int(self._wanted))
        except Exception:
            pass