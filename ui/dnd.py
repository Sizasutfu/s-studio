"""Drag-and-drop helpers."""
import os

from .theme import AUDIO_EXTS, SAMPLE_MIME


def paths_from_mime(md):
    """Extract audio file paths from a drag's mime data."""
    paths = []
    if md.hasFormat(SAMPLE_MIME):
        raw = bytes(md.data(SAMPLE_MIME)).decode("utf-8", "ignore")
        paths = [p for p in raw.split("\n") if p]
    elif md.hasUrls():
        paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
    return [p for p in paths if os.path.splitext(p)[1].lower() in AUDIO_EXTS]