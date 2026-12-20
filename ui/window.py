"""Main window: rack / playlist / piano roll wired to the engine."""
import json
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "ui"

from PySide6.QtCore import QPoint, QSettings, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QInputDialog, QMainWindow, QMenu, QMessageBox,
    QStackedWidget, QVBoxLayout, QWidget,
)

from engine import Engine, MAX_STEPS, STEPS, pack_notes, step_notes, step_notes_ex
from .drawers import SamplesDrawer, SoundDrawer
from .piano import PianoKeyboard
from .piano_roll import PianoRoll
from .playlist import PlaylistWidget, PlusArea
from .rack import RackView
from .theme import AUDIO_FILTER
from .transport import TransportBar
from .bottom_panel import BottomPanel
from .clip_editor import ClipEditor
from .mixer import MixerWindow
from .synth_window import SynthEditor

# ---- UI size ---------------------------------------------------------------
# Windows display scaling (125%, 150%...) makes the whole app look zoomed.
# DEFAULT_UI_SCALE shrinks or grows everything on top of that:
#   1.0 = exactly how Windows scales it     0.8 = smaller     0.67 = much smaller
# Try a value without editing this file (PowerShell):
#   $env:S_STUDIO_SCALE = "0.6"; python main.py
# Qt only reads the scale when the QApplication is created, so this runs when
# this module is imported - import ui.window BEFORE creating QApplication.
DEFAULT_UI_SCALE = 0.7


def _apply_ui_scale():
    if QGuiApplication.instance() is not None:
        print("[S-Studio] UI scale NOT applied: the QApplication was created before "
              "ui.window was imported. Move the import above the QApplication line.",
              flush=True)
        return
    if "S_STUDIO_SCALE" in os.environ:
        try:
            scale = float(os.environ["S_STUDIO_SCALE"])
        except ValueError:
            print(f"[S-Studio] ignoring invalid S_STUDIO_SCALE="
                  f"{os.environ['S_STUDIO_SCALE']!r}", flush=True)
            scale = DEFAULT_UI_SCALE
    elif "QT_SCALE_FACTOR" in os.environ:
        return                                  # the user set Qt's own variable: respect it
    else:
        scale = DEFAULT_UI_SCALE
    if 0.3 <= scale <= 4.0:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:g}"


_apply_ui_scale()


def _asset_path(rel):
    """Resolve an asset both from source and from a frozen PyInstaller exe."""
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        bundle_dir = getattr(sys, "_MEIPASS", exe_dir)
        for base in (bundle_dir, exe_dir):
            candidate = os.path.join(base, rel)
            if os.path.isfile(candidate):
                return candidate
        return os.path.join(bundle_dir, rel)
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(project_root, rel)


class RootWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.resize_cb = None

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.resize_cb:
            self.resize_cb()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("S-Studio")
        icon_file = _asset_path(os.path.join("assets", "app.png"))
        if os.path.isfile(icon_file):
            icon = QIcon(icon_file)
            self.setWindowIcon(icon)
            app = QApplication.instance()
            if app is not None:
                app.setWindowIcon(icon)         # dialogs / message boxes inherit it too
        # never open bigger than the screen (matters on small / high-scaling displays)
        avail = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(min(1180, avail.width() - 40), min(780, avail.height() - 60))
        self.engine = Engine()
        self.selected = 0
        self.last_dir = ""

        self.settings = QSettings("S-Studio", "Browser")
        self.project_path = None            # the .ssp file this project was last saved to / loaded from
        self.samples_dir = self._initial_samples_dir()

        self.root = RootWidget()
        self.root.setObjectName("root")
        self.setCentralWidget(self.root)
        lay = QVBoxLayout(self.root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.main_stack = QStackedWidget()
        self.rack_view = RackView(self.engine)
        self.rack = self.rack_view.rack
        self.pattern_bar = self.rack_view.pattern_bar
        self.main_stack.addWidget(self.rack_view)

        self.playlist = PlaylistWidget(self.engine)
        self.main_stack.addWidget(self.playlist)
        lay.addWidget(self.main_stack, 1)

        self.plus_area = PlusArea()
        self.plus_area.plusClicked.connect(self.on_add_track)
        self.plus_area.sideClicked.connect(self.toggle_samples_drawer)
        self.plus_area.modeChanged.connect(self.on_mode_changed)
        self.plus_area.viewChanged.connect(self.on_view_changed)
        self.plus_area.mixerClicked.connect(self.toggle_mixer)
        lay.addWidget(self.plus_area)

        self.transport = TransportBar()
        lay.addWidget(self.transport)

        self.bottom_stack = QStackedWidget()
        self.piano = PianoKeyboard()
        self.piano_roll = PianoRoll(self.engine)
        self.bottom_stack.addWidget(self.piano)
        self.bottom_stack.addWidget(self.piano_roll)
        self.bottom_stack.setCurrentWidget(self.piano)
        self.bottom_panel = BottomPanel(self.bottom_stack, self.settings)
        self.bottom_panel.set_limit_provider(self._bottom_max_height)
        lay.addWidget(self.bottom_panel)

        self.sound_drawer = SoundDrawer(self.root)
        self.samples_drawer = SamplesDrawer(self.samples_dir, self.root)
        self.sound_drawer.hide()
        self.samples_drawer.hide()
        self.root.resize_cb = self._layout_drawers

        self.mixer = MixerWindow(self.engine, self.settings, self)
        self.mixer.changed.connect(self.on_mixer_changed)
        self.mixer.trackSelected.connect(self.select_track)
        self.mixer.playToggled.connect(self.toggle_play)
        self.mixer.fxVisibleChanged.connect(self.transport.fx_btn.setChecked)
        self.mixer.synthRequested.connect(self.open_synth)
        self._synth_editors = {}                      # id(track) -> (track, SynthEditor)

        self.rack.set_knobs_visible(self.settings.value("rackKnobs", True, bool))
        self.rack.knobsVisibleChanged.connect(
            lambda on: self.settings.setValue("rackKnobs", on))
        self._connect_signals()
        self.on_view_changed("rack")
        self.sync_from_engine()
        self._layout_drawers()

        QShortcut(QKeySequence(Qt.Key_Space), self, activated=self.toggle_play)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.bottom_panel.toggle_open)
        QShortcut(QKeySequence(Qt.Key_F9), self, activated=self.toggle_mixer)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_playhead)
        self.timer.start(30)

        self._clip_editor = None
        self._resync_timer = QTimer(self)             # re-stretch synced loops after a BPM change
        self._resync_timer.setSingleShot(True)
        self._resync_timer.setInterval(300)
        self._resync_timer.timeout.connect(self._resync_clips)
        self._warm_timer = QTimer(self)               # re-render synth notes after a BPM change
        self._warm_timer.setSingleShot(True)
        self._warm_timer.setInterval(300)
        self._warm_timer.timeout.connect(self.engine.warm_synths)

        self.engine.start()

    # ---------- wiring ----------
    def _connect_signals(self):
        t = self.transport
        t.sliders_btn.clicked.connect(self.toggle_sound_drawer)
        t.mixer_btn.clicked.connect(self.toggle_samples_drawer)
        t.rev_btn.clicked.connect(self.on_rewind)
        t.play_btn.clicked.connect(self.toggle_play)
        t.bpm_box.valueChanged.connect(self.on_bpm_changed)
        t.ctrl_btn.clicked.connect(self.show_pattern_menu)
        t.preview_btn.clicked.connect(self.on_preview)
        t.fx_btn.clicked.connect(self.toggle_fx_drawer)

        r = self.rack
        r.trackSelected.connect(self.select_track)
        r.samplesDropped.connect(self.on_samples_dropped)
        r.patternChanged.connect(self._on_pattern_changed)
        r.trackChanged.connect(self._on_track_changed)
        r.removeTrackRequested.connect(self.on_remove_track)
        r.play_from_start_btn.clicked.connect(self.play_from_start)
        r.menu_btn.clicked.connect(self.show_pattern_menu)

        self.pattern_bar.patternSelected.connect(self.on_pattern_selected)
        self.pattern_bar.newPatternRequested.connect(self.on_new_pattern)

        p = self.playlist
        p.patternSelected.connect(self.on_pattern_selected)
        p.playlistChanged.connect(self._on_playlist_changed)
        p.clipOpened.connect(self.open_clip_editor)
        p.play_from_start_btn.clicked.connect(self.play_from_start)
        p.menu_btn.clicked.connect(self.show_pattern_menu)

        self.piano.noteOn.connect(self.on_note_on)
        self.piano.noteOff.connect(self.on_note_off)
        # rack and roll scroll together along long patterns
        self.rack.hscrollChanged.connect(
            lambda v: self.piano_roll.set_hscroll(v, emit=False))
        self.piano_roll.hscrollChanged.connect(
            lambda v: self.rack.set_hscroll(v, emit=False))
        self.piano_roll.noteToggled.connect(self.on_roll_note_toggled)
        self.piano_roll.notePreview.connect(self.on_roll_note_preview)
        self.piano_roll.notesMoved.connect(self.on_roll_notes_moved)
        self.piano_roll.notesResized.connect(self.on_roll_notes_resized)

        s = self.sound_drawer
        s.closeRequested.connect(self.toggle_sound_drawer)
        s.volumeChanged.connect(self.on_volume)
        s.muteToggled.connect(self.on_mute)
        s.masterChanged.connect(self.on_master)
        s.loadSampleRequested.connect(self.on_load_sample)
        s.resetSampleRequested.connect(self.on_reset_sample)

        d = self.samples_drawer
        d.closeRequested.connect(self.toggle_samples_drawer)
        d.folderChosen.connect(self.on_samples_dir_chosen)
        d.sampleActivated.connect(self.on_browser_sample_activated)

    # ---------- samples folder ----------
    def _initial_samples_dir(self):
        saved = self.settings.value("samplesDir", "", str)
        if saved and os.path.isdir(saved):
            return saved
        if getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(sys.executable)
            bundle_dir = getattr(sys, "_MEIPASS", exe_dir)
            candidates = [os.path.join(exe_dir, "samples"),
                          os.path.join(bundle_dir, "samples")]
        else:
            project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            candidates = [os.path.join(project_root, "samples")]
        for c in candidates:
            if os.path.isdir(c):
                return c
        return ""

    def on_samples_dir_chosen(self, path):
        self.samples_dir = path
        self.settings.setValue("samplesDir", path)
        self.samples_drawer.set_root_dir(path)

    def on_browser_sample_activated(self, path):
        self.load_sample_into_track(self.selected, path)

    def load_sample_into_track(self, track_index, path):
        if not (0 <= track_index < len(self.engine.tracks)):
            return False
        try:
            self.engine.set_sample(track_index, path)
        except Exception as exc:
            QMessageBox.warning(self, "Couldn't load sample",
                                f"{os.path.basename(path)}\n\n{exc}")
            return False
        self.last_dir = os.path.dirname(path)
        self._refresh_synth_editor(track_index)
        self.select_track(track_index)
        self.rack.update()
        self.piano_roll.update()
        self.engine.preview(track_index)
        return True

    def on_samples_dropped(self, track_index, paths):
        if not paths:
            return
        idx = max(0, track_index)
        loaded_any = False
        warnings = []
        for path in paths:
            if idx >= len(self.engine.tracks):
                break
            try:
                self.engine.set_sample(idx, path)
                loaded_any = True
                self._refresh_synth_editor(idx)
            except Exception as exc:
                warnings.append(f"{os.path.basename(path)}: {exc}")
            idx += 1
        if loaded_any:
            self.select_track(min(track_index, len(self.engine.tracks) - 1))
            self.engine.preview(self.selected)
            self.rack.update()
            self.piano_roll.update()
        if warnings:
            QMessageBox.warning(self, "Couldn't load some samples", "\n\n".join(warnings))

    # ---------- drawers ----------
    def _layout_drawers(self):
        w = self.root.width()
        h = self.root.height()
        dw = 330
        self.sound_drawer.setGeometry(10, 10, dw, h - 20)
        self.samples_drawer.setGeometry(max(10, w - dw - 10), 10, dw, h - 20)
        panel = getattr(self, "bottom_panel", None)
        if panel is not None:
            panel.refit()

    def _bottom_max_height(self):
        """Tallest the piano area can be without squeezing the rest of the UI."""
        main = self.main_stack
        main_min = max(main.minimumSizeHint().height(), main.minimumHeight(), 0)
        other = (main_min + self.plus_area.height() + self.transport.height()
                 + self.bottom_panel.header.height())
        return self.root.height() - other

    def toggle_sound_drawer(self):    
        show = not self.sound_drawer.isVisible()
        if show:
            self.samples_drawer.hide()
            self.transport.mixer_btn.setChecked(False)
            self.transport.fx_btn.setChecked(False)
            self.plus_area.set_side_open(False)
            if self.engine.tracks:
                self.sound_drawer.set_track(self.engine.tracks[self.selected])
        self.sound_drawer.setVisible(show)
        if show:
            self.sound_drawer.raise_()
        self.transport.sliders_btn.setChecked(show)

    def toggle_samples_drawer(self):
        show = not self.samples_drawer.isVisible()
        if show:
            self.sound_drawer.hide()
            self.transport.sliders_btn.setChecked(False)
            self.transport.fx_btn.setChecked(False)
        self.samples_drawer.setVisible(show)
        if show:
            self.samples_drawer.raise_()
        self.transport.mixer_btn.setChecked(show)
        self.plus_area.set_side_open(show)

    def toggle_fx_drawer(self):
        """FX button: show the mixer with its Effects panel, or hide the panel if it's already up."""
        if self.mixer.isVisible() and self.mixer.fx_visible():
            self.mixer.set_fx_visible(False)
            return
        self.mixer.set_fx_visible(True)
        if not self.mixer.isVisible():
            self.mixer.show()
        self.mixer.raise_()
        self.mixer.activateWindow()

    # ---------- mixer ----------
    def toggle_mixer(self):
        if self.mixer.isVisible():
            self.mixer.hide()
        else:
            self.mixer.show()
            self.mixer.raise_()
            self.mixer.activateWindow()

    def on_mixer_changed(self, kind, index):
        """A fader / mute / solo moved in the mixer: refresh whatever else shows it."""
        if kind == "track":
            self._on_track_changed(index)
            self.rack.update()
            self.piano_roll.update()
        elif kind == "lane":
            self.playlist.update()
        else:
            self.sound_drawer.set_master(int(round(self.engine.master * 100)))

    # ---------- view / bottom mode ----------
    def on_view_changed(self, mode):
        if mode == "playlist":
            self.main_stack.setCurrentWidget(self.playlist)
        else:
            self.main_stack.setCurrentWidget(self.rack_view)

    def on_mode_changed(self, mode):
        if mode == "keys":
            self.bottom_stack.setCurrentWidget(self.piano)
            self.bottom_panel.set_title("Piano")
            self.bottom_panel.set_open(True)
        elif mode == "roll":
            self.bottom_stack.setCurrentWidget(self.piano_roll)
            self.bottom_panel.set_title("Piano roll")
            self.bottom_panel.set_open(True)
            self.piano_roll.update()

    # ---------- patterns / playlist ----------
    def _reset_hscroll(self):
        self.rack.set_hscroll(0.0)
        self.piano_roll.set_hscroll(0.0)

    def on_pattern_selected(self, index):
        if 0 <= index < len(self.engine.patterns):
            self.engine.set_active_pattern(index)
            self._reset_hscroll()
            self.pattern_bar.rebuild()
            self.rack.update()
            self.playlist.update()
            self.piano_roll.update()

    def on_new_pattern(self):
        idx = self.engine.add_pattern()
        self.engine.set_active_pattern(idx)
        self._reset_hscroll()
        self.pattern_bar.rebuild()
        self.rack.update()
        self.playlist.update()
        self.piano_roll.update()

    def _on_pattern_changed(self):
        self.piano_roll.update()
        self.playlist.update()

    def _on_playlist_changed(self):
        self.playlist.update()

    def _on_track_changed(self, index):
        if self.engine.tracks and 0 <= index < len(self.engine.tracks):
            if index == self.selected:
                self.sound_drawer.set_track(self.engine.tracks[index])
        self.playlist.update()

    # ---------- track selection / controls ----------
    def select_track(self, index, preview=False):
        if not self.engine.tracks:
            return
        index = max(0, min(index, len(self.engine.tracks) - 1))
        self.selected = index
        self.mixer.set_selected(index)
        self.rack.set_selected(index)
        self.piano_roll.set_selected(index)
        self.sound_drawer.set_track(self.engine.tracks[index])
        if preview:
            self.engine.preview(index)

    def on_volume(self, v):
        if not self.engine.tracks:
            return
        self.engine.tracks[self.selected].volume = v / 100.0
        self.rack.update()

    def on_mute(self, on):
        if not self.engine.tracks:
            return
        self.engine.tracks[self.selected].mute = on
        self.rack.update()
        self.piano_roll.update()

    def on_master(self, v):
        self.engine.master = v / 100.0

    def on_load_sample(self):
        t = self.selected
        start = (self.last_dir or self.samples_drawer.current_dir()
                 or self.samples_dir)
        path, _ = QFileDialog.getOpenFileName(
            self, f"Load sample for {self.engine.tracks[t].name}", start, AUDIO_FILTER)
        if not path:
            return
        self.load_sample_into_track(t, path)

    def on_reset_sample(self):
        if not self.engine.tracks:
            return
        self.engine.reset_sample(self.selected)
        self.select_track(self.selected)
        self.rack.update()
        self.piano_roll.update()

    # ---------- transport ----------
    def toggle_play(self):
        if self.engine.playing:
            self.engine.stop()
            self.transport.set_playing(False)
        else:
            self.engine.play()
            self.transport.set_playing(True)

    def play_from_start(self):
        self.engine.play()
        self.transport.set_playing(True)

    def on_rewind(self):
        self.engine.rewind()
        self.transport.set_playing(self.engine.playing)

    def on_bpm_changed(self, value):
        self.engine.bpm = int(value)
        self._resync_timer.start()                    # debounced: stretching can take a moment
        self._warm_timer.start()
        self.playlist.update()

    def _resync_clips(self):
        eng = self.engine
        synced = [c for lane in eng.lanes for c in lane.clips if c.sync]
        if not synced:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for clip in synced:
                try:
                    eng.prepare_clip(clip)
                except Exception:
                    pass
        finally:
            QApplication.restoreOverrideCursor()
        self.playlist.update()

    def open_clip_editor(self, clip):
        if self._clip_editor is not None:
            self._clip_editor.close()
        dlg = ClipEditor(self.engine, clip, self)
        dlg.changed.connect(self.playlist.update)
        dlg.destroyed.connect(lambda *_: setattr(self, "_clip_editor", None))
        self._clip_editor = dlg
        dlg.show()

    def on_preview(self):
        if self.engine.tracks:
            self.engine.preview(self.selected)

    def on_add_track(self):
        if len(self.engine.tracks) >= 16:
            return
        self.engine.add_track()
        self.select_track(len(self.engine.tracks) - 1)
        self.rack.update()
        self.playlist.update()
        self.piano_roll.update()

    def on_remove_track(self, i):
        eng = self.engine
        if not (0 <= i < len(eng.tracks)) or len(eng.tracks) <= 1:
            return
        tr = eng.tracks[i]
        if QMessageBox.question(
                self, "Remove track",
                f'Remove "{tr.name}" and all its notes in every pattern?\n'
                "This can't be undone.") != QMessageBox.Yes:
            return

        entry = self._synth_editors.pop(id(tr), None)      # close its S-Synth window
        if entry is not None:
            entry[1].close()

        if not eng.remove_track(i):
            return

        if i < self.selected:                              # keep the same track selected
            sel = self.selected - 1
        else:
            sel = min(self.selected, len(eng.tracks) - 1)

        self.piano_roll._sel = set()                       # selection belonged to the old rows
        self.mixer.view._hold.clear()                      # meter levels are keyed by index
        self.rack.tracks_changed()
        self.select_track(sel)
        self.rack.update()
        self.playlist.update()
        self.piano_roll.update()

    def _refresh_synth_editor(self, track_index):
        if not (0 <= track_index < len(self.engine.tracks)):
            return
        entry = self._synth_editors.get(id(self.engine.tracks[track_index]))
        if entry is not None:
            entry[1]._sync()                               # updates the "S-Synth on" button

    # ---------- note helpers ----------
    def _add_note_to_step(self, track_index, step, semitone, vel=1.0):
        if not (0 <= track_index < len(self.engine.tracks)):
            return
        entry = self.engine.get_step(track_index, step)
        notes = list(step_notes_ex(entry))
        if any(n[0] == semitone for n in notes):
            return
        notes.append((semitone, vel, 1))
        self.engine.set_step(track_index, step, pack_notes(notes))
        self.rack.update()
        self.piano_roll.update()

    # ---------- piano / roll ----------
    def on_note_on(self, midi):
        semis = midi - 60
        if (self.transport.rec_btn.isChecked()
                and self.engine.playing and self.engine.tracks):
            st = self.engine.playhead_pattern_step()     # absolute step inside the pattern
            if 0 <= st < MAX_STEPS:
                self._add_note_to_step(self.selected, st, semis)
        if self.engine.tracks:
            self.engine.preview_pitched(self.selected, semis)

    def on_note_off(self, midi):
        pass

    def on_roll_note_toggled(self, step, semitone, on):
        if not self.engine.tracks:
            return
        if on:
            self._add_note_to_step(self.selected, step, semitone)
            self.engine.preview_pitched(self.selected, semitone)
        else:
            entry = self.engine.get_step(self.selected, step)
            notes = [n for n in step_notes_ex(entry) if n[0] != semitone]
            self.engine.set_step(self.selected, step, pack_notes(notes))
            self.rack.update()
            self.piano_roll.update()

    def on_roll_notes_moved(self, moves):
        """moves: [(old_step, old_semi, new_step, new_semi), ...] applied together."""
        if not self.engine.tracks or not moves:
            return
        t = self.selected
        work = {}                           # step -> working copy of that step's notes

        def notes_at(step):
            if step not in work:
                work[step] = list(step_notes_ex(self.engine.get_step(t, step)))
            return work[step]

        lifted = []                         # take every moving note out first...
        for old_step, old_semi, new_step, new_semi in moves:
            lst = notes_at(old_step)
            for i, (s, v, l) in enumerate(lst):
                if s == old_semi:
                    lifted.append((new_step, new_semi, v, l))
                    del lst[i]
                    break
        for new_step, new_semi, vel, length in lifted:   # ...then drop them at their new places
            lst = notes_at(new_step)
            if not any(n[0] == new_semi for n in lst):
                lst.append((new_semi, vel, length))
        for step, lst in work.items():
            self.engine.set_step(t, step, pack_notes(lst))
        if moves[0][1] != moves[0][3]:
            self.engine.preview_pitched(t, moves[0][3])
        self.rack.update()
        self.piano_roll.update()

    def on_roll_notes_resized(self, items):
        """items: [(step, semitone, new_length), ...]"""
        if not self.engine.tracks or not items:
            return
        t = self.selected
        for step, semi, length in items:
            notes = [(s, v, length if s == semi else l)
                     for s, v, l in step_notes_ex(self.engine.get_step(t, step))]
            self.engine.set_step(t, step, pack_notes(notes))
        self.rack.update()
        self.piano_roll.update()

    def on_roll_note_preview(self, semitone):
        if self.engine.tracks:
            self.engine.preview_pitched(self.selected, semitone)

    # ---------- menu / save / load / export ----------
    def show_pattern_menu(self):
        menu = QMenu(self)
        a_clear = menu.addAction("Clear active pattern")
        a_reset = menu.addAction("Reset to default")
        menu.addSeparator()
        a_save = menu.addAction("Save project…")
        a_open = menu.addAction("Load project…")
        menu.addSeparator()
        a_export = menu.addAction("Export WAV…")
        a_add = menu.addAction("Add track")
        a_remove = menu.addAction("Remove selected track")
        a_mixer = menu.addAction("Mixer  (F9)")
        a_synth = menu.addAction("S-Synth (selected track)…")

        sender = self.sender()
        if sender is self.transport.ctrl_btn:
            pos = sender.mapToGlobal(QPoint(0, sender.height()))
        else:
            pos = sender.mapToGlobal(QPoint(sender.width(), 0))
        chosen = menu.exec(pos)
        if chosen == a_clear:
            self.engine.clear_pattern()
            self.rack.update()
            self.piano_roll.update()
        elif chosen == a_reset:
            self.engine.load_default_pattern()
            self._reset_hscroll()
            self.pattern_bar.rebuild()
            self.rack.update()
            self.playlist.update()
            self.piano_roll.update()
        elif chosen == a_save:
            self.on_save()
        elif chosen == a_open:
            self.on_open()
        elif chosen == a_export:
            self.on_export_wav()
        elif chosen == a_add:
            self.on_add_track()
        elif chosen == a_remove:
            self.on_remove_track(self.selected)
        elif chosen == a_mixer:
            self.toggle_mixer()
        elif chosen == a_synth:
            self.open_synth()

    # ---------- projects (.ssp = S-Studio project) ----------
    PROJECT_EXT = ".ssp"

    def _project_dir(self):
        if self.project_path:
            return os.path.dirname(self.project_path)
        d = self.settings.value("lastProjectDir", "", str)
        return d if d and os.path.isdir(d) else os.path.expanduser("~")

    def _set_project(self, path):
        self.project_path = path
        if path:
            self.settings.setValue("lastProjectDir", os.path.dirname(path))
            name = os.path.splitext(os.path.basename(path))[0]
            self.setWindowTitle(f"{name} - S-Studio")
        else:
            self.setWindowTitle("S-Studio")

    def on_save(self):
        start = (os.path.splitext(os.path.basename(self.project_path))[0]
                 if self.project_path else "project") + self.PROJECT_EXT
        path, _ = QFileDialog.getSaveFileName(
            self, "Save project", os.path.join(self._project_dir(), start),
            "S-Studio project (*.ssp)")
        if not path:
            return
        if not path.lower().endswith(self.PROJECT_EXT):
            path += self.PROJECT_EXT
        tmp = path + ".tmp"
        try:
            # write to a temp file first, so a crash or full disk can't wreck an existing project
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.engine.to_dict(), f, indent=2)
            os.replace(tmp, path)
        except Exception as exc:
            try:
                os.remove(tmp)
            except OSError:
                pass
            QMessageBox.warning(self, "Save failed", str(exc))
            return
        self._set_project(path)

    def on_open(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Load project", self._project_dir(),
            "S-Studio projects (*.ssp *.json);;S-Studio project (*.ssp);;"
            "Old projects (*.json);;All files (*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            warnings = self.engine.from_dict(data)
        except Exception as exc:
            QMessageBox.warning(self, "Could not open project", f"{path}\n\n{exc}")
            return
        # an old .json project becomes a .ssp the next time you save: Save opens with its name
        self._set_project(path if path.lower().endswith(self.PROJECT_EXT) else
                          os.path.splitext(path)[0] + self.PROJECT_EXT)
        self.sync_from_engine()
        if warnings:
            QMessageBox.warning(self, "Some samples were missing", "\n\n".join(warnings))

    def on_export_wav(self):
        bars, ok = QInputDialog.getInt(
            self, "Export WAV",
            f"Bars to render (playlist has {self.engine.loop_bars}):",
            self.engine.loop_bars, 1, 9999, 1)
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export WAV", "beat.wav", "WAV (*.wav)")
        if not path:
            return
        if not path.lower().endswith(".wav"):
            path += ".wav"
        try:
            dur = self.engine.render_to_wav(path, bars=bars)
        except Exception as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            return
        QMessageBox.information(
            self, "Exported", f"Saved {bars} bar(s) ({dur:.1f}s) to:\n{path}")

    # ---------- sync / polling ----------
    # ---------- S-Synth ----------
    def open_synth(self, index=None):
        """Open the S-Synth editor of a track (the selected one by default)."""
        eng = self.engine
        if index is None:
            index = self.selected
        if not (0 <= index < len(eng.tracks)):
            return
        for key in [k for k, (t, _e) in self._synth_editors.items() if t not in eng.tracks]:
            self._synth_editors.pop(key)[1].close()           # that track was replaced / removed
        tr = eng.tracks[index]
        entry = self._synth_editors.get(id(tr))
        if entry is None:
            ed = SynthEditor(eng, tr, play_note=lambda semis, t=tr: self._play_synth_note(t, semis),
                             title=tr.name, parent=self)
            self._synth_editors[id(tr)] = (tr, ed)
        else:
            ed = entry[1]
            ed.set_title(tr.name)
        ed.show()
        ed.raise_()
        ed.activateWindow()

    def _play_synth_note(self, tr, semis):
        if tr in self.engine.tracks:
            self.engine.preview_pitched(self.engine.tracks.index(tr), semis)

    def _close_synth_editors(self):
        for _t, ed in self._synth_editors.values():
            ed.close()
        self._synth_editors = {}

    def sync_from_engine(self):
        self._close_synth_editors()                       # a loaded project has new tracks
        self.transport.bpm_box.blockSignals(True)
        self.transport.bpm_box.setValue(int(self.engine.bpm))
        self.transport.bpm_box.blockSignals(False)
        self.transport.set_playing(self.engine.playing)
        self.sound_drawer.set_master(int(round(self.engine.master * 100)))
        self._reset_hscroll()
        self.pattern_bar.rebuild()
        self.select_track(min(self.selected, len(self.engine.tracks) - 1))
        self.rack.update()
        self.playlist.update()
        self.piano_roll.update()
        self.mixer.refresh_fx()
        self._resync_clips()

    def update_playhead(self):
        playing = self.engine.playing
        bar = self.engine.current_bar if playing else -1
        step = self.engine.current_step if playing else -1
        progress = self.engine.step_progress if playing else 0.0
        epoch = self.engine.epoch
        pstep = self.engine.playhead_pattern_step() if playing else -1   # step inside the pattern
        self.rack.update_playhead(pstep, playing, progress, epoch)
        self.playlist.update_playhead(bar, step if step >= 0 else 0,
                                     playing, progress, epoch)
        self.piano_roll.update_playhead(pstep, playing, progress, epoch)
        self.piano_roll.set_recording(self.transport.rec_btn.isChecked())

    def closeEvent(self, event):
        self._close_synth_editors()
        self.mixer.close()
        self.engine.shutdown()
        super().closeEvent(event)


if __name__ == "__main__":
    from PySide6.QtWidgets import QApplication
    from ui.theme import STYLE
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())