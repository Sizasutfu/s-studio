"""S-Studio: beat maker. Run with:  python main.py"""
import sys

# Import ui.window BEFORE creating QApplication so the UI scale applies.
from ui.window import MainWindow
from ui.theme import STYLE
from PySide6.QtWidgets import QApplication


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SStudio.App")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()