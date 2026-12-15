"""Compact stereo-style console meters for independent RX and TX audio."""

from math import isfinite

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPaintEvent, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

_RX = QColor("#4DE1C1")
_TX = QColor("#FFB663")
_TEXT = QColor("#F3F8FC")
_DIM = QColor("#A6BDD1")
_CENTER = Qt.AlignmentFlag.AlignCenter
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def _font(px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont("Segoe UI")
    font.setPixelSize(px)
    font.setWeight(weight)
    return font


def _marker(p: QPainter, x: float, y: float) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_TEXT)
    p.drawPolygon(QPolygonF([QPointF(x - 5, y), QPointF(x + 5, y), QPointF(x, y + 6)]))


class Meters(QWidget):
    """dBFS values come from the engine. A missing threshold indicates hardware COS."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumWidth(510)
        self.setFixedHeight(192)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Уровни входного и выходного сигналов")
        self.display(-120.0, -120.0, -35, False, False)

    def display(
        self,
        rx_db: float,
        tx_db: float,
        threshold_db: int | None,
        detected: bool,
        transmitting: bool,
    ) -> None:
        self._rx = rx_db if isfinite(rx_db) else -120.0
        self._tx = tx_db if isfinite(tx_db) else -120.0
        self._threshold = threshold_db
        self._detected = detected
        self._transmitting = transmitting
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        width = self.width()
        start, end = 74, width - 137
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#11263C"))
            p.drawRoundedRect(self.rect(), 14, 14)

            p.setPen(_TEXT)
            p.setFont(_font(15, QFont.Weight.DemiBold))
            p.drawText(QRectF(22, 12, 200, 24), _LEFT, "Уровни сигнала")
            p.setFont(_font(13))
            legend = "Аппаратный COS"
            if self._threshold is not None:
                legend = f"Порог VOX   −{abs(self._threshold)} dBFS"
                x = width - 22 - p.fontMetrics().horizontalAdvance(legend)
                _marker(p, x - 12, 22)
            p.setPen(_DIM)
            p.drawText(QRectF(width - 242, 12, 220, 24), _RIGHT, legend)

            self._row(p, 72, "RX", self._rx, _RX, self._detected, start, end)
            self._row(p, 150, "TX", self._tx, _TX, self._transmitting, start, end)

            p.setFont(_font(12))
            for db in range(-60, 1, 10):
                x = end + db * (end - start) / 60
                p.setPen(QColor("#557189"))
                p.drawLine(QPointF(x, 90), QPointF(x, 95))
                p.drawLine(QPointF(x, 127), QPointF(x, 132))
                p.setPen(_DIM)
                p.drawText(QRectF(x - 18, 99, 36, 24), _CENTER, str(db).replace("-", "−"))

            if self._threshold is not None:
                x = end + self._threshold * (end - start) / 60
                _marker(p, x, 47)
                p.fillRect(QRectF(x - 2, 55, 4, 31), QColor(17, 38, 60, 185))
                p.fillRect(QRectF(x - 1, 55, 2, 31), _TEXT)

    @staticmethod
    def _row(
        p: QPainter,
        y: int,
        label: str,
        level: float,
        color: QColor,
        active: bool,
        start: int,
        end: int,
    ) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color if active else QColor("#4A657D"))
        p.drawEllipse(QPointF(26, y), 4, 4)
        p.setPen(color)
        p.setFont(_font(15, QFont.Weight.Bold))
        p.drawText(QRectF(38, y - 14, 32, 28), _LEFT, label)

        # One segment per dB. All positions are in Qt logical pixels, including
        # fractional segment widths on narrow or non-integer scaled displays.
        pitch = (end - start) / 60
        gap = min(3.0, pitch * 0.3)
        lit = max(0, min(60, round(level + 60)))
        light = QLinearGradient(0, y - 12, 0, y + 12)
        light.setColorAt(0, color.lighter(115))
        light.setColorAt(1, color)
        p.setPen(Qt.PenStyle.NoPen)
        if lit:
            p.setBrush(QColor(color.red(), color.green(), color.blue(), 25))
            p.drawRoundedRect(QRectF(start - 2, y - 15, lit * pitch + 4, 30), 4, 4)
        p.setBrush(light)
        for i in range(60):
            if i == lit:
                p.setBrush(QColor("#36526B"))
            x = start + i * pitch + gap / 2
            p.drawRoundedRect(QRectF(x, y - 12, pitch - gap, 24), 1.5, 1.5)

        value = f"{level:.1f}".replace(".", ",").replace("-", "−") if level > -120 else "−∞"
        p.setFont(_font(18, QFont.Weight.DemiBold))
        p.setPen(_TEXT)
        p.drawText(QRectF(end + 10, y - 16, 68, 32), _RIGHT, value)
        p.setFont(_font(12))
        p.setPen(_DIM)
        p.drawText(QRectF(end + 83, y - 14, 40, 30), _LEFT, "dBFS")
