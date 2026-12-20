"""S-Studio: beat maker. Run with:  python main.py"""
import sys

from PySide6.QtWidgets import QApplication

from ui.theme import STYLE
from ui.window import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()