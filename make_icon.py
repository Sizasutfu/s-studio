"""make_icon.py — generate assets/app.ico + assets/app.png for S-Studio.

Run once from the project root:
    .\.venv\Scripts\python.exe make_icon.py
"""
import os
import struct
import sys

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import (
    QColor, QGuiApplication, QImage, QLinearGradient, QPainter,
    QPainterPath, QPen,
)

SIZES = [16, 24, 32, 48, 64, 128, 256]


def draw_icon(size):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    N = float(size)

    # --- dark rounded background ---
    m = N * 0.03
    rect = QRectF(m, m, N - 2 * m, N - 2 * m)
    rad = N * 0.22
    bg = QLinearGradient(0, 0, 0, N)
    bg.setColorAt(0.0, QColor("#31373d"))
    bg.setColorAt(1.0, QColor("#14171a"))
    p.setPen(QPen(QColor("#474e55"), max(1.0, N / 90.0)))
    p.setBrush(bg)
    p.drawRoundedRect(rect, rad, rad)

    # soft green glow at the top
    glow = QLinearGradient(0, 0, 0, N * 0.55)
    glow.setColorAt(0.0, QColor(92, 240, 92, 30))
    glow.setColorAt(1.0, QColor(92, 240, 92, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(glow)
    p.drawRoundedRect(
        rect.adjusted(N * 0.07, N * 0.05, -N * 0.07, -N * 0.45),
        rad * 0.75, rad * 0.75)

    # --- green note ---
    green = QColor("#5cf05c")
    cx, cy = N * 0.5, N * 0.52
    s = N * 0.29

    # note head (tilted ellipse)
    p.save()
    p.translate(cx - s * 0.52, cy + s * 0.62)
    p.rotate(-22)
    p.setPen(Qt.NoPen)
    p.setBrush(green)
    p.drawEllipse(QRectF(-s * 0.72, -s * 0.55, s * 1.44, s * 1.10))
    p.restore()

    # stem
    stem_w = s * 0.30
    p.setPen(Qt.NoPen)
    p.setBrush(green)
    p.drawRoundedRect(
        QRectF(cx + s * 0.20, cy - s * 1.30, stem_w, s * 2.0),
        stem_w * 0.5, stem_w * 0.5)

    # flag
    flag = QPainterPath()
    flag.moveTo(cx + s * 0.20, cy - s * 1.30)
    flag.cubicTo(cx + s * 1.18, cy - s * 1.14,
                 cx + s * 1.32, cy - s * 0.44,
                 cx + s * 0.82, cy - s * 0.02)
    flag.cubicTo(cx + s * 1.04, cy - s * 0.46,
                 cx + s * 0.86, cy - s * 0.78,
                 cx + s * 0.50, cy - s * 0.86)
    flag.closeSubpath()
    p.setBrush(green)
    p.setPen(Qt.NoPen)
    p.drawPath(flag)

    p.end()
    return img


def png_bytes(img):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    data = bytes(buf.data())
    buf.close()
    return data


def write_ico(path, images):
    blobs = [png_bytes(im) for im in images]
    count = len(images)
    header = struct.pack("<HHH", 0, 1, count)   # reserved, type=icon, count
    offset = 6 + 16 * count
    entries = b""
    for im, blob in zip(images, blobs):
        w, h = im.width(), im.height()
        entries += struct.pack(
            "<BBBBHHII",
            0 if w >= 256 else w,       # 0 means 256 in ICO format
            0 if h >= 256 else h,
            0, 0,                       # palette count, reserved
            1, 32,                      # planes, bit depth
            len(blob), offset)
        offset += len(blob)
    with open(path, "wb") as f:
        f.write(header)
        f.write(entries)
        for blob in blobs:
            f.write(blob)


def main():
    app = QGuiApplication(sys.argv)  # noqa: F841 (required for QPainter)
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    os.makedirs(out_dir, exist_ok=True)

    images = [draw_icon(s) for s in sorted(SIZES, reverse=True)]
    ico_path = os.path.join(out_dir, "app.ico")
    write_ico(ico_path, images)

    png_path = os.path.join(out_dir, "app.png")
    draw_icon(256).save(png_path, "PNG")

    print("wrote", ico_path)
    print("wrote", png_path)


if __name__ == "__main__":
    main()