"""Sample browser: lists sub-folders and audio files; drags files out.

Drag one or more audio files onto the playlist to drop them in as loops (or onto a channel
rack track to load them as that track's sample)."""
import os

from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDrag, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem

from .theme import AUDIO_EXTS, SAMPLE_MIME


class SampleBrowser(QListWidget):
    """Lists sub-folders + audio files; drags out selected audio paths."""

    directoryChanged = Signal(str)  # emitted with the new current path

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setUniformItemSizes(True)
        self.current_dir = ""

    def set_directory(self, path):
        self.clear()
        if not path or not os.path.isdir(path):
            self.addItem(self._placeholder("(no folder selected)"))
            self.current_dir = ""
            self.directoryChanged.emit("")
            return
        self.current_dir = os.path.abspath(path)
        try:
            entries = os.listdir(self.current_dir)
        except OSError:
            self.addItem(self._placeholder("(cannot read folder)"))
            self.directoryChanged.emit(self.current_dir)
            return

        parent = os.path.dirname(self.current_dir)
        if parent and parent != self.current_dir:
            up = QListWidgetItem("⬆  ..")
            up.setData(Qt.UserRole, parent)
            up.setData(Qt.UserRole + 1, "up")
            up.setToolTip(parent)
            self.addItem(up)

        dirs, files = [], []
        for entry in entries:
            full = os.path.join(self.current_dir, entry)
            if os.path.isdir(full):
                dirs.append((entry, full))
            elif os.path.isfile(full) and os.path.splitext(entry)[1].lower() in AUDIO_EXTS:
                files.append((entry, full))

        for name, full in sorted(dirs, key=lambda x: x[0].lower()):
            item = QListWidgetItem(f"📁  {name}")
            item.setData(Qt.UserRole, full)
            item.setData(Qt.UserRole + 1, "dir")
            item.setToolTip(full)
            self.addItem(item)

        for name, full in sorted(files, key=lambda x: x[0].lower()):
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, full)
            item.setData(Qt.UserRole + 1, "file")
            item.setToolTip(full)
            self.addItem(item)

        if self.count() == 0:
            self.addItem(self._placeholder("(empty folder)"))
        self.directoryChanged.emit(self.current_dir)

    @staticmethod
    def _placeholder(text):
        item = QListWidgetItem(text)
        item.setFlags(Qt.NoItemFlags)
        return item

    def startDrag(self, supportedActions):
        paths = [
            it.data(Qt.UserRole)
            for it in self.selectedItems()
            if it.data(Qt.UserRole + 1) == "file"
        ]
        if not paths:
            return
        md = QMimeData()
        md.setData(SAMPLE_MIME, "\n".join(paths).encode("utf-8"))
        md.setUrls([QUrl.fromLocalFile(p) for p in paths])
        drag = QDrag(self)
        drag.setMimeData(md)
        pix = self._drag_pixmap(paths)
        drag.setPixmap(pix)
        drag.setHotSpot(QPoint(12, pix.height() // 2))
        drag.exec(Qt.CopyAction, Qt.CopyAction)

    def _drag_pixmap(self, paths):
        """A small label with the file name (and "+N" for more) that follows the cursor."""
        text = os.path.splitext(os.path.basename(paths[0]))[0]
        if len(paths) > 1:
            text += f"  +{len(paths) - 1}"
        f = self.font()
        f.setPixelSize(12)
        fm = QFontMetrics(f)
        text = fm.elidedText(text, Qt.ElideRight, 220)
        w, h = fm.horizontalAdvance(text) + 28, 26
        pix = QPixmap(w, h)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#5cf05c"), 1.2))
        p.setBrush(QColor(30, 34, 38, 235))
        p.drawRoundedRect(1, 1, w - 2, h - 2, 6, 6)
        p.setBrush(QColor("#5cf05c"))                       # little speaker dot
        p.setPen(Qt.NoPen)
        p.drawEllipse(9, h // 2 - 3, 6, 6)
        p.setFont(f)
        p.setPen(QColor("#e6e9ec"))
        p.drawText(20, 0, w - 24, h, Qt.AlignVCenter | Qt.AlignLeft, text)
        p.end()
        return pix