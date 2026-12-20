"""Slide-over drawers: Sound (per-track controls) and Samples (browser)."""
import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout,
)

from .browser import SampleBrowser


class SoundDrawer(QFrame):
    closeRequested = Signal()
    volumeChanged = Signal(int)
    muteToggled = Signal(bool)
    masterChanged = Signal(int)
    loadSampleRequested = Signal()
    resetSampleRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("drawer")

        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 16)
        v.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Sound")
        title.setObjectName("drawerTitle")
        head.addWidget(title)
        head.addStretch()
        close = QPushButton("✕")
        close.setObjectName("closeX")
        close.setFixedSize(24, 24)
        close.clicked.connect(self.closeRequested)
        head.addWidget(close)
        v.addLayout(head)

        self.track_lbl = QLabel("—")
        self.track_lbl.setObjectName("drawerSub")
        v.addWidget(self.track_lbl)

        self.sample_lbl = QLabel("built-in")
        self.sample_lbl.setObjectName("sample")
        v.addWidget(self.sample_lbl)

        row = QHBoxLayout()
        lbl = QLabel("Volume")
        lbl.setFixedWidth(64)
        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.valueChanged.connect(self._on_vol)
        self.vol_pct = QLabel("80%")
        self.vol_pct.setObjectName("pctLabel")
        self.vol_pct.setFixedWidth(46)
        self.vol_pct.setAlignment(Qt.AlignCenter)
        row.addWidget(lbl)
        row.addWidget(self.vol_slider, 1)
        row.addWidget(self.vol_pct)
        v.addLayout(row)

        self.mute_btn = QPushButton("Mute")
        self.mute_btn.setObjectName("mute")
        self.mute_btn.setCheckable(True)
        self.mute_btn.toggled.connect(self.muteToggled)
        v.addWidget(self.mute_btn)

        row2 = QHBoxLayout()
        load = QPushButton("Load sample")
        load.setObjectName("small")
        load.clicked.connect(self.loadSampleRequested)
        reset = QPushButton("Reset sound")
        reset.setObjectName("small")
        reset.clicked.connect(self.resetSampleRequested)
        row2.addWidget(load, 1)
        row2.addWidget(reset)
        v.addLayout(row2)

        v.addSpacing(8)
        rowm = QHBoxLayout()
        mlbl = QLabel("Master")
        mlbl.setFixedWidth(64)
        self.master_slider = QSlider(Qt.Horizontal)
        self.master_slider.setRange(0, 100)
        self.master_slider.valueChanged.connect(self._on_master)
        self.master_pct = QLabel("80%")
        self.master_pct.setObjectName("pctLabel")
        self.master_pct.setFixedWidth(46)
        self.master_pct.setAlignment(Qt.AlignCenter)
        rowm.addWidget(mlbl)
        rowm.addWidget(self.master_slider, 1)
        rowm.addWidget(self.master_pct)
        v.addLayout(rowm)
        v.addStretch()

    # ---------- handlers ----------
    def _on_vol(self, val):
        self.vol_pct.setText(f"{val}%")
        self.volumeChanged.emit(val)

    def _on_master(self, val):
        self.master_pct.setText(f"{val}%")
        self.masterChanged.emit(val)

    # ---------- public API ----------
    def set_track(self, track):
        if track is None:
            return
        self.track_lbl.setText(track.name)
        vol = int(round(track.volume * 100))
        self.vol_slider.blockSignals(True)
        self.vol_slider.setValue(vol)
        self.vol_slider.blockSignals(False)
        self.vol_pct.setText(f"{vol}%")
        self.mute_btn.blockSignals(True)
        self.mute_btn.setChecked(track.mute)
        self.mute_btn.blockSignals(False)
        text = track.sample_label
        self.sample_lbl.setText(text if len(text) <= 30 else text[:27] + "...")
        self.sample_lbl.setToolTip(track.sample_path or "built-in sound")

    def set_master(self, value):
        self.master_slider.blockSignals(True)
        self.master_slider.setValue(value)
        self.master_slider.blockSignals(False)
        self.master_pct.setText(f"{value}%")


class SamplesDrawer(QFrame):
    closeRequested = Signal()
    folderChosen = Signal(str)
    sampleActivated = Signal(str)

    def __init__(self, samples_dir="", parent=None):
        super().__init__(parent)
        self.setObjectName("drawer")
        self._root_dir = samples_dir

        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 16)
        v.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Samples")
        title.setObjectName("drawerTitle")
        head.addWidget(title)
        head.addStretch()
        close = QPushButton("✕")
        close.setObjectName("closeX")
        close.setFixedSize(24, 24)
        close.clicked.connect(self.closeRequested)
        head.addWidget(close)
        v.addLayout(head)

        self.folder_label = QLabel()
        self.folder_label.setObjectName("sample")
        v.addWidget(self.folder_label)

        row = QHBoxLayout()
        choose = QPushButton("Choose folder…")
        choose.setObjectName("small")
        choose.clicked.connect(self._on_choose)
        refresh = QPushButton("↻")
        refresh.setObjectName("small")
        refresh.setFixedWidth(36)
        refresh.setToolTip("Refresh the current folder")
        refresh.clicked.connect(self._on_refresh)
        row.addWidget(choose, 1)
        row.addWidget(refresh)
        v.addLayout(row)

        self.browser = SampleBrowser()
        self.browser.setObjectName("browser")
        self.browser.directoryChanged.connect(lambda _: self._update_folder_label())
        self.browser.itemDoubleClicked.connect(self._on_double_click)
        self.browser.set_directory(samples_dir)
        v.addWidget(self.browser, 1)

        hint = QLabel(
            "Drag a sample onto a track lane, or double-click to load into the "
            "selected track. Double-click a folder to open it."
        )
        hint.setObjectName("sample")
        hint.setWordWrap(True)
        v.addWidget(hint)

        self._update_folder_label()

    # ---------- public API ----------
    def set_root_dir(self, path):
        self._root_dir = path
        self.browser.set_directory(path)
        self._update_folder_label()

    def current_dir(self):
        return self.browser.current_dir

    # ---------- handlers ----------
    def _on_choose(self):
        start = self.browser.current_dir or self._root_dir or os.path.expanduser("~")
        d = QFileDialog.getExistingDirectory(self, "Choose samples folder", start)
        if d:
            self.folderChosen.emit(d)

    def _on_refresh(self):
        self.browser.set_directory(self.browser.current_dir or self._root_dir)

    def _on_double_click(self, item):
        path = item.data(Qt.UserRole)
        kind = item.data(Qt.UserRole + 1)
        if not path:
            return
        if kind in ("dir", "up"):
            self.browser.set_directory(path)
            return
        if kind == "file":
            self.sampleActivated.emit(path)

    def _update_folder_label(self):
        cur = self.browser.current_dir
        if not cur or not os.path.isdir(cur):
            self.folder_label.setText("(no folder selected)")
            self.folder_label.setToolTip("")
            return
        base = self._root_dir
        if base and cur.startswith(base):
            rel = os.path.relpath(cur, base)
            text = "samples" if rel == "." else f"samples / {rel}"
        else:
            text = os.path.basename(cur.rstrip(os.sep)) or cur
        self.folder_label.setText(text)
        self.folder_label.setToolTip(cur)