"""Shared Qt styling and scalable line icons."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_PATHS = {
    "radio": "M12 12v.01 M8 8a5.66 5.66 0 0 0 0 8 M16 8a5.66 5.66 0 0 1 0 8 "
    "M5 5a10 10 0 0 0 0 14 M19 5a10 10 0 0 1 0 14 M10 22l2-7 2 7",
    "dash": "M3 4h7v7H3z M14 4h7v4h-7z M3 15h7v5H3z M14 12h7v8h-7z",
    "plug": "M8 3v5 M16 3v5 M5 8h14v3a7 7 0 0 1-14 0z M12 18v4",
    "audio": "M2 11v2 M6 7v10 M10 3v18 M14 9v6 M18 6v12 M22 11v2",
    "shield": "M12 2l8 3v6q0 7-8 11Q4 18 4 11V5z M8 12l3 3 5-6",
    "archive": "M3 4h18v5H3z M5 9v11h14V9 M10 13h4",
    "profile": "M3 6h5 M12 6h9 M3 18h10 M17 18h4 M8 4h4v4H8z M13 16h4v4h-4z",
    "alert": "M8 2h8l6 6v8l-6 6H8l-6-6V8z M12 7v6 M12 17v.1",
    "play": "M6 4l13 8-13 8z",
    "stop": "M5 5h14v14H5z",
    "log": "M3 6h3 M10 6h11 M3 12h3 M10 12h11 M3 18h3 M10 18h11",
}


def icon(key: str, color: str = "#c8d7e4", size: int = 24) -> QIcon:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
        f'<path d="{_PATHS[key]}" stroke="{color}" stroke-width="1.8" fill="none" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


STYLE = """
QWidget { color: #172f46; font: 14px "Segoe UI"; }
QMainWindow, #body, QScrollArea, QScrollArea > QWidget > QWidget { background: #f2f5f8; }
QFrame#rail { background: #11263c; }
QLabel#brand { color: white; font-size: 17px; font-weight: 700; }
QLabel#version { color: #9eb4c9; font-size: 13px; }
QLabel#title { font-size: 26px; font-weight: 700; }
QLabel#heading { font-size: 17px; font-weight: 650; }
QLabel#big { font-size: 23px; font-weight: 650; }
QLabel#hint { color: #576e82; font-size: 13px; }
QFrame#card { background: white; border: 1px solid #dfe6ee; border-radius: 12px; }
QPushButton, QComboBox, QSpinBox, QLineEdit {
    min-height: 34px; padding: 0 10px; border: 1px solid #c9d6e0;
    background: white; border-radius: 6px;
}
QPushButton { font-weight: 600; padding: 0 14px; }
QPushButton:hover, QComboBox:hover { background: #f5fafc; border-color: #90adbe; }
QPushButton:pressed { background: #e2ebf0; }
QPushButton#primary { color: white; background: #087762; border-color: #087762; }
QPushButton#primary:hover { background: #045c4c; }
QPushButton#danger { color: #b13636; border-color: #e2aaaa; background: #fff7f7; }
QPushButton#danger:hover { background: #ffe4e4; }
QPushButton#nav {
    text-align: left; min-height: 44px; padding-left: 13px; color: #c8d7e4;
    font-weight: 500; border: none; background: transparent; border-radius: 7px;
}
QPushButton#nav:hover { background: #1b3851; }
QPushButton#nav:checked { color: white; background: #245067; font-weight: 650; }
QPushButton:focus, QComboBox:focus, QSpinBox:focus, QLineEdit:focus { border-color: #098270; }
QPushButton#primary:disabled, QPushButton#danger:disabled, QPushButton:disabled,
QComboBox:disabled, QSpinBox:disabled, QLineEdit:disabled {
    color: #8192a3; background: #edf2f6; border-color: #dce5eb;
}
QCheckBox:disabled { color: #8496a7; }
QComboBox QAbstractItemView { background: white; selection-background-color: #246455; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow, QSpinBox::down-arrow { image: url("@icons/down.svg"); width: 14px; height: 11px; }
QSpinBox::up-arrow { image: url("@icons/up.svg"); width: 14px; height: 11px; }
QSpinBox::up-button, QSpinBox::down-button {
    width: 22px; background: #eff4f7; border: 1px solid #dfe6ee; border-radius: 4px;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: #cde7e2; }
QScrollBar:vertical { width: 10px; background: transparent; }
QScrollBar::handle:vertical { background: #bfced9; border-radius: 4px; min-height: 32px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QPlainTextEdit, QListWidget { background: white; border: none; }
QPlainTextEdit { color: #40596e; font: 14px "Consolas"; }
QListWidget::item { padding: 6px; }
QListWidget::item:selected { background: #e1f3f0; color: #15695a; }
QToolTip { color: white; background: #11263c; padding: 4px; }
""".replace("@icons", Path(__file__).with_name("icons").resolve().as_posix())
