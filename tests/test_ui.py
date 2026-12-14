"""Comprehensive offscreen UI tests for all tabs, switches, sliders, stats, and About tab."""

import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_ui_empty_database_and_no_battery(sysfs):
    """Fresh startup without battery or recorded data must not crash."""
    from fbats.ui.app import MainWindow

    app = _app()
    win = MainWindow(auto_start_about=False)
    assert win.overview.big.text() == "No Battery"
    win.tabs.setCurrentIndex(2)
    assert win.stats.selector.count() == 1  # only 24h entry
    assert win.stats.chart.title() == "No battery data recorded in the last 24h"
    win.close()
    app.processEvents()


def test_ui_builds_with_simulated_data_and_all_controls(monkeypatch):
    monkeypatch.setenv("FBATS_SIMULATE", "1")
    from fbats import __donate_url__, __version__, config
    from fbats.daemon import Daemon
    from fbats.ui.app import MainWindow
    from fbats.updater import ReleaseInfo

    d = Daemon()
    d.battery.speed = 3000
    for _ in range(15):
        d.battery._last -= 60
        d.step()
    d.storage.close()

    app = _app()
    win = MainWindow(auto_start_about=False)

    assert win.tabs.count() == 4
    assert [win.tabs.tabText(i) for i in range(4)] == ["Overview", "Settings", "Statistics", "About"]
    assert win.windowTitle() == "FBaTs"

    # Overview displays live daemon data
    assert win.overview.big.text().endswith("%")
    assert win.overview.c_limit._value.text() == "80%"

    # Settings: exercise every switch, spinbox, and slider
    st = win.settings_tab
    assert st.sw_autostart.isChecked() is True
    assert st.sw_monitoring.isChecked() is True
    assert st.sw_sound.isChecked() is True
    assert st.sw_desktop.isChecked() is True
    assert st.sw_haptics.isChecked() is True

    # Mock systemctl calls in service module so unit tests never touch host systemd
    from fbats import service

    monkeypatch.setattr(service, "set_autostart", lambda _on: True)
    monkeypatch.setattr(service, "set_service_running", lambda _on: True)

    st.sw_autostart.click()  # Off
    st.sp_limit.setValue(85)
    st.sp_full.setValue(85)
    st.sp_low.setValue(25)
    st.sw_limit.click()  # Off
    assert st.sp_limit.isEnabled() is False
    st.sw_full.click()  # Off
    assert st.sp_full.isEnabled() is False
    st.sw_low.click()  # Off
    assert st.sp_low.isEnabled() is False

    # Channels: all start ON -> toggle sound off, push off, haptics off
    st.sw_sound.click()
    assert st.sl_volume.isEnabled() is False
    st.sw_desktop.click()
    st.sw_haptics.click()
    assert st.sl_haptics.isEnabled() is False

    # Sliders via keyboard/setValue -> update label + persist config
    st.sl_volume.setValue(45)
    st.sl_haptics.setValue(90)
    assert st.lbl_volume.text() == "45%"
    assert st.lbl_haptics.text() == "90%"

    saved = config.load()
    assert saved.autostart_enabled is False
    assert saved.monitoring_enabled is True
    assert saved.charge_limit_enabled is False
    assert saved.charge_limit_percent == 85
    assert saved.notify_full_enabled is False
    assert saved.notify_full_percent == 85
    assert saved.notify_low_enabled is False
    assert saved.notify_low_percent == 25
    assert saved.channels.sound is False
    assert saved.channels.desktop is False
    assert saved.channels.haptics is False
    assert saved.sound_volume == 0.45
    assert saved.haptics_strength == 0.90

    # Switching back to Overview refreshes limit card immediately to "Off"
    win.tabs.setCurrentIndex(1)
    win.tabs.setCurrentIndex(0)
    assert win.overview.c_limit._value.text() == "Off"

    # Disabling background monitoring service shows "Paused" in Overview
    st.sw_monitoring.click()
    assert config.load().monitoring_enabled is False
    win.tabs.setCurrentIndex(1)
    win.tabs.setCurrentIndex(0)
    assert win.overview.c_limit._value.text() == "Paused"

    # Test buttons (mocked)
    from fbats.ui import app as ui_app

    monkeypatch.setattr(ui_app.Notifier, "send", lambda self, msg, ch=None: {"sound": True, "haptics": False})
    st.btn_sound.click()
    assert "✔" in st.lbl_test.text()
    st.btn_haptics.click()
    assert "✖" in st.lbl_test.text()

    # Statistics tab: 24h view vs session selection via table click
    win.tabs.setCurrentIndex(2)
    assert win.stats.selector.count() >= 2
    win.stats.selector.setCurrentIndex(0)  # 24h
    assert win.stats.c_slow._sub.text() == "Avg. power (24h)"
    win.stats.table.cellClicked.emit(0, 0)
    assert win.stats.selector.currentIndex() == 1

    # About tab: version, links, donation URL, changelog, update settings & callback
    win.tabs.setCurrentIndex(3)
    ab = win.about
    assert f"Version {__version__}" in ab.lbl_version.text()
    assert __donate_url__ in ab.lnk_donate.text()
    assert "RainBowFl4sh" in ab.lnk_author.text()
    assert f"Version {__version__}  (installed)" in ab.txt_changelog.toPlainText()

    # Toggle update settings and verify persistence
    ab.cmb_freq.setCurrentIndex(1)  # daily
    ab.sw_update_auto.click()
    assert config.load().update_frequency == "daily"
    assert config.load().update_auto is True

    # Simulate an available update result
    rel = ReleaseInfo(version="1.1", html_url="https://github.com/RainBowFl4sh/Frame-Battery-Toolset/releases/tag/v1.1")
    ab._on_check_finished(rel, None, auto=False)
    assert "1.1" in ab.lbl_status.text()
    assert ab.btn_install.isVisibleTo(ab)
    assert ab.lnk_notes.isVisibleTo(ab)

    # Simulate up-to-date result
    ab._on_check_finished(ReleaseInfo(version=__version__, html_url=rel.html_url), None, auto=False)
    assert "latest version" in ab.lbl_status.text()

    win.close()
    app.processEvents()


def test_overview_states_low_battery_and_missing_power():
    from fbats import config
    from fbats.battery import BatteryReading
    from fbats.storage import Storage
    from fbats.ui.app import OverviewTab

    _app()
    st = Storage(":memory:")
    tab = OverviewTab(st)
    s = config.Settings()

    r1 = BatteryReading(timestamp=time.time(), percent=18.0, status="Discharging", plugged=False,
                        current_ma=-2100.0, voltage_v=3.55, power_w=-7.5, temp_c=42.5)
    tab.update_view(r1, None, s)
    assert tab.big.text() == "18%"
    assert tab.c_power._value.text() == "-7.5 W"
    assert tab.c_limit._sub.text() == "Daemon not running!"

    r2 = BatteryReading(timestamp=time.time(), percent=50.0, status="Unknown", plugged=False,
                        current_ma=None, voltage_v=3.8, power_w=None, temp_c=None)
    tab.update_view(r2, {"charge_control_method": "none", "charge_limited": False}, s)
    assert tab.c_power._value.text() == "–"
    assert tab.c_temp._value.text() == "–"
    st.close()
