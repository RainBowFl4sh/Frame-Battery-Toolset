"""Statistics tab: charging graph, rolling time-range presets (1h–24h), and session history."""

from __future__ import annotations

import time
from datetime import datetime

from PySide6.QtCharts import QChart, QChartView, QLineSeries, QScatterSeries, QValueAxis
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..analysis import analyze
from ..storage import Storage
from .widgets import ACCENT, BG, CARD, MUTED, TEXT, WARN, StatCard

LAST_24H = -1
TIME_PRESETS: tuple[tuple[int, str], ...] = (
    (1, "1h"),
    (3, "3h"),
    (6, "6h"),
    (12, "12h"),
    (24, "24h"),
)


def _fmt_dur(minutes: float | None) -> str:
    if minutes is None:
        return "–"
    h, m = divmod(int(round(minutes)), 60)
    return f"{h}h {m:02d}m" if h else f"{m} min"


class StatsTab(QWidget):
    def __init__(self, storage: Storage, parent=None):
        super().__init__(parent)
        self.storage = storage
        self._active_hours: int = 24
        self.preset_buttons: dict[int, QPushButton] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.setSpacing(14)

        # --- Top controls: rolling presets (1h..24h) + session selector ---
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("Range:"))
        preset_style = (
            f"QPushButton {{ background: #1f2d3d; color: {TEXT}; border: 1px solid #304258; "
            f"border-radius: 6px; padding: 6px 12px; font-weight: 600; min-width: 46px; }}"
            f"QPushButton:hover {{ background: #2a3c52; }}"
            f"QPushButton:checked {{ background: {ACCENT}; color: #0e141b; border-color: {ACCENT}; }}"
        )
        for hours, label in TIME_PRESETS:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setStyleSheet(preset_style)
            btn.clicked.connect(lambda _checked, h=hours: self.select_time_range(h))
            self.preset_buttons[hours] = btn
            top.addWidget(btn)

        top.addSpacing(14)
        top.addWidget(QLabel("Session:"))
        self.selector = QComboBox()
        self.selector.setMinimumWidth(340)
        self.selector.currentIndexChanged.connect(self._on_selector_changed)
        top.addWidget(self.selector, 1)
        lay.addLayout(top)

        # --- Chart -------------------------------------------------------
        self.chart = self._new_chart()
        self.view = QChartView(self.chart)
        self.view.setRenderHint(QPainter.Antialiasing)
        self.view.setMinimumHeight(340)
        self.view.setStyleSheet(f"background: {BG};")
        lay.addWidget(self.view, 3)

        # --- KPI cards ---------------------------------------------------
        grid = QGridLayout()
        grid.setSpacing(12)
        self.c_duration = StatCard("Duration")
        self.c_speed = StatCard("Avg. Charge Speed")
        self.c_peak = StatCard("Peak Power")
        self.c_slow = StatCard("Slowdown")
        self.c_mah = StatCard("Charged")
        for i, c in enumerate([self.c_duration, self.c_speed, self.c_peak, self.c_slow, self.c_mah]):
            grid.addWidget(c, 0, i)
        lay.addLayout(grid)

        # --- Charge session table ----------------------------------------
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Start", "From → To", "Duration", "Charged", "Est. Capacity", "Limit"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.cellClicked.connect(lambda row, _c: self.selector.setCurrentIndex(row + 1))
        lay.addWidget(self.table, 2)

        self.refresh_sessions()

    # ------------------------------------------------------------------
    def _sync_preset_buttons(self, rolling_active: bool) -> None:
        for h, btn in self.preset_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(rolling_active and h == self._active_hours)
            btn.blockSignals(False)

    def select_time_range(self, hours: int) -> None:
        """Switch chart to a rolling time window (1h, 3h, 6h, 12h, or 24h)."""
        self._active_hours = hours
        self._sync_preset_buttons(True)
        self.selector.blockSignals(True)
        self.selector.setCurrentIndex(0)
        if self.selector.count() > 1:
            self.selector.setItemText(0, f"Timeline (last {hours}h)")
        else:
            self.selector.setItemText(0, f"Timeline (last {hours}h) – no sessions yet")
        self.selector.blockSignals(False)
        self.refresh_chart()

    def _on_selector_changed(self, _index: int) -> None:
        sel = self.selector.currentData()
        self._sync_preset_buttons(sel == LAST_24H or sel is None)
        self.refresh_chart()

    # ------------------------------------------------------------------
    def refresh_sessions(self) -> None:
        current = self.selector.currentData()
        sessions = self.storage.sessions(limit=100)
        self.selector.blockSignals(True)
        self.selector.clear()
        if sessions:
            self.selector.addItem(f"Timeline (last {self._active_hours}h)", LAST_24H)
            for s in sessions:
                start = datetime.fromtimestamp(s.start_ts).strftime("%Y-%m-%d %H:%M")
                state = "charging" if s.end_ts is None else f"{s.end_percent:.0f}%"
                self.selector.addItem(f"Session {start}  ({s.start_percent:.0f}% → {state})", s.id)
            self.selector.setEnabled(True)
        else:
            self.selector.addItem(f"Timeline (last {self._active_hours}h) – no sessions yet", LAST_24H)
            self.selector.setEnabled(False)
        idx = self.selector.findData(current) if current is not None else -1
        if idx < 0:
            idx = 1 if sessions and sessions[0].end_ts is None else 0
        self.selector.setCurrentIndex(idx)
        self.selector.blockSignals(False)
        self._sync_preset_buttons(self.selector.currentData() == LAST_24H)

        self.table.setRowCount(len(sessions))
        for row, s in enumerate(sessions):
            vals = [
                datetime.fromtimestamp(s.start_ts).strftime("%Y-%m-%d %H:%M"),
                f"{s.start_percent:.0f}% → {(s.end_percent or s.start_percent):.0f}%",
                _fmt_dur(s.duration_s / 60) + (" (active)" if s.end_ts is None else ""),
                f"{s.charged_mah:.0f} mAh",
                f"{s.est_capacity_mah:.0f} mAh" if s.est_capacity_mah else "–",
                "✔" if s.limited else "",
            ]
            for col, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, item)
        self.refresh_chart()

    # ------------------------------------------------------------------
    @staticmethod
    def _new_chart() -> QChart:
        chart = QChart()
        chart.setBackgroundBrush(QColor(CARD))
        chart.setBackgroundRoundness(12)
        chart.legend().setLabelColor(QColor(TEXT))
        chart.legend().setAlignment(Qt.AlignBottom)
        return chart

    def _axis(self, title: str, lo: float, hi: float, color: str = MUTED) -> QValueAxis:
        ax = QValueAxis()
        ax.setTitleText(title)
        ax.setRange(lo, hi)
        ax.setLabelsColor(QColor(color))
        ax.setTitleBrush(QColor(color))
        ax.setGridLineColor(QColor("#2a3746"))
        ax.setLabelFormat("%.0f")
        return ax

    def refresh_chart(self) -> None:
        sel = self.selector.currentData()
        # Create a fresh QChart instead of mutating axes in-place to avoid ghost axis labels
        self.chart = self._new_chart()
        self.view.setChart(self.chart)

        is_rolling = sel == LAST_24H or sel is None
        hours = self._active_hours
        if is_rolling:
            samples = self.storage.samples_since(time.time() - hours * 3600)
        else:
            samples = self.storage.samples_for_session(sel)
        res = analyze(samples)
        pts = res.points
        if not pts:
            self.chart.setTitleBrush(QColor(MUTED))
            self.chart.setTitle(
                f"No battery data recorded in the last {hours}h" if is_rolling else "No battery data recorded yet"
            )

        span = max(1.0, pts[-1].t_min if pts else float(hours * 60 if is_rolling else 60))
        use_hours = (is_rolling and hours >= 6) or span > 180
        unit, div = ("hours", 60.0) if use_hours else ("minutes", 1.0)

        pct = QLineSeries()
        pct.setName("Battery level (%)")
        pct.setPen(QPen(QColor(ACCENT), 3))
        pwr = QLineSeries()
        pwr.setName("Power (W, − = discharging)" if is_rolling else "Charge power (W)")
        pwr.setPen(QPen(QColor(WARN), 2))
        for p in pts:
            pct.append(p.t_min / div, p.percent)
            if p.power_w is not None:
                pwr.append(p.t_min / div, p.power_w if is_rolling else max(0.0, p.power_w))

        ax_x = self._axis(f"Time ({unit})", 0, span / div)
        ax_x.setLabelFormat("%.1f" if div != 1.0 else "%.0f")
        ax_pct = self._axis("Battery %", 0, 100, ACCENT)
        powers = [p.power_w for p in pts if p.power_w is not None]
        lo = min(0.0, min(powers)) if powers else 0.0
        hi = max(5.0, max(powers) * 1.15) if powers else 30.0
        ax_pwr = self._axis("Power W", lo if is_rolling else 0, hi, WARN)

        self.chart.addAxis(ax_x, Qt.AlignBottom)
        self.chart.addAxis(ax_pct, Qt.AlignLeft)
        self.chart.addAxis(ax_pwr, Qt.AlignRight)
        for series, ay in ((pct, ax_pct), (pwr, ax_pwr)):
            self.chart.addSeries(series)
            series.attachAxis(ax_x)
            series.attachAxis(ay)

        if res.slowdown_t_min is not None and not is_rolling:
            mark = QScatterSeries()
            mark.setName(f"Slowdown at {res.slowdown_percent:.0f}%")
            mark.setColor(QColor("#ff5c5c"))
            mark.setMarkerSize(14)
            mark.append(res.slowdown_t_min / div, res.slowdown_percent)
            self.chart.addSeries(mark)
            mark.attachAxis(ax_x)
            mark.attachAxis(ax_pct)

        # KPI cards
        if is_rolling:
            self.c_duration.set(_fmt_dur(res.duration_min) if pts else "–", f"Logged span (last {hours}h)")
            if len(pts) >= 2:
                delta = pts[-1].percent - pts[0].percent
                sign = "+" if delta > 0 else ""
                self.c_speed.set(f"{sign}{delta:.0f}%", f"{pts[0].percent:.0f}% → {pts[-1].percent:.0f}%")
            else:
                self.c_speed.set("–", f"Net change ({hours}h)")
            self.c_peak.set(
                f"{res.peak_power_w:.1f} W" if res.peak_power_w else "–",
                f"Peak charge power ({hours}h)",
            )
            if powers:
                avg_w = sum(powers) / len(powers)
                self.c_slow.set(f"{avg_w:+.1f} W", f"Avg. power ({hours}h)")
            else:
                self.c_slow.set("–", f"Avg. power ({hours}h)")
            since = time.time() - hours * 3600
            charged_win = sum(s.charged_mah for s in self.storage.sessions(limit=100) if s.start_ts >= since)
            self.c_mah.set(f"{charged_win:.0f} mAh" if charged_win > 0 else "–", f"Last {hours}h")
        else:
            self.c_duration.set(_fmt_dur(res.duration_min) if pts else "–",
                                " · ".join(f"{k}: {_fmt_dur(v)}" for k, v in res.segment_minutes.items()))
            self.c_speed.set(f"{res.avg_percent_per_hour:.0f}%/h" if res.avg_percent_per_hour else "–")
            self.c_peak.set(f"{res.peak_power_w:.1f} W" if res.peak_power_w else "–")
            if res.slowdown_percent is not None:
                self.c_slow.set(f"at {res.slowdown_percent:.0f}%",
                                f"after {_fmt_dur(res.slowdown_t_min)} (power tapered)")
            else:
                self.c_slow.set("–", "No significant slowdown")
            sess = self.storage.get_session(sel)
            self.c_mah.set(f"{sess.charged_mah:.0f} mAh" if sess else "–")
