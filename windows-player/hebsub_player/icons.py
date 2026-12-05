"""Icons drawn in code, for the ones Qt's standard set does not have."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap


def gear_icon(color: QColor, size: int = 64, teeth: int = 8) -> QIcon:
    """A gear wheel (the usual "settings" sign) in one colour on a transparent background."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    centre = size / 2
    outer, inner, hole = size * 0.46, size * 0.34, size * 0.15
    step = 2 * math.pi / teeth

    def point(radius: float, angle: float) -> QPointF:
        return QPointF(centre + radius * math.cos(angle), centre + radius * math.sin(angle))

    # Each tooth: up the flank, across the top, down the flank, then along the rim to the next.
    wheel = QPainterPath()
    for tooth in range(teeth):
        middle = tooth * step
        corners = [(inner, -0.30), (outer, -0.18), (outer, 0.18), (inner, 0.30)]
        for index, (radius, offset) in enumerate(corners):
            target = point(radius, middle + offset * step)
            wheel.moveTo(target) if tooth == 0 and index == 0 else wheel.lineTo(target)
    wheel.closeSubpath()
    axle = QPainterPath()
    axle.addEllipse(QPointF(centre, centre), hole, hole)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(color)
    painter.drawPath(wheel.subtracted(axle))
    painter.end()
    return QIcon(pixmap)
