"""Colours, audio filters and the global stylesheet."""

AUDIO_FILTER = "Audio files (*.wav *.flac *.ogg *.mp3 *.aiff *.aif);;All files (*)"
AUDIO_EXTS = {".wav", ".flac", ".ogg", ".mp3", ".aiff", ".aif"}
SAMPLE_MIME = "application/x-sstudio-sample-path"

ACCENT = "#5cf05c"

TRACK_COLORS = [
    "#ffd23f", "#5cf05c", "#4ec9ff", "#ff8a3d",
    "#ff5c8a", "#b47cff", "#3ddbb0", "#ffec59",
    "#ff6f61", "#9be564", "#6ec6ff", "#ffb86b",
]

STYLE = """
QMainWindow, QWidget#root { background: #24272a; }
QLabel { color: #c9cdd6; font-size: 13px; }
QWidget#transport { background: #3a3f44; }
QWidget#plusArea { background: #2a2e32; }

QPushButton { background: #3a3f44; color: #e6e9ed; border: 1px solid #4b5157;
              border-radius: 8px; padding: 7px 12px; font-size: 12px; }
QPushButton:hover { background: #464c52; }

QLabel#bpmLabel { color: #b9bec4; font-size: 9px; }
QSpinBox#bpm { background: transparent; border: none; color: #ffffff;
               font-size: 19px; font-weight: 600; padding: 0px;
               selection-background-color: #5cf05c; selection-color: #1c2023; }
QSpinBox#bpm:focus { color: #5cf05c; }
QLabel#statLabel { color: #b9bec4; font-size: 9px; }
QLabel#statValue { color: #ffffff; font-size: 12px; }

QFrame#drawer { background: #2e3236; border: 1px solid #474d53; border-radius: 14px; }
QLabel#drawerTitle { color: #ffffff; font-size: 15px; font-weight: 700; }
QLabel#drawerSub { color: #9aa0a6; font-size: 12px; }
QLabel#sample { color: #8f959b; font-size: 12px; }
QLabel#pctLabel { background: #24272a; border: 1px solid #3d4247; border-radius: 6px;
                  color: #ffffff; padding: 3px 4px; font-size: 11px; }
QPushButton#small { background: #3a3f44; border: 1px solid #4b5157; border-radius: 8px;
                    padding: 7px 10px; color: #e6e9ed; font-size: 12px; }
QPushButton#small:hover { background: #464c52; }
QPushButton#small:checked { background: #5cf05c; border: none; color: #1c2023;
                            font-weight: 600; }
QPushButton#closeX { background: transparent; border: none; color: #b7bcc2; font-size: 15px; }
QPushButton#closeX:hover { color: #ffffff; }
QPushButton#mute { background: #3a3f44; border: 1px solid #4b5157; border-radius: 8px;
                   padding: 7px 10px; color: #e6e9ed; font-size: 12px; }
QPushButton#mute:checked { background: #ff4d6d; border: none; color: #ffffff; font-weight: 600; }

QSlider::groove:horizontal { height: 5px; background: #1f2326; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #5cf05c; border-radius: 2px; }
QSlider::handle:horizontal { background: #ffffff; width: 14px; margin: -5px 0; border-radius: 7px; }

QListWidget#browser { background: #24272a; border: 1px solid #3d4247; border-radius: 8px;
                      color: #c9cdd6; font-size: 13px; outline: none; padding: 4px; }
QListWidget#browser::item { padding: 6px 8px; border-radius: 6px; }
QListWidget#browser::item:hover { background: #33383c; }
QListWidget#browser::item:selected { background: #5cf05c; color: #1c2023; }

QMenu { background: #2e3236; color: #e6e9ed; border: 1px solid #4a5056; padding: 6px; }
QMenu::item { padding: 8px 22px; border-radius: 6px; font-size: 13px; }
QMenu::item:selected { background: #5cf05c; color: #1c2023; }
QMenu::separator { height: 1px; background: #454b51; margin: 5px 8px; }

QToolTip { background: #1e2226; color: #e6e9ed; border: 1px solid #4b5157; padding: 4px; }
"""