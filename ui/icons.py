"""Vector icons and the flat IconButton widget."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QPushButton


def paint_icon(p, kind, r, color):
    p.save()
    p.setPen(QPen(color, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    cx, cy = r.center().x(), r.center().y()
    size = min(r.width(), r.height())

    if kind == "play":
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        path = QPainterPath()
        s = size * 0.5
        path.moveTo(cx - s * 0.45, cy - s)
        path.lineTo(cx + s * 0.95, cy)
        path.lineTo(cx - s * 0.45, cy + s)
        path.closeSubpath()
        p.drawPath(path)

    elif kind == "pause":
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        s = size * 0.28
        p.drawRoundedRect(QRectF(cx - s * 1.7, cy - s * 1.25, s, s * 2.5), 1.5, 1.5)
        p.drawRoundedRect(QRectF(cx + s * 0.7, cy - s * 1.25, s, s * 2.5), 1.5, 1.5)

    elif kind == "rev":
        s = size * 0.34
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        path = QPainterPath()
        path.moveTo(cx + s * 0.85, cy - s)
        path.lineTo(cx - s * 0.35, cy)
        path.lineTo(cx + s * 0.85, cy + s)
        path.closeSubpath()
        p.drawPath(path)
        p.setPen(QPen(color, 2.2, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx - s * 0.8, cy - s), QPointF(cx - s * 0.8, cy + s))

    elif kind == "rec":
        rad = size * 0.28
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(cx, cy), rad, rad)

    elif kind == "dots":
        rad = max(2.0, size * 0.11)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for dx in (-rad * 3.2, 0, rad * 3.2):
            p.drawEllipse(QPointF(cx + dx, cy), rad, rad)

    elif kind == "sliders":
        s = size * 0.48
        for xf, yf in [(-0.6, -0.2), (0.0, 0.35), (0.6, -0.5)]:
            x = cx + xf * s
            p.setPen(QPen(color, 2.0, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(x, cy - s * 0.9), QPointF(x, cy + s * 0.9))
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawEllipse(QPointF(x, cy + yf * s),
                          max(2.5, size * 0.09), max(2.5, size * 0.09))

    elif kind == "mixer":
        s = size * 0.5
        kw = s * 1.25
        kh = s * 1.1
        x0 = cx - kw * 0.62
        y0 = cy - kh * 0.5
        p.setPen(QPen(color, 1.8))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(x0, y0, kw, kh), 3, 3)
        p.setPen(QPen(color, 1.4))
        for i in (1, 2):
            x = x0 + kw * i / 3.0
            p.drawLine(QPointF(x, y0 + 1.5), QPointF(x, y0 + kh * 0.62))
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for i in (1, 2):
            x = x0 + kw * i / 3.0
            p.drawRoundedRect(QRectF(x - kw * 0.07, y0 + 1, kw * 0.14, kh * 0.5), 1, 1)
        gx = cx + kw * 0.62
        gy = cy + kh * 0.42
        gr = size * 0.16
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(color, 1.6))
        p.drawEllipse(QPointF(gx, gy), gr, gr)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(gx, gy), gr * 0.35, gr * 0.35)
        p.setPen(QPen(color, 1.5))
        for ang in range(0, 360, 60):
            a = math.radians(ang)
            p.drawLine(QPointF(gx + math.cos(a) * gr * 0.9, gy + math.sin(a) * gr * 0.9),
                       QPointF(gx + math.cos(a) * gr * 1.35, gy + math.sin(a) * gr * 1.35))

    elif kind == "close":
        s = size * 0.26
        p.setPen(QPen(color, 2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx - s, cy - s), QPointF(cx + s, cy + s))
        p.drawLine(QPointF(cx - s, cy + s), QPointF(cx + s, cy - s))

    elif kind == "plus":
        s = size * 0.34
        p.setPen(QPen(color, 3.0, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx - s, cy), QPointF(cx + s, cy))
        p.drawLine(QPointF(cx, cy - s), QPointF(cx, cy + s))

    elif kind == "chevron_left":
        s = size * 0.22
        p.setPen(QPen(color, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(QPolygonF([
            QPointF(cx + s * 0.55, cy - s),
            QPointF(cx - s * 0.5, cy),
            QPointF(cx + s * 0.55, cy + s),
        ]))

    elif kind == "chevron_right":
        s = size * 0.22
        p.setPen(QPen(color, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(QPolygonF([
            QPointF(cx - s * 0.55, cy - s),
            QPointF(cx + s * 0.5, cy),
            QPointF(cx - s * 0.55, cy + s),
        ]))

    elif kind == "logo":
        s = size * 0.34
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(cx - s * 0.45, cy + s * 0.6), s * 0.62, s * 0.46)
        p.setPen(QPen(color, 2.6, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx + s * 0.1, cy + s * 0.5), QPointF(cx + s * 0.1, cy - s))
        path = QPainterPath()
        path.moveTo(cx + s * 0.1, cy - s)
        path.cubicTo(cx + s * 0.95, cy - s * 0.85,
                     cx + s * 1.05, cy - s * 0.25,
                     cx + s * 0.55, cy + s * 0.05)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(color, 2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(path)

    p.restore()


class IconButton(QPushButton):
    """Flat painted button: circle or icon+label, optional filled style."""

    def __init__(self, kind, w=46, h=46, circle=True, label=None,
                 text_inside=None, filled=False, checkable=False, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.circle = circle
        self.label = label
        self.text_inside = text_inside
        self.filled = filled
        self.active = False
        self.setFixedSize(w, h)
        self.setCheckable(checkable)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_Hover, True)

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        light = QColor("#cfd3d8")
        dark = QColor("#1c2023")
        green = QColor("#5cf05c")
        red = QColor("#ff5a5a")
        hover = self.underMouse()
        down = self.isDown()
        active = self.isChecked() or self.active

        if self.circle:
            side = min(r.width(), r.height())
            c = QRectF((r.width() - side) / 2.0, (r.height() - side) / 2.0, side, side)
            oc = c.adjusted(1.5, 1.5, -1.5, -1.5)
            if self.filled:
                base = QColor(light)
                if down:
                    base = base.darker(112)
                elif hover:
                    base = base.lighter(108)
                p.setPen(Qt.NoPen)
                p.setBrush(base)
                p.drawEllipse(c)
                icon_color = dark
            else:
                if active:
                    border = green
                    icon_color = green
                    fill = QColor(92, 240, 92, 45)
                else:
                    border = light
                    icon_color = light
                    fill = QColor(255, 255, 255, 20 if hover else 0)
                if down:
                    fill = QColor(255, 255, 255, 45)
                p.setPen(QPen(border, 1.6))
                p.setBrush(fill)
                p.drawEllipse(oc)

            if self.text_inside:
                f = QFont(self.font())
                f.setPixelSize(10)
                p.setFont(f)
                p.setPen(icon_color)
                p.drawText(c, Qt.AlignCenter, self.text_inside)
            else:
                icon_r = c.adjusted(side * 0.24, side * 0.24, -side * 0.24, -side * 0.24)
                paint_icon(p, self.kind, icon_r, icon_color)
        else:
            label_h = 14.0
            icon_area = QRectF(0, 0, r.width(), r.height() - label_h)
            side = min(icon_area.width(), icon_area.height())
            icon_r = QRectF((r.width() - side) / 2.0,
                            (icon_area.height() - side) / 2.0, side, side)
            is_rec = (self.kind == "rec")
            icon_color = red if (is_rec and self.isChecked()) else (green if active else light)
            if hover:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 16))
                p.drawRoundedRect(icon_r.adjusted(-3, -3, 3, 3), 8, 8)
            paint_icon(p, self.kind,
                       icon_r.adjusted(side * 0.18, side * 0.18, -side * 0.18, -side * 0.18),
                       icon_color)
            if self.label:
                f = QFont(self.font())
                f.setPixelSize(9)
                p.setFont(f)
                p.setPen(icon_color if (is_rec and self.isChecked()) else light)
                p.drawText(QRectF(0, r.height() - label_h, r.width(), label_h),
                           Qt.AlignCenter, self.label)