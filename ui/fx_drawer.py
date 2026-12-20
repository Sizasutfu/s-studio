"""FX panel: per-track effect chain editor (add / tweak / remove). Lives inside the mixer window."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSlider,
    QVBoxLayout, QWidget,
)

from effects import Delay, Eq, Reverb

from .eq_window import EqEditor, EqGraph
from .delay_window import DelayEditor, DelayGraph
from .reverb_window import ReverbEditor, ReverbGraph

CLOSE_STYLE = (
    "QPushButton { background: #2a2f3a; color: #ffffff; border: none; "
    "border-radius: 14px; font-size: 18px; font-weight: 700; padding: 0 0 2px 0; }"
    "QPushButton:hover { background: #ff4d6d; }"
)
REMOVE_STYLE = (
    "QPushButton { background: #3a2230; color: #ff8fa3; border: none; "
    "border-radius: 6px; font-size: 11px; font-weight: 600; }"
    "QPushButton:hover { background: #ff4d6d; color: #ffffff; }"
)

OPEN_STYLE = (
    "QPushButton { background: #2a2f3a; color: #e6e8ee; border: none; "
    "border-radius: 6px; font-size: 12px; }"
    "QPushButton:hover { background: #3a4150; }"
)

# effects that have their own editor window: kind -> (editor class, preview widget factory)
EDITORS = {
    "eq": (EqEditor, lambda fx: EqGraph(fx, interactive=False)),
    "reverb": (ReverbEditor, lambda fx: ReverbGraph(fx, interactive=False)),
    "delay": (DelayEditor, lambda fx: DelayGraph(fx, interactive=False)),
}

EFFECT_FACTORY = {
    "reverb": ("Reverb", Reverb),
    "delay": ("Delay", Delay),
    "eq": ("EQ", Eq),
}

# sliders shown in the panel for effects without an editor window (none right now)
PARAMS = {}


class EffectPanel(QFrame):
    removeRequested = Signal(object)     # the effect object
    openEditorRequested = Signal(object)
    changed = Signal()

    def __init__(self, effect, parent=None):
        super().__init__(parent)
        self.effect = effect
        self.mini = None
        self.setStyleSheet(
            "QFrame { background: #24272a; border-radius: 8px; }")

        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 10)
        v.setSpacing(6)

        head = QHBoxLayout()
        name = QLabel(getattr(effect, "name", effect.kind))
        name.setStyleSheet(
            "color: #ffffff; font-weight: 600; background: transparent;")
        head.addWidget(name)
        head.addStretch()

        self.enable_btn = QPushButton("On")
        self.enable_btn.setObjectName("small")
        self.enable_btn.setCheckable(True)
        self.enable_btn.setChecked(getattr(effect, "enabled", True))
        self.enable_btn.setFixedSize(40, 22)
        self.enable_btn.setFocusPolicy(Qt.NoFocus)
        self.enable_btn.toggled.connect(self._on_enable)
        head.addWidget(self.enable_btn)

        remove = QPushButton("Remove")
        remove.setFixedSize(64, 22)
        remove.setToolTip("Remove this effect from the track")
        remove.setCursor(Qt.PointingHandCursor)
        remove.setFocusPolicy(Qt.NoFocus)
        remove.setStyleSheet(REMOVE_STYLE)       # self-styled: doesn't depend on the theme
        remove.clicked.connect(
            lambda _=False, fx=effect: self.removeRequested.emit(fx))
        head.addWidget(remove)
        v.addLayout(head)

        if effect.kind in EDITORS:
            self.mini = EDITORS[effect.kind][1](effect)
            self.mini.setFixedHeight(84)
            self.mini.setCursor(Qt.PointingHandCursor)
            self.mini.setToolTip(f"Click to open the {effect.name} editor")
            self.mini.clicked.connect(
                lambda fx=effect: self.openEditorRequested.emit(fx))
            v.addWidget(self.mini)
            open_btn = QPushButton(f"Open {effect.name} editor")
            open_btn.setFixedHeight(26)
            open_btn.setCursor(Qt.PointingHandCursor)
            open_btn.setFocusPolicy(Qt.NoFocus)
            open_btn.setStyleSheet(OPEN_STYLE)
            open_btn.clicked.connect(
                lambda _=False, fx=effect: self.openEditorRequested.emit(fx))
            v.addWidget(open_btn)

        for label, attr, vmin, vmax, fmt in PARAMS.get(effect.kind, []):
            v.addLayout(self._make_param_row(label, attr, vmin, vmax, fmt))

    def _on_enable(self, on):
        self.effect.enabled = bool(on)
        if self.mini is not None:
            self.mini.update()
        self.changed.emit()

    def _make_param_row(self, label, attr, vmin, vmax, fmt):
        row = QHBoxLayout()
        row.setSpacing(6)

        lbl = QLabel(label)
        lbl.setFixedWidth(38)
        lbl.setStyleSheet("color: #aab0c4; background: transparent;")
        row.addWidget(lbl)

        slider = QSlider(Qt.Horizontal)
        slider.setRange(0, 100)
        current = float(getattr(self.effect, attr, vmin))
        try:
            pos = (current - vmin) / max(vmax - vmin, 1e-9)
            slider.setValue(int(round(max(0.0, min(1.0, pos)) * 100)))
        except Exception:
            slider.setValue(0)

        value_lbl = QLabel(fmt(current))
        value_lbl.setFixedWidth(48)
        value_lbl.setAlignment(Qt.AlignCenter)
        value_lbl.setStyleSheet(
            "color: #ffffff; background: #1c2023; border-radius: 4px; "
            "font-size: 11px; padding: 2px;")

        def on_change(val, _e=self.effect, _a=attr,
                      _vmin=vmin, _vmax=vmax, _fmt=fmt, _lbl=value_lbl):
            actual = _vmin + (_vmax - _vmin) * (val / 100.0)
            setattr(_e, _a, actual)
            _lbl.setText(_fmt(actual))
            self.changed.emit()

        slider.valueChanged.connect(on_change)
        row.addWidget(slider, 1)
        row.addWidget(value_lbl)
        return row


class FxPanel(QFrame):
    closeRequested = Signal()    # the x in the header: hides the panel
    changed = Signal()

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.setObjectName("drawer")
        self.track = None
        self._editors = {}               # id(effect) -> EqEditor

        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 16)
        v.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Effects")
        title.setObjectName("drawerTitle")
        head.addWidget(title)
        head.addStretch()
        close = QPushButton("×")
        close.setObjectName("closeX")
        close.setFixedSize(28, 28)
        close.setToolTip("Close")
        close.setCursor(Qt.PointingHandCursor)
        close.setFocusPolicy(Qt.NoFocus)
        close.setStyleSheet(CLOSE_STYLE)         # self-styled: doesn't depend on the theme
        close.clicked.connect(lambda _=False: self.closeRequested.emit())
        head.addWidget(close)
        v.addLayout(head)

        self.track_lbl = QLabel("—")
        self.track_lbl.setObjectName("drawerSub")
        v.addWidget(self.track_lbl)

        add_row = QHBoxLayout()
        add_lbl = QLabel("Add:")
        add_lbl.setStyleSheet("color: #aab0c4;")
        add_row.addWidget(add_lbl)
        for kind, (label, _cls) in EFFECT_FACTORY.items():
            btn = QPushButton(f"+ {label}")
            btn.setObjectName("small")
            btn.setFocusPolicy(Qt.NoFocus)
            btn.clicked.connect(lambda _=False, k=kind: self._on_add(k))
            add_row.addWidget(btn)
        add_row.addStretch()
        v.addLayout(add_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            "QScrollArea { border: none; background: transparent; }")
        self.scroll_content = QWidget()
        self.scroll_content.setStyleSheet("background: transparent;")
        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.scroll_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_layout.setSpacing(8)
        self.scroll_layout.addStretch(1)
        self.scroll.setWidget(self.scroll_content)
        v.addWidget(self.scroll, 1)

        self.hint = QLabel("No effects on this track yet.")
        self.hint.setObjectName("sample")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)

    def set_track(self, track):
        self.track = track
        self.track_lbl.setText(track.name if track else "—")
        self._rebuild()

    def refresh(self):
        self._rebuild()

    # ---------- EQ editor windows ----------
    def _open_editor(self, fx):
        ed = self._editors.get(id(fx))
        if ed is None:
            ed = EDITORS[fx.kind][0](fx, self.track.name if self.track else "", self)
            ed.changed.connect(self._on_editor_changed)
            self._editors[id(fx)] = ed
        elif self.track is not None:
            ed.set_title(self.track.name)
        ed.show()
        ed.raise_()
        ed.activateWindow()

    def _on_editor_changed(self):
        for i in range(self.scroll_layout.count()):
            w = self.scroll_layout.itemAt(i).widget()
            if isinstance(w, EffectPanel) and w.mini is not None:
                w.mini.update()
        self.changed.emit()

    def _close_stale_editors(self):
        live = {id(f) for f in (self.track.effects if self.track else [])}
        for key in [k for k in self._editors if k not in live]:
            ed = self._editors.pop(key)
            ed.close()
            ed.deleteLater()

    def _rebuild(self):
        self._close_stale_editors()
        while self.scroll_layout.count():
            item = self.scroll_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if self.track is None or not self.track.effects:
            self.hint.setText("No effects. Use the + buttons above to add one.")
            self.hint.show()
            self.scroll_layout.addStretch(1)
            return

        self.hint.hide()
        for fx in self.track.effects:
            panel = EffectPanel(fx)
            panel.removeRequested.connect(self._on_remove)
            panel.openEditorRequested.connect(self._open_editor)
            panel.changed.connect(self.changed)
            self.scroll_layout.addWidget(panel)
        self.scroll_layout.addStretch(1)

    def _on_add(self, kind):
        if self.track is None:
            return
        info = EFFECT_FACTORY.get(kind)
        if info is None:
            return
        _, cls = info
        self.track.effects = self.track.effects + [cls()]
        self._rebuild()
        self.changed.emit()

    def _on_remove(self, fx):
        if self.track is None:
            return
        self.track.effects = [f for f in self.track.effects if f is not fx]
        self._rebuild()
        self.changed.emit()