"""Mixer window: a fader strip for every channel-rack track and every playlist audio row,
plus the master on the right.

Each strip has a name (click a track's name to select it), M (mute), S (solo), a level meter
and a volume fader. Drag the fader, or use the wheel over it; double-click the fader to reset
it. The wheel anywhere else (or shift+wheel) scrolls sideways when there are more strips than
fit. Space plays / stops, F9 hides the window.

The Effects panel on the right edits the effect chain of the selected track (click a track's
name to pick it). Toggle it with the Effects button at the top.
"""
import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from .fx_drawer import FxPanel
from .theme import TRACK_COLORS

STRIP_MIN_W = 58
STRIP_MAX_W = 88
MASTER_W = 96
NAME_H = 44            # colour bar + name
BTN_H = 22             # M / S buttons
LABEL_H = 24           # volume number under the fader
CAP_W, CAP_H = 30, 16  # fader knob
METER_W = 12
DEFAULT_VOL = 0.8
DB_FLOOR = -60.0       # bottom of the meters


def _frac(db):
    """dB -> 0..1 position on the meter."""
    return max(0.0, min(1.0, (db - DB_FLOOR) / -DB_FLOOR))


class MixerView(QWidget):
    changed = Signal(str, int)         # ("track" | "lane" | "master", index) after any change
    trackSelected = Signal(int)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.selected = 0
        self._scroll = 0.0
        self._drag = None              # (kind, index) while a fader is being dragged
        self._hold = {}                # (kind, index) -> displayed meter level, 0..1
        self._ticks = 0
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMinimumSize(320, 280)

    def set_selected(self, index):
        self.selected = index
        self.update()

    # ---------- model access ----------
    def _items(self):
        eng = self.engine
        return ([("track", i) for i in range(len(eng.tracks))]
                + [("lane", j) for j in range(len(eng.lanes))])

    def _obj(self, kind, i):
        eng = self.engine
        if kind == "track":
            return eng.tracks[i] if 0 <= i < len(eng.tracks) else None
        if kind == "lane":
            return eng.lanes[i] if 0 <= i < len(eng.lanes) else None
        return None

    def _get(self, kind, i):
        if kind == "master":
            return float(self.engine.master)
        o = self._obj(kind, i)
        return float(o.volume) if o is not None else 0.0

    def _set(self, kind, i, v):
        v = max(0.0, min(1.0, float(v)))
        if kind == "master":
            self.engine.master = v
        else:
            o = self._obj(kind, i)
            if o is None:
                return
            o.volume = v
        self.changed.emit(kind, i)

    # ---------- geometry ----------
    def _metrics(self):
        """(strip width, width of the strip area, max sideways scroll)."""
        n = len(self._items())
        avail = max(1.0, self.width() - MASTER_W)
        sw = max(float(STRIP_MIN_W), min(float(STRIP_MAX_W), avail / max(1, n)))
        max_scroll = max(0.0, n * sw - avail)
        self._scroll = max(0.0, min(self._scroll, max_scroll))
        return sw, avail, max_scroll

    def _strip_x(self, idx, sw):
        return idx * sw - self._scroll

    def _zones(self, x0, w):
        H = self.height()
        cx = x0 + w / 2.0
        top = float(NAME_H + BTN_H + 16)
        bottom = float(H - LABEL_H - 8)
        half = (w - 18) / 2.0
        fcx = cx + 10
        return {
            "name": QRectF(x0, 0, w, NAME_H),
            "mute": QRectF(x0 + 6, NAME_H + 4, half, BTN_H),
            "solo": QRectF(x0 + 12 + half, NAME_H + 4, half, BTN_H),
            "meter": QRectF(cx - 26, top, METER_W, bottom - top),
            "fader": QRectF(fcx - 18, top, 36, bottom - top),
            "label": QRectF(x0, H - LABEL_H, w, LABEL_H),
            "ft": top + CAP_H / 2.0,       # cap centre at volume 1.0
            "fb": bottom - CAP_H / 2.0,    # cap centre at volume 0.0
            "fcx": fcx,
        }

    def _zones_for(self, kind, i):
        if kind == "master":
            return self._zones(self.width() - MASTER_W, MASTER_W)
        sw, _, _ = self._metrics()
        try:
            idx = self._items().index((kind, i))
        except ValueError:
            return None
        return self._zones(self._strip_x(idx, sw), sw)

    def _hit(self, pos):
        """(kind, index, zone) under pos, or None."""
        sw, avail, _ = self._metrics()
        x = pos.x()
        if x >= self.width() - MASTER_W:
            kind, i = "master", 0
            z = self._zones(self.width() - MASTER_W, MASTER_W)
        else:
            items = self._items()
            idx = int((x + self._scroll) // sw)
            if x < 0 or x >= avail or not (0 <= idx < len(items)):
                return None
            kind, i = items[idx]
            z = self._zones(self._strip_x(idx, sw), sw)
        for name in ("name", "mute", "solo", "fader"):
            if kind == "master" and name in ("mute", "solo"):
                continue
            if z[name].contains(pos):
                return kind, i, name
        return None

    # ---------- meters ----------
    def tick(self):
        """Pull the engine's peaks into the (falling) meter levels. Called ~30x a second."""
        eng = self.engine
        changed = False
        entries = [(kind, i, self._obj(kind, i)) for kind, i in self._items()]
        entries.append(("master", 0, None))
        for kind, i, o in entries:
            if kind == "master":
                pk, eng.master_peak = eng.master_peak, 0.0
            else:
                pk, o.peak = o.peak, 0.0
            f = _frac(20.0 * math.log10(pk)) if pk > 1e-6 else 0.0
            old = self._hold.get((kind, i), 0.0)
            new = f if f >= old else max(f, old - 0.04)
            if abs(new - old) > 1e-4:
                changed = True
            self._hold[(kind, i)] = new
        self._ticks += 1
        if changed or self._ticks % 6 == 0:      # also catches mute / solo changed elsewhere
            self.update()

    # ---------- mouse ----------
    def _drag_to(self, y):
        kind, i = self._drag
        z = self._zones_for(kind, i)
        if z is None:
            return
        self._set(kind, i, (z["fb"] - y) / max(1.0, z["fb"] - z["ft"]))
        self.update()

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        hit = self._hit(e.position())
        if hit is None:
            return
        kind, i, zone = hit
        o = self._obj(kind, i)
        if zone == "name":
            if kind == "track":
                self.selected = i
                self.trackSelected.emit(i)
                self.update()
        elif zone == "mute" and o is not None:
            o.mute = not o.mute
            self.changed.emit(kind, i)
            self.update()
        elif zone == "solo" and o is not None:
            o.solo = not o.solo
            self.changed.emit(kind, i)
            self.update()
        elif zone == "fader":
            self._drag = (kind, i)
            self._drag_to(e.position().y())

    def mouseDoubleClickEvent(self, e):
        hit = self._hit(e.position())
        if hit is not None and hit[2] == "fader":      # double-click the fader: back to default
            self._set(hit[0], hit[1], DEFAULT_VOL)
            self.update()
        else:
            self.mousePressEvent(e)                    # fast M / S clicks must not be swallowed

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self._drag_to(e.position().y())

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = None
            self.update()

    def wheelEvent(self, e):
        ad = e.angleDelta().y() or e.angleDelta().x()
        if not ad:
            e.ignore()
            return
        hit = self._hit(e.position())
        if hit is not None and hit[2] == "fader" and not (e.modifiers() & Qt.ShiftModifier):
            kind, i, _ = hit
            self._set(kind, i, self._get(kind, i) + ad / 120.0 * 0.02)
        else:
            self._scroll -= ad / 120.0 * 60.0
            self._metrics()                            # clamp
        self.update()
        e.accept()

    # ---------- painting ----------
    def _paint_strip(self, p, kind, i, x0, w, alt):
        H = self.height()
        z = self._zones(x0, w)
        master = kind == "master"
        o = self._obj(kind, i)
        selected = (kind == "track" and i == self.selected)

        if master:
            name, color, mute, solo = "Master", QColor("#e6e9ec"), False, False
            vol = self._get("master", 0)
            bg = QColor("#2a2e32")
        else:
            if kind == "track":
                color = QColor(TRACK_COLORS[i % len(TRACK_COLORS)])
            else:
                color = QColor(TRACK_COLORS[o.color_index % len(TRACK_COLORS)])
            name, mute, solo = o.name, o.mute, o.solo
            vol = float(o.volume)
            bg = (QColor("#33383c") if selected
                  else QColor("#2f3337") if alt else QColor("#2b2f33"))
        p.fillRect(QRectF(x0, 0, w, H), bg)

        # colour bar + name
        p.setPen(Qt.NoPen)
        p.setBrush(color if not mute else QColor("#555b61"))
        p.drawRoundedRect(QRectF(x0 + 6, 8, w - 12, 4), 2, 2)
        nf = QFont(self.font())
        nf.setPixelSize(11)
        if selected or master:
            nf.setBold(True)
        if mute:
            nf.setStrikeOut(True)
        p.setFont(nf)
        p.setPen(QColor("#eef1f4") if (selected or master) else
                 QColor("#6d7379") if mute else QColor("#a9aeb4"))
        text = QFontMetrics(nf).elidedText(name, Qt.ElideRight, int(w - 10))
        p.drawText(QRectF(x0 + 5, 16, w - 10, 24), Qt.AlignCenter, text)

        # M / S
        if not master:
            bf = QFont(self.font())
            bf.setPixelSize(10)
            bf.setBold(True)
            p.setFont(bf)
            for key, label, on, on_col in (("mute", "M", mute, "#c98a2b"),
                                           ("solo", "S", solo, "#5cf05c")):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(on_col) if on else QColor("#3a3f44"))
                p.drawRoundedRect(z[key], 4, 4)
                p.setPen(QColor("#1c2023") if on else QColor("#9aa0a6"))
                p.drawText(z[key], Qt.AlignCenter, label)

        # meter
        mr = z["meter"]
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1b1f22"))
        p.drawRoundedRect(mr, 3, 3)
        lvl = self._hold.get((kind, i), 0.0)
        if lvl > 0.003:
            for lo, hi, col in ((0.0, _frac(-12.0), "#5cf05c"),
                                (_frac(-12.0), _frac(-3.0), "#e0b83a"),
                                (_frac(-3.0), 1.0, "#e5534b")):
                top_f = min(hi, lvl)
                if top_f > lo:
                    y1 = mr.bottom() - top_f * mr.height()
                    y0 = mr.bottom() - lo * mr.height()
                    p.fillRect(QRectF(mr.left() + 1, y1, mr.width() - 2, y0 - y1), QColor(col))

        # fader: slot, filled part, ticks, knob
        ft, fb, fcx = z["ft"], z["fb"], z["fcx"]
        ycap = fb - max(0.0, min(1.0, vol)) * (fb - ft)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1f2327"))
        p.drawRoundedRect(QRectF(fcx - 2.5, ft, 5, fb - ft), 2.5, 2.5)
        p.setBrush(QColor("#3f7d44") if mute else QColor("#5cf05c"))
        p.drawRoundedRect(QRectF(fcx - 2.5, ycap, 5, fb - ycap), 2.5, 2.5)
        p.setPen(QPen(QColor("#3c4146"), 1))
        for k in range(5):
            ty = fb - k / 4.0 * (fb - ft)
            p.drawLine(QPointF(fcx - 8, ty), QPointF(fcx + 8, ty))
        dragging = self._drag == (kind, i)
        cap = QRectF(fcx - CAP_W / 2.0, ycap - CAP_H / 2.0, CAP_W, CAP_H)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff") if dragging else QColor("#c9cdd2"))
        p.drawRoundedRect(cap, 3, 3)
        p.fillRect(QRectF(cap.left() + 4, ycap - 1, CAP_W - 8, 2), QColor("#1c2023"))

        # volume number
        lf = QFont(self.font())
        lf.setPixelSize(11)
        p.setFont(lf)
        p.setPen(QColor("#a9aeb4"))
        p.drawText(z["label"], Qt.AlignCenter, str(int(round(vol * 100))))

        p.setPen(QPen(QColor("#262a2d"), 1))
        p.drawLine(QPointF(x0 + w - 0.5, 0), QPointF(x0 + w - 0.5, H))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#2d3135"))
        sw, avail, _ = self._metrics()

        p.save()
        p.setClipRect(QRectF(0, 0, avail, H))
        for idx, (kind, i) in enumerate(self._items()):
            x0 = self._strip_x(idx, sw)
            if x0 + sw < 0 or x0 > avail:
                continue
            self._paint_strip(p, kind, i, x0, sw, idx % 2)
        p.restore()

        self._paint_strip(p, "master", 0, W - MASTER_W, MASTER_W, 0)
        p.setPen(QPen(QColor("#3f4449"), 1))
        p.drawLine(QPointF(W - MASTER_W, 0), QPointF(W - MASTER_W, H))


class MixerWindow(QWidget):
    """The mixer as its own window (opened with the Mixer button, the pattern menu or F9).
    The selected track's effect chain is edited in the Effects panel on the right."""
    changed = Signal(str, int)
    trackSelected = Signal(int)
    playToggled = Signal()
    fxVisibleChanged = Signal(bool)     # the Effects panel was shown / hidden (or the window was)

    FX_W = 310

    def __init__(self, engine, settings=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("S-Studio - Mixer")
        self._settings = settings
        self.engine = engine

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # slim top bar with the Effects toggle
        bar = QWidget()
        bar.setFixedHeight(34)
        bar.setStyleSheet("background: #25292d;")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 4, 10, 4)
        self.sel_lbl = QLabel("")
        self.sel_lbl.setStyleSheet("color: #aab0c4; font-weight: 600; background: transparent;")
        bl.addWidget(self.sel_lbl)
        bl.addStretch(1)
        self.fx_btn = QPushButton("Effects")
        self.fx_btn.setCheckable(True)
        self.fx_btn.setFixedHeight(24)
        self.fx_btn.setCursor(Qt.PointingHandCursor)
        self.fx_btn.setFocusPolicy(Qt.NoFocus)
        self.fx_btn.setToolTip("Show / hide the effects of the selected track")
        self.fx_btn.setStyleSheet(
            "QPushButton { background: #2a2f3a; color: #e6e8ee; border: none; "
            "border-radius: 6px; padding: 0 14px; font-size: 12px; }"
            "QPushButton:hover { background: #3a4150; }"
            "QPushButton:checked { background: #5cf05c; color: #1c2023; font-weight: 600; }")
        self.fx_btn.toggled.connect(self.set_fx_visible)
        bl.addWidget(self.fx_btn)
        outer.addWidget(bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.view = MixerView(engine)
        body.addWidget(self.view, 1)
        self.fx = FxPanel(engine)
        self.fx.setFixedWidth(self.FX_W)
        self.fx.closeRequested.connect(lambda: self.set_fx_visible(False))
        body.addWidget(self.fx)
        outer.addLayout(body, 1)

        self.view.changed.connect(self.changed)
        self.view.trackSelected.connect(self.trackSelected)

        want_fx = True
        if settings is not None:
            try:
                want_fx = bool(settings.value("mixerFx", True, bool))
            except Exception:
                pass
        self._fx_on = want_fx
        self.fx.setVisible(want_fx)
        self.fx_btn.blockSignals(True)
        self.fx_btn.setChecked(want_fx)
        self.fx_btn.blockSignals(False)

        self.resize(900 + (self.FX_W if want_fx else 0), 460)
        geo = settings.value("mixerGeometry") if settings is not None else None
        if geo:
            self.restoreGeometry(geo)

        # the main window's shortcuts don't reach this window, so repeat the useful ones
        QShortcut(QKeySequence(Qt.Key_Space), self, activated=lambda: self.playToggled.emit())
        QShortcut(QKeySequence(Qt.Key_F9), self, activated=self.hide)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.view.tick)
        self.set_selected(self.view.selected)

    # ---------- effects panel ----------
    def fx_visible(self):
        return self._fx_on

    def set_fx_visible(self, on):
        on = bool(on)
        if on != self._fx_on:
            self._fx_on = on
            if on:
                self.resize(self.width() + self.FX_W, self.height())
            else:
                self.resize(max(self.minimumWidth(), self.width() - self.FX_W), self.height())
            self.fx.setVisible(on)
            if self._settings is not None:
                try:
                    self._settings.setValue("mixerFx", on)
                except Exception:
                    pass
        if self.fx_btn.isChecked() != on:
            self.fx_btn.blockSignals(True)
            self.fx_btn.setChecked(on)
            self.fx_btn.blockSignals(False)
        self.fxVisibleChanged.emit(on and self.isVisible())

    def refresh_fx(self):
        """The engine's tracks were reloaded / changed: rebuild the panel for the selected one."""
        self.set_selected(self.view.selected)

    def set_selected(self, index):
        self.view.set_selected(index)
        tracks = self.engine.tracks
        track = tracks[index] if 0 <= index < len(tracks) else None
        self.fx.set_track(track)
        self.sel_lbl.setText(track.name if track is not None else "")

    # ---------- window events ----------
    def showEvent(self, e):
        super().showEvent(e)
        self.timer.start(30)
        self.fxVisibleChanged.emit(self._fx_on)

    def hideEvent(self, e):
        self.timer.stop()
        if self._settings is not None:
            try:
                self._settings.setValue("mixerGeometry", self.saveGeometry())
            except Exception:
                pass
        super().hideEvent(e)
        self.fxVisibleChanged.emit(False)