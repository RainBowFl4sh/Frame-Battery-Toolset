"""Reusable Qt widgets (toggle switch, stat cards) styled for SteamOS."""

from __future__ import annotations

from PySide6.QtCore import Property, QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QAbstractButton, QFrame, QLabel, QVBoxLayout

ACCENT = "#1a9fff"  # Steam blue
BG = "#0e141b"
CARD = "#1b2633"
TEXT = "#dfe3e6"
MUTED = "#8b98a5"
WARN = "#ffb84d"
BAD = "#ff5c5c"
GOOD = "#59d98e"

STYLESHEET = f"""
QWidget {{ background: {BG}; color: {TEXT}; font-size: 17px; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 14px 28px;
               font-size: 18px; font-weight: 600; border-bottom: 3px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 3px solid {ACCENT}; }}
QGroupBox {{ background: {CARD}; border-radius: 12px; margin-top: 24px; padding: 14px 16px 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 8px; top: 2px; color: {MUTED};
                    font-size: 15px; font-weight: 700; text-transform: uppercase; }}
QGroupBox QLabel, QWidget#rowWidget {{ background: transparent; }}
QSpinBox, QComboBox {{ background: #2a3746; border: 1px solid #34465a; border-radius: 8px;
                       padding: 6px 10px; min-height: 30px; }}
QSpinBox:disabled, QComboBox:disabled {{ background: #1f2b38; color: #556270; border-color: #273444; }}
QComboBox QAbstractItemView {{ background: #223040; color: {TEXT}; selection-background-color: {ACCENT};
                               border: 1px solid #34465a; }}
QPushButton {{ background: #2a3746; border: 1px solid #34465a; border-radius: 8px; padding: 8px 18px; }}
QPushButton:hover {{ background: #34465a; }}
QPushButton:pressed {{ background: {ACCENT}; border-color: {ACCENT}; }}
QPushButton:disabled {{ background: #1f2b38; color: #556270; border-color: #273444; }}
QSlider {{ background: transparent; }}
QSlider::groove:horizontal {{ height: 6px; background: #2a3746; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 3px; }}
QSlider::sub-page:horizontal:disabled {{ background: #34465a; }}
QSlider::handle:horizontal {{ background: white; width: 20px; margin: -8px 0; border-radius: 10px; }}
QSlider::handle:horizontal:disabled {{ background: #6b7885; }}
QPlainTextEdit {{ background: #121a24; color: {TEXT}; border: 1px solid #2a3746;
                  border-radius: 8px; padding: 10px; font-size: 15px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #34465a; border-radius: 5px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: #465d75; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollArea {{ border: none; }}
QTableWidget {{ background: {CARD}; border: none; border-radius: 12px; gridline-color: #24313f; }}
QTableWidget::item:selected {{ background: #243b53; color: {TEXT}; }}
QHeaderView::section {{ background: {CARD}; color: {MUTED}; border: none; padding: 8px; }}
"""


class ToggleSwitch(QAbstractButton):
    """Animated on/off toggle switch (sized for VR and touch input)."""

    toggledByUser = Signal(bool)

    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.InOutQuad)
        self.toggled.connect(self._animate)
        self.clicked.connect(lambda: self.toggledByUser.emit(self.isChecked()))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(58, 32)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def _get_knob(self) -> float:
        return self._pos

    def _set_knob(self, v: float) -> None:
        self._pos = v
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def paintEvent(self, _):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect().adjusted(1, 1, -1, -1)
        off, on = QColor("#3d4b5c"), QColor(ACCENT)
        if not self.isEnabled():
            on = QColor("#2f5d80")
        c = QColor(
            int(off.red() + (on.red() - off.red()) * self._pos),
            int(off.green() + (on.green() - off.green()) * self._pos),
            int(off.blue() + (on.blue() - off.blue()) * self._pos),
        )
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 6
        x = r.x() + 3 + (r.width() - d - 6) * self._pos
        p.setBrush(QColor("white"))
        p.drawEllipse(QRectF(x, r.y() + 3, d, d))


class StatCard(QFrame):
    """Card displaying a title, prominent value, and optional subtitle."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setStyleSheet(f"StatCard {{ background: {CARD}; border-radius: 12px; }}"
                           "QLabel { background: transparent; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        self._title = QLabel(title.upper())
        self._title.setStyleSheet(f"color: {MUTED}; font-size: 13px; font-weight: 700;")
        self._value = QLabel("–")
        self._value.setStyleSheet("font-size: 28px; font-weight: 600;")
        self._sub = QLabel("")
        self._sub.setStyleSheet(f"color: {MUTED}; font-size: 14px;")
        self._sub.setWordWrap(True)
        lay.addWidget(self._title)
        lay.addWidget(self._value)
        lay.addWidget(self._sub)

    def set(self, value: str, sub: str = "", color: str | None = None) -> None:
        self._value.setText(value)
        self._value.setStyleSheet(f"font-size: 28px; font-weight: 600; color: {color or TEXT};")
        self._sub.setText(sub)
