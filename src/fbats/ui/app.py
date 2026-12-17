"""Main window: Overview, Settings, Statistics, and About tabs."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __short_name__, config, service
from ..battery import BatteryReading, open_battery
from ..health import summarize
from ..notify import Kind, Message, Notifier
from ..storage import Storage
from .about import AboutTab
from .stats import StatsTab
from .widgets import ACCENT, BAD, GOOD, MUTED, STYLESHEET, WARN, StatCard, ToggleSwitch

STATUS_TEXT = {
    "Charging": "Charging",
    "Discharging": "Discharging",
    "Full": "Full",
    "Not charging": "Not charging (plugged in)",
    "Unknown": "Unknown",
}

METHOD_TEXT = {
    "threshold": "Hardware charge threshold",
    "behaviour": "charge_behaviour (software)",
    "charging_pause": "PM8550B charge pause",
    "input_suspend": "input_suspend (Qualcomm)",
    "charging_enable": "PM8550B charge switch",
    "charging_enabled": "charging_enabled (Qualcomm)",
    "simulated": "Simulation",
    "none": "unavailable – alerts only",
}


def _row(label: str, sub: str | None, control: QWidget, extra: QWidget | None = None) -> QWidget:
    w = QWidget()
    w.setObjectName("rowWidget")
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 6, 0, 6)
    lay.setSpacing(12)
    texts = QVBoxLayout()
    t = QLabel(label)
    t.setStyleSheet("font-size: 18px;")
    texts.addWidget(t)
    if sub:
        s = QLabel(sub)
        s.setStyleSheet(f"color: {MUTED}; font-size: 14px;")
        s.setWordWrap(True)
        texts.addWidget(s)
    lay.addLayout(texts, 1)
    if extra is not None:
        lay.addWidget(extra)
    lay.addWidget(control)
    return w


def _percent_spin(value: int, lo: int, hi: int) -> QSpinBox:
    sp = QSpinBox()
    sp.setRange(lo, hi)
    sp.setSingleStep(5)
    sp.setSuffix("%")
    sp.setValue(value)
    sp.setFixedWidth(110)
    return sp


class SettingsTab(QWidget):
    def __init__(self, settings: config.Settings | None = None, parent=None):
        super().__init__(parent)
        self.settings = settings if settings is not None else config.load()
        s = self.settings

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(24, 8, 24, 24)
        lay.setSpacing(6)

        # --- Background service & startup --------------------------------
        g = QGroupBox("Background Service && Startup")
        gl = QVBoxLayout(g)
        self.sw_autostart = ToggleSwitch(s.autostart_enabled)
        gl.addWidget(_row(
            "Start FBaTs app on SteamVR taskbar",
            "Starts the FBaTs panel quietly with SteamVR so its icon sits ready on the taskbar (no popup on boot).",
            self.sw_autostart,
        ))
        self.sw_monitoring = ToggleSwitch(s.monitoring_enabled)
        gl.addWidget(_row("Background monitoring & alert service",
                          "Monitors battery health, enforces charge limits, and runs push/vibration/audio alerts.",
                          self.sw_monitoring))
        lay.addWidget(g)

        # --- Battery protection ------------------------------------------
        g = QGroupBox("Battery Protection")
        gl = QVBoxLayout(g)
        self.sw_limit = ToggleSwitch(s.charge_limit_enabled)
        self.sp_limit = _percent_spin(s.charge_limit_percent, 50, 100)
        gl.addWidget(_row("Stop charging automatically",
                          "Automatically stops charging at the target level to extend battery lifespan.",
                          self.sw_limit, self.sp_limit))
        self.sw_full = ToggleSwitch(s.notify_full_enabled)
        self.sp_full = _percent_spin(s.notify_full_percent, 50, 100)
        gl.addWidget(_row("Notify to unplug charger",
                          "Alerts you when the target charge level is reached so you can disconnect the cable.",
                          self.sw_full, self.sp_full))
        lay.addWidget(g)

        # --- Low battery warning -----------------------------------------
        g = QGroupBox("Low Battery")
        gl = QVBoxLayout(g)
        self.sw_low = ToggleSwitch(s.notify_low_enabled)
        self.sp_low = _percent_spin(s.notify_low_percent, 5, 50)
        gl.addWidget(_row("Low battery warning",
                          "Alerts you early so you can start charging your Steam Frame in time.",
                          self.sw_low, self.sp_low))
        lay.addWidget(g)

        # --- Notification channels ---------------------------------------
        g = QGroupBox("Notification Channels")
        gl = QVBoxLayout(g)
        self.sw_sound = ToggleSwitch(s.channels.sound)
        self.sw_desktop = ToggleSwitch(s.channels.desktop)
        self.sw_haptics = ToggleSwitch(s.channels.haptics)
        self.btn_sound = QPushButton("Test")
        self.btn_desktop = QPushButton("Test")
        self.btn_haptics = QPushButton("Test")
        gl.addWidget(_row("Headset sound", None, self.sw_sound, self.btn_sound))
        self.sl_volume = QSlider(Qt.Horizontal)
        self.sl_volume.setRange(0, 100)
        self.sl_volume.setValue(int(round(s.sound_volume * 100)))
        self.sl_volume.setFixedWidth(260)
        self.lbl_volume = QLabel(f"{self.sl_volume.value()}%")
        self.lbl_volume.setFixedWidth(52)
        self.lbl_volume.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_volume.setStyleSheet(f"color: {MUTED}; font-size: 15px;")
        gl.addWidget(_row("  Volume", None, self.sl_volume, self.lbl_volume))
        gl.addWidget(_row("Push notification", None, self.sw_desktop, self.btn_desktop))
        gl.addWidget(_row("Controller vibration", None, self.sw_haptics, self.btn_haptics))
        self.sl_haptics = QSlider(Qt.Horizontal)
        self.sl_haptics.setRange(5, 100)
        self.sl_haptics.setValue(int(round(s.haptics_strength * 100)))
        self.sl_haptics.setFixedWidth(260)
        self.lbl_haptics = QLabel(f"{self.sl_haptics.value()}%")
        self.lbl_haptics.setFixedWidth(52)
        self.lbl_haptics.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_haptics.setStyleSheet(f"color: {MUTED}; font-size: 15px;")
        gl.addWidget(_row("  Vibration strength", None, self.sl_haptics, self.lbl_haptics))
        self.lbl_test = QLabel("")
        self.lbl_test.setStyleSheet(f"color: {MUTED}; font-size: 14px;")
        gl.addWidget(self.lbl_test)
        lay.addWidget(g)
        lay.addStretch()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.sw_autostart.toggled.connect(self._toggle_autostart)
        self.sw_monitoring.toggled.connect(self._toggle_monitoring)
        for sw in (self.sw_limit, self.sw_full, self.sw_low, self.sw_sound, self.sw_desktop, self.sw_haptics):
            sw.toggled.connect(self._save)
        for sp in (self.sp_limit, self.sp_full, self.sp_low):
            sp.valueChanged.connect(self._save)
        self.sl_volume.valueChanged.connect(lambda v: self._slider_changed(self.sl_volume, self.lbl_volume, v))
        self.sl_haptics.valueChanged.connect(lambda v: self._slider_changed(self.sl_haptics, self.lbl_haptics, v))
        self.sl_volume.sliderReleased.connect(self._save)
        self.sl_haptics.sliderReleased.connect(self._save)
        self.btn_sound.clicked.connect(lambda: self._test("sound"))
        self.btn_desktop.clicked.connect(lambda: self._test("desktop"))
        self.btn_haptics.clicked.connect(lambda: self._test("haptics"))
        self._sync_enabled()

    def _toggle_autostart(self, enabled: bool) -> None:
        self.settings.autostart_enabled = enabled
        config.save(self.settings)
        service.set_autostart(enabled)

    def _toggle_monitoring(self, enabled: bool) -> None:
        self.settings.monitoring_enabled = enabled
        config.save(self.settings)
        service.set_service_running(enabled)
        self._sync_enabled()

    def _slider_changed(self, slider: QSlider, label: QLabel, value: int) -> None:
        label.setText(f"{value}%")
        if not slider.isSliderDown():
            self._save()

    def _sync_enabled(self) -> None:
        self.sp_limit.setEnabled(self.sw_limit.isChecked())
        self.sp_full.setEnabled(self.sw_full.isChecked())
        self.sp_low.setEnabled(self.sw_low.isChecked())
        self.sl_volume.setEnabled(self.sw_sound.isChecked())
        self.lbl_volume.setEnabled(self.sw_sound.isChecked())
        self.sl_haptics.setEnabled(self.sw_haptics.isChecked())
        self.lbl_haptics.setEnabled(self.sw_haptics.isChecked())

    def _save(self, *_):
        s = self.settings
        s.autostart_enabled = self.sw_autostart.isChecked()
        s.monitoring_enabled = self.sw_monitoring.isChecked()
        s.charge_limit_enabled = self.sw_limit.isChecked()
        s.charge_limit_percent = self.sp_limit.value()
        s.notify_full_enabled = self.sw_full.isChecked()
        s.notify_full_percent = self.sp_full.value()
        s.notify_low_enabled = self.sw_low.isChecked()
        s.notify_low_percent = self.sp_low.value()
        s.channels.sound = self.sw_sound.isChecked()
        s.channels.desktop = self.sw_desktop.isChecked()
        s.channels.haptics = self.sw_haptics.isChecked()
        s.sound_volume = self.sl_volume.value() / 100
        s.haptics_strength = self.sl_haptics.value() / 100
        config.save(s)
        self._sync_enabled()

    def _test(self, channel: str) -> None:
        ch = config.Channels(sound=False, desktop=False, haptics=False)
        setattr(ch, channel, True)
        res = Notifier(self.settings).send(
            Message(Kind.TEST, "Test notification", "This is how battery alerts will reach you."), ch)
        ok = res.get(channel)
        self.lbl_test.setText("✔ Test sent" if ok else "✖ Channel unavailable (see README)")


class OverviewTab(QWidget):
    def __init__(self, storage: Storage, parent=None):
        super().__init__(parent)
        self.storage = storage
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.setSpacing(14)

        self.big = QLabel("– %")
        self.big.setAlignment(Qt.AlignCenter)
        self.big.setStyleSheet("font-size: 72px; font-weight: 700;")
        self.sub = QLabel("")
        self.sub.setAlignment(Qt.AlignCenter)
        self.sub.setStyleSheet(f"color: {MUTED}; font-size: 20px;")
        lay.addWidget(self.big)
        lay.addWidget(self.sub)

        grid = QGridLayout()
        grid.setSpacing(12)
        self.c_power = StatCard("Power")
        self.c_temp = StatCard("Temperature")
        self.c_volt = StatCard("Voltage")
        self.c_health = StatCard("Battery Health (Est.)")
        self.c_cap = StatCard("Capacity")
        self.c_cycles = StatCard("Charge Cycles")
        self.c_wear = StatCard("Battery Wear")
        self.c_limit = StatCard("Charge Limit")
        cards = [self.c_power, self.c_temp, self.c_volt, self.c_limit,
                 self.c_health, self.c_cap, self.c_cycles, self.c_wear]
        for i, c in enumerate(cards):
            grid.addWidget(c, i // 4, i % 4)
        lay.addLayout(grid)
        lay.addStretch()

    def update_view(self, r: BatteryReading | None, daemon: dict | None, settings: config.Settings) -> None:
        if r is None:
            self.big.setText("No Battery")
            self.sub.setText("No battery found under /sys/class/power_supply.")
            return
        color = BAD if r.percent <= settings.notify_low_percent else (GOOD if r.plugged else None)
        self.big.setText(f"{r.percent:.0f}%")
        self.big.setStyleSheet(f"font-size: 72px; font-weight: 700; color: {color or ACCENT};")
        sub = STATUS_TEXT.get(r.status, r.status)
        if not settings.monitoring_enabled:
            sub = f"{sub} · Background monitoring paused"
        elif daemon and daemon.get("charge_limited"):
            sub = f"Charge limit ({settings.charge_limit_percent}%) reached – charging paused"
        self.sub.setText(sub)

        if r.power_w is not None:
            self.c_power.set(f"{r.power_w:+.1f} W",
                             f"{r.current_ma:+.0f} mA" if r.current_ma is not None else "")
        else:
            self.c_power.set("–", f"{r.current_ma:+.0f} mA" if r.current_ma is not None else "")
        self.c_temp.set(f"{r.temp_c:.1f} °C" if r.temp_c is not None else "–",
                        color=WARN if (r.temp_c or 0) >= 40 else None)
        self.c_volt.set(f"{r.voltage_v:.2f} V" if r.voltage_v else "–")

        if not settings.monitoring_enabled:
            self.c_limit.set("Paused", "Monitoring service is off", color=WARN)
        elif not settings.charge_limit_enabled:
            self.c_limit.set("Off", "Charges up to 100%")
        elif daemon:
            method = daemon.get("charge_control_method", "none")
            ok = method != "none"
            self.c_limit.set(f"{settings.charge_limit_percent}%", METHOD_TEXT.get(method, method),
                             color=None if ok else WARN)
        else:
            self.c_limit.set(f"{settings.charge_limit_percent}%", "Daemon not running!", color=BAD)

        design = settings.design_capacity_override_mah or r.charge_full_design_mah
        h = summarize(self.storage, design, r.kernel_health_percent)
        if h.health_percent:
            col = GOOD if h.health_percent >= 85 else (WARN if h.health_percent >= 70 else BAD)
            noun = "session" if h.sessions_used == 1 else "sessions"
            self.c_health.set(f"{h.health_percent:.0f}%", f"from {h.sessions_used} charge {noun}", col)
        elif h.kernel_health_percent:
            self.c_health.set(f"{h.kernel_health_percent:.0f}%", "reported by controller")
        else:
            self.c_health.set("–", "Needs charge sessions with ≥ 15% gain")
        cap_sub = f"Design: {design:.0f} mAh" if design else "Design capacity unknown"
        if h.kernel_health_percent and h.health_percent:
            cap_sub += f" · Controller: {h.kernel_health_percent:.0f}%"
        self.c_cap.set(f"{h.estimated_mah:.0f} mAh" if h.estimated_mah else "–", cap_sub)
        cyc = f"{h.charge_cycles:.1f}" if h.charge_cycles is not None else "–"
        self.c_cycles.set(cyc, f"Controller: {r.cycle_count}" if r.cycle_count is not None else "measured")
        self.c_wear.set(f"{h.wear_cycles:.1f}" if h.wear_cycles is not None else "–",
                        "Wear cycles (SoC-weighted)")


class MainWindow(QMainWindow):
    def __init__(self, auto_start_about: bool = True):
        super().__init__()
        self.setWindowTitle(__short_name__)
        self.resize(1280, 860)
        icon_path = service.find_icon_path()
        if icon_path:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.storage = Storage()
        self.settings = config.load()
        try:
            self.battery = open_battery()
        except FileNotFoundError:
            self.battery = None

        self.tabs = QTabWidget()
        self.overview = OverviewTab(self.storage)
        self.settings_tab = SettingsTab(self.settings)
        self.stats = StatsTab(self.storage)
        self.about = AboutTab(self.settings, auto_start=auto_start_about)
        self.tabs.addTab(self.overview, "Overview")
        self.tabs.addTab(self.settings_tab, "Settings")
        self.tabs.addTab(self.stats, "Statistics")
        self.tabs.addTab(self.about, "About")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(self.tabs)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(5000)
        self.refresh()

    @staticmethod
    def _pid_alive(pid: object) -> bool:
        if not isinstance(pid, int) or pid <= 0:
            return False
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
            return b"fbats" in cmdline
        except OSError:
            return False

    def _daemon_status(self) -> dict | None:
        try:
            st = json.loads((config.data_dir() / "status.json").read_text())
        except (OSError, ValueError):
            return None
        max_age = max(60, self.settings.sample_interval_s * 4)
        if time.time() - st.get("updated", 0) < max_age:
            return st
        # Right after waking from sleep, status.json may briefly carry the pre-sleep timestamp
        # while fbats.service is still alive and completing its first post-resume cycle.
        if self._pid_alive(st.get("pid")):
            st["_stale_reading"] = True
            return st
        return None

    def refresh(self) -> None:
        daemon = self._daemon_status()
        reading = None
        if daemon and not daemon.get("_stale_reading"):
            reading = BatteryReading(**daemon["reading"])
        elif self.battery is not None:
            reading = self.battery.read()
        self.overview.update_view(reading, daemon, self.settings)
        if self.tabs.currentWidget() is self.stats and int(time.time()) % 30 < 5:
            self.stats.refresh_sessions()

    def _tab_changed(self, _idx: int) -> None:
        if self.tabs.currentWidget() is self.overview:
            self.refresh()
        elif self.tabs.currentWidget() is self.stats:
            self.stats.refresh_sessions()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.timer.stop()
        self.storage.close()
        super().closeEvent(event)


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(__short_name__)
    app.setDesktopFileName("fbats")
    icon_path = service.find_icon_path()
    if icon_path:
        app.setWindowIcon(QIcon(str(icon_path)))
    app.setStyleSheet(STYLESHEET)
    win = MainWindow()
    win.show()
    return app.exec()
