"""Local, original glyphs and shared desktop controls. No images from user files."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPaintEvent, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

BLUE = "#3156d3"
MUTED = "#586981"
GREEN = "#137558"
RED = "#b1353f"
_PATHS = {
    "layers": "M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5",
    "folder": "M2 7V5a1 1 0 0 1 1-1h6l2 2h9a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2z M2 10h20",
    "help": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9a3 3 0 1 1 4.5 2.6Q12 12 12 14 M12 17v.2",
    "new": "M12 16V3 M7 8l5-5 5 5 M3 15v4a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-4",
    "history": "M3 5v5h5 M3 10a9 9 0 1 1 .6 6 M12 7v5l3 2",
    "arrow": "M4 12h16 M14 6l6 6-6 6",
    "back": "M20 12H4 M10 6l-6 6 6 6",
    "down": "M6 9l6 6 6-6",
    "drive": "M2 14l3-9h14l3 9 M2 14h20v6H2z M6 17h1 M10 17h1",
    "check": "M4 12l5 5L20 6",
    "lock": "M7 10V7a5 5 0 0 1 10 0v3 M5 10h14v11H5z M12 14v3",
    "close": "M6 6l12 12 M18 6L6 18",
    "stop": "M5 5h14v14H5z",
    "warning": "M12 3L1.8 21h20.4z M12 9v5 M12 17v.3",
    "file": "M5 2h9l5 5v15H5z M14 2v6h5 M9 12h6 M9 16h6",
    "clock": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6v6l4 2",
    "list": "M4 6h1 M4 12h1 M4 18h1 M9 6h11 M9 12h11 M9 18h11",
}


def icon(name: str, color: str = MUTED) -> QIcon:
    # Render only constant paths at high resolution, including fractional Windows scaling.
    mark = name == "brand"
    body = _PATHS["layers" if mark else name]
    tile = '<rect width="24" height="24" rx="6" fill="#3156d3"/>' if mark else ""
    transform = 'transform="translate(4 4) scale(.67)"' if mark else ""
    stroke = "#ffffff" if mark else color
    raw = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
        f'{tile}<path {transform} d="{body}" stroke="{stroke}" stroke-width="1.85" '
        'stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>'
    )
    pixmap = QPixmap(96, 96)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(raw.encode()).render(painter)
    painter.end()
    return QIcon(pixmap)


def label(text: str = "", role: str = "", *, wrap: bool = False) -> QLabel:
    item = QLabel()
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setText(text)
    item.setObjectName(role)
    item.setWordWrap(wrap)
    if wrap:
        item.setMinimumWidth(1)
        item.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return item


def glyph(name: str, size: int = 18, color: str = MUTED) -> QLabel:
    item = label()
    item.setPixmap(icon(name, color).pixmap(QSize(size, size), item.devicePixelRatioF()))
    item.setFixedSize(size, size)
    return item


def button(text: str, style: str = "", symbol: str = "") -> QPushButton:
    control = QPushButton(text)
    control.setObjectName(style)
    if symbol:
        control.setIcon(icon(symbol, "white" if style == "primary" else MUTED))
        control.setIconSize(QSize(17, 17))
    control.setCursor(Qt.CursorShape.PointingHandCursor)
    control.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return control


def card(parent: QWidget | None = None, margin: int = 22) -> tuple[QFrame, QVBoxLayout]:
    panel = QFrame(parent)
    panel.setObjectName("card")
    box = QVBoxLayout(panel)
    box.setContentsMargins(margin, margin, margin, margin)
    box.setSpacing(12)
    return panel, box


def restyle(widget: QWidget, state: str) -> None:
    if widget.property("state") != state:
        widget.setProperty("state", state)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


class Choice(QComboBox):
    def __init__(self) -> None:
        super().__init__()
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        # A long placeholder or platform path must not force a horizontal scroll bar.
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.chevron = icon("down")

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self.window().styleSheet():
            painter = QPainter(self)
            self.chevron.paint(painter, self.width() - 29, (self.height() - 16) // 2, 16, 16)
            painter.end()


STYLE = """
QWidget {font-family: "Segoe UI"; font-size: 14px; color: #17243b;}
QWidget#shell, QScrollArea, QWidget#body {background: #f3f5fa; border: 0;}
QFrame#top {background: #fff; border-bottom: 1px solid #dfe4ee;}
QFrame#bottom {background: #fff; border-top: 1px solid #dfe4ee;}
QFrame#card {background: white; border: 1px solid #dce2ed; border-radius: 14px;}
QFrame#line {background: #e2e7f0; border: none;}
QLabel {background: transparent; border: none; padding: 0;}
QLabel#brand {font-size: 17px; font-weight: 650; color: #12213b;}
QLabel#title {font-size: 26px; font-weight: 680; color: #111f37;}
QLabel#heading {font-size: 17px; font-weight: 650;}
QLabel#action {font-size: 22px; font-weight: 650;}
QLabel#caption {font-size: 13px; font-weight: 600; color: #34425b;}
QLabel#muted {font-size: 13px; color: #5a6980;}
QLabel#note {font-size: 12px; color: #61708a;}
QLabel#success {color: #137558; font-weight: 600;}
QLabel#status {font-size: 13px; color: #485974;}
QLabel#status[state=error], QLabel#muted[state=error] {color: #aa2639;}
QLabel#demo {font-size: 12px; font-weight: 600; color: #8b5407; background: #fff2d6;
             padding: 4px 10px; border-radius: 6px;}
QLabel#number {font-size: 13px; font-weight: 650; color: #3558c6; background: #eaf0ff;
               border-radius: 15px;}
QLabel#number[state=active] {background: #3156d3; color: white;}
QLabel#number[state=done] {background: #dcf5ea; color: #10674c;}
QLabel#number[state=error] {background: #ffe6e6; color: #aa2639;}
QLabel#number[state=skip], QLabel#number[state=wait] {background: #eef1f6; color: #6a7990;}
QLabel#step {font-size: 14px; font-weight: 630;}
QLabel#step[state=skip] {color: #718099;}
QLabel#time {font-family: "Consolas"; font-size: 21px; font-weight: 550;}
QLabel#stat {font-size: 20px; font-weight: 650;}
QLineEdit, QComboBox {background: #fff; min-height: 34px; padding: 0 10px; border-radius: 7px;
                       border: 1px solid #c5cedd; selection-background-color: #3156d3;
                       selection-color: white; placeholder-text-color: #727f94;}
QComboBox {padding-right: 32px;}
QComboBox::drop-down {width: 28px; border: none;}
QComboBox::down-arrow {image: none;}
QComboBox QAbstractItemView {background: white; color: #17243b; border: 1px solid #bdc9dc;
                              selection-background-color: #e8efff; selection-color: #183790;}
QLineEdit:hover, QComboBox:hover {border-color: #8797b0;}
QLineEdit:focus, QComboBox:focus {border: 2px solid #3156d3; min-height: 32px; padding-left: 9px;}
QLineEdit[state=error], QComboBox[state=error] {border-color: #c53742;}
QLineEdit:disabled, QComboBox:disabled {background: #f6f7fa; color: #61718a;}
QPushButton {background: white; border: 1px solid #c8d1df; border-radius: 7px; color: #293951;
             min-height: 34px; padding: 0 14px; font-size: 13px; font-weight: 600;}
QPushButton:hover {background: #f1f5fe; border-color: #7993d5;}
QPushButton:pressed {background: #e2eaff;}
QPushButton:focus {border: 2px solid #3156d3; min-height: 32px; padding: 0 13px;}
QPushButton:disabled {background: #eaedf4; color: #69798f; border-color: #e1e6f0;}
QPushButton#primary {min-height: 42px; padding: 0 22px; border: 2px solid #3156d3;
                     border-radius: 8px; background: #3156d3; color: white; font-size: 14px;}
QPushButton#primary:hover {background: #2449c5; border-color: #2449c5;}
QPushButton#primary:pressed {background: #193aa5;}
QPushButton#primary:focus {border-color: #122349;}
QPushButton#primary:disabled {background: #dce3f2; color: #536483; border-color: #dce3f2;}
QPushButton#quiet {background: transparent; border-color: transparent; min-height: 30px;}
QPushButton#quiet:hover {background: #eef2fa;}
QPushButton#quiet:focus {border-color: #3156d3;}
QPushButton#link {background: transparent; border: 1px solid transparent; min-height: 16px;
                  padding: 0 2px; color: #284ab9; font-size: 12px; font-weight: 500;}
QPushButton#link:hover, QPushButton#link:focus {background: #e8efff; border-color: #8ca4ed;}
QFrame#switch {background: #edf1f8; border-radius: 9px;}
QPushButton#mode {background: transparent; border: 1px solid transparent; color: #506078;
                  min-height: 34px; padding: 0 8px; border-radius: 6px;}
QPushButton#mode:checked {background: white; color: #2449bd; border-color: #cbd6f0;}
QPushButton#mode:hover {color: #2449bd;}
QPushButton#mode:focus {border-color: #3156d3;}
QProgressBar {background: #e9edf6; border: none; border-radius: 4px; max-height: 8px; min-height: 8px;}
QProgressBar::chunk {background: #3156d3; border-radius: 4px;}
QPlainTextEdit {border: 1px solid #dfe5ee; border-radius: 8px; background: #f7f9fc;
                 padding: 8px; color: #36455e; font-size: 13px;}
QPlainTextEdit#code {font-family: "Consolas"; background: #fafbfd; border-radius: 5px;}
QComboBox QLineEdit {border: none; background: transparent; padding: 0; min-height: 22px;}
QSpinBox {border: 1px solid #c5cedd; border-radius: 7px; padding: 0 8px; min-height: 34px;
          background: #fff; color: #17243b;}
QSpinBox:focus, QPlainTextEdit:focus {border: 1px solid #3156d3;}
QCheckBox {spacing: 8px; font-size: 13px; padding: 1px;}
QCheckBox:disabled {color: #758298;}
QTabWidget::pane {border: none; background: white; margin-top: 6px;}
QTabBar::tab {color: #53647b; padding: 8px 11px; border-bottom: 2px solid #e6ebf4;
              font-size: 13px; font-weight: 600;}
QTabBar::tab:selected {color: #284ab9; border-bottom: 2px solid #3156d3;}
QTabBar::tab:hover {background: #f3f6ff;}
QGraphicsView {border: 1px solid #e2e8f2; border-radius: 8px; background: #f6f8fc;}
QPushButton#zoom {min-height: 26px; min-width: 13px; padding: 0 8px; border-radius: 6px;}
"""
