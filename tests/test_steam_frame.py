"""Tests for Steam Frame hardware integration (PM8550B charger, SteamVR bridge, 1h-24h stats)."""

from __future__ import annotations

import time
from pathlib import Path
from unittest import mock

import pytest

from fbats.battery import BatteryReading, SysfsBattery
from fbats.charge_control import SysfsChargeController
from fbats.notify import Kind, Message, send_desktop
from fbats.openvr_bridge import parse_ivrsystem_fntable
from fbats.storage import Storage


def _make_steam_frame_sysfs(tmp_path: Path, *, pause_attr: bool = True, online: int = 1) -> Path:
    bat = tmp_path / "max1720x_bat_7-36"
    bat.mkdir()
    (bat / "type").write_text("Battery\n")
    (bat / "status").write_text("Charging\n" if online else "Discharging\n")
    (bat / "capacity").write_text("82\n")
    (bat / "charge_now").write_text("2300000\n")
    (bat / "charge_full").write_text("2786000\n")
    (bat / "charge_full_design").write_text("2730000\n")
    (bat / "voltage_now").write_text("8560000\n")
    (bat / "current_now").write_text("1500000\n" if online else "-500000\n")

    chg = tmp_path / "pm8550b-charger"
    chg.mkdir()
    (chg / "type").write_text("Unknown\n")
    (chg / "online").write_text(f"{online}\n")
    if pause_attr:
        (chg / "charging_pause").write_text("0\n")
    (chg / "charging_enable").write_text("1\n")
    return bat


def test_pm8550b_charging_pause_discovered_on_sibling_charger(tmp_path):
    bat_dir = _make_steam_frame_sysfs(tmp_path, pause_attr=True)
    ctrl = SysfsChargeController(bat_dir)
    assert ctrl.method == "charging_pause"
    assert ctrl.control_path.name == "pm8550b-charger"

    # At 82% with 80% limit -> pauses charging
    assert ctrl.apply(82.0, True, 80, 5) is True
    assert (tmp_path / "pm8550b-charger/charging_pause").read_text() == "1"

    # Inside hysteresis band (78%) -> stays paused
    assert ctrl.apply(78.0, True, 80, 5) is True
    assert (tmp_path / "pm8550b-charger/charging_pause").read_text() == "1"

    # Drops to 75% (limit - hysteresis) -> resumes charging
    assert ctrl.apply(75.0, True, 80, 5) is False
    assert (tmp_path / "pm8550b-charger/charging_pause").read_text() == "0"

    # Re-inhibit and release
    assert ctrl.apply(85.0, True, 80, 5) is True
    ctrl.release()
    assert (tmp_path / "pm8550b-charger/charging_pause").read_text() == "0"


def test_pm8550b_charging_enable_fallback(tmp_path):
    bat_dir = _make_steam_frame_sysfs(tmp_path, pause_attr=False)
    ctrl = SysfsChargeController(bat_dir)
    assert ctrl.method == "charging_enable"
    assert ctrl.control_path.name == "pm8550b-charger"

    assert ctrl.apply(81.0, True, 80, 5) is True
    assert (tmp_path / "pm8550b-charger/charging_enable").read_text() == "0"

    # Unplugging must always re-enable charging
    assert ctrl.apply(81.0, False, 80, 5) is False
    assert (tmp_path / "pm8550b-charger/charging_enable").read_text() == "1"


def test_charger_node_marks_plugged_even_when_discharging(tmp_path):
    bat_dir = _make_steam_frame_sysfs(tmp_path, online=1)
    (bat_dir / "status").write_text("Discharging\n")
    bat = SysfsBattery(root=str(tmp_path))
    reading = bat.read()
    assert reading.plugged is True
    assert reading.percent == 82.0


def test_parse_openvr_ivrsystem_fntable():
    sample_header = """
    static const char * IVRSystem_Version = "IVRSystem_022";
    struct VR_IVRSystem_FnTable
    {
        void (OPENVR_FNTABLE_CALLTYPE *GetRecommendedRenderTargetSize)(uint32_t * w, uint32_t * h);
        // comment line
        ETrackedDeviceClass (OPENVR_FNTABLE_CALLTYPE *GetTrackedDeviceClass)(uint32_t dev);
        bool (OPENVR_FNTABLE_CALLTYPE *IsTrackedDeviceConnected)(uint32_t dev);
        float (OPENVR_FNTABLE_CALLTYPE *GetFloatTrackedDeviceProperty)(uint32_t dev, int prop, int * err);
        void (OPENVR_FNTABLE_CALLTYPE *TriggerHapticPulse)(uint32_t dev, uint32_t axis, unsigned short us);
    };
    """
    version, table = parse_ivrsystem_fntable(sample_header)
    assert version == "IVRSystem_022"
    assert table == {
        "GetRecommendedRenderTargetSize": 0,
        "GetTrackedDeviceClass": 1,
        "IsTrackedDeviceConnected": 2,
        "GetFloatTrackedDeviceProperty": 3,
        "TriggerHapticPulse": 4,
    }


def test_send_desktop_uses_vrcmd_notify_when_available():
    msg = Message(Kind.FULL, "Battery at 80%", "Unplug the charger.")
    with (
        mock.patch("fbats.openvr_bridge.find_vrcmd", return_value="/opt/steamvr/bin/linuxarm64/vrcmd"),
        mock.patch("fbats.openvr_bridge.send_vr_notification", return_value=True) as vr_mock,
        mock.patch("shutil.which", return_value=None),
    ):
        assert send_desktop(msg) is True
        vr_mock.assert_called_once_with("Battery at 80% – Unplug the charger.")


def test_stats_tab_time_range_presets(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from fbats.ui.stats import TIME_PRESETS, StatsTab

    _app = QApplication.instance() or QApplication([])
    storage = Storage(tmp_path / "stats.db")
    now = time.time()
    sid = storage.start_session(now - 3600, 30.0)
    for mins_ago, pct, pwr in ((180, 60.0, -5.0), (60, 30.0, 15.0), (30, 55.0, 14.0), (5, 80.0, 7.0)):
        storage.add_sample(
            BatteryReading(
                timestamp=now - mins_ago * 60,
                percent=pct,
                status="Charging" if pwr > 0 else "Discharging",
                plugged=pwr > 0,
                power_w=pwr,
            ),
            sid if mins_ago <= 60 else None,
        )
    storage.update_session(sid, end_ts=now - 300, end_percent=80.0, charged_mah=1400.0)

    tab = StatsTab(storage)
    assert list(tab.preset_buttons.keys()) == [h for h, _ in TIME_PRESETS]
    for hours in (1, 3, 6, 12, 24):
        tab.select_time_range(hours)
        assert tab._active_hours == hours
        assert tab.preset_buttons[hours].isChecked()
        for other_h, btn in tab.preset_buttons.items():
            if other_h != hours:
                assert not btn.isChecked()

    # Selecting a specific charging session unchecks all rolling presets
    tab.selector.setCurrentIndex(1)
    assert not any(btn.isChecked() for btn in tab.preset_buttons.values())
    storage.close()


def test_openvr_event_struct_matches_linux_abi():
    import ctypes

    from fbats.openvr_bridge import VREvent_t, parse_fntable

    assert ctypes.sizeof(VREvent_t) == 60
    assert VREvent_t.data.offset == 12

    sample_ov = """
    static const char * IVROverlay_Version = "IVROverlay_028";
    struct VR_IVROverlay_FnTable
    {
        EVROverlayError (OPENVR_FNTABLE_CALLTYPE *FindOverlay)(char * key, VROverlayHandle_t * h);
        EVROverlayError (OPENVR_FNTABLE_CALLTYPE *CreateDashboardOverlay)(char * k, char * n, u64 * m, u64 * t);
        EVROverlayError (OPENVR_FNTABLE_CALLTYPE *SetOverlayFromFile)(VROverlayHandle_t h, char * path);
    };
    """
    ver, table = parse_fntable(sample_ov, "IVROverlay")
    assert ver == "IVROverlay_028"
    assert table == {
        "FindOverlay": 0,
        "CreateDashboardOverlay": 1,
        "SetOverlayFromFile": 2,
    }


def test_vulkan_overlay_structs_match_linux_lp64_abi():
    import ctypes

    from fbats import vk_overlay as vko

    expected_sizes = {
        vko.VkApplicationInfo: 48,
        vko.VkInstanceCreateInfo: 64,
        vko.VkExtensionProperties: 260,
        vko.VkQueueFamilyProperties: 24,
        vko.VkDeviceQueueCreateInfo: 40,
        vko.VkDeviceCreateInfo: 72,
        vko.VkCommandPoolCreateInfo: 24,
        vko.VkPhysicalDeviceMemoryProperties: 520,
        vko.VkImageCreateInfo: 88,
        vko.VkMemoryRequirements: 24,
        vko.VkMemoryAllocateInfo: 32,
        vko.VkBufferCreateInfo: 56,
        vko.VkCommandBufferAllocateInfo: 32,
        vko.VkFenceCreateInfo: 24,
        vko.VkCommandBufferBeginInfo: 32,
        vko.VkImageMemoryBarrier: 72,
        vko.VkBufferImageCopy: 56,
        vko.VkSubmitInfo: 72,
        vko.VRVulkanTextureData_t: 64,
        vko.VRTexture_t: 16,
    }
    for cls, size in expected_sizes.items():
        assert ctypes.sizeof(cls) == size, f"{cls.__name__}: got {ctypes.sizeof(cls)}, expected {size}"
    assert vko.VRTexture_t.eType.offset == 8
    assert vko.VRTexture_t.eColorSpace.offset == 12
    assert vko.VRVulkanTextureData_t.m_nQueueFamilyIndex.offset == 40
    assert vko.VRVulkanTextureData_t.m_nSampleCount.offset == 56


def test_overlay_instance_lock_and_qt_host_interaction(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("FBATS_SIMULATE", "1")
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QScrollArea, QSlider, QSpinBox, QStyle, QStyleOptionSpinBox

    from fbats.ui.widgets import ToggleSwitch
    from fbats.vr_overlay import PANEL_HEIGHT, PANEL_WIDTH, QtOverlayHost, _InstanceLock

    lock1 = _InstanceLock(tmp_path / "ov.lock")
    lock2 = _InstanceLock(tmp_path / "ov.lock")
    assert lock1.acquire() is None
    busy_pid = lock2.acquire()
    assert busy_pid is not None and busy_pid > 0
    lock1.release()
    assert lock2.acquire() is None
    lock2.release()

    host = QtOverlayHost(auto_start_about=False)
    host._shm = tmp_path
    try:
        rgba = host.render_rgba()
        assert len(rgba) == PANEL_WIDTH * PANEL_HEIGHT * 4

        # Vulkan submission path skips identical unchanged frames unless force=True
        fake_vk = mock.MagicMock()
        fake_vk.vk_ready = True
        fake_vk.submit_panel_rgba.return_value = 0
        assert host.submit_frame(fake_vk, force=True) is True
        assert fake_vk.submit_panel_rgba.call_count == 1
        assert host.submit_frame(fake_vk) is True
        assert fake_vk.submit_panel_rgba.call_count == 1

        # Fallback PNG path writes unique rolling filenames and prunes old ones
        fake_file_vr = mock.MagicMock()
        fake_file_vr.vk_ready = False
        fake_file_vr.set_panel_file.return_value = 0
        seen_paths: list[Path] = []
        for _ in range(5):
            assert host.submit_frame(fake_file_vr) is True
            seen_paths.append(fake_file_vr.set_panel_file.call_args.args[0])
        assert len(set(seen_paths)) == 5
        assert not seen_paths[0].exists()
        assert seen_paths[-1].is_file()

        def click(w, pt=None):
            pt = w.rect().center() if pt is None else pt
            pos = w.mapTo(host.win, pt)
            x, y = float(pos.x()), float(pos.y())
            return host.handle_pointer_events([("move", x, y), ("down", x, y), ("up", x, y)])

        # Click Settings tab
        tabbar = host.win.tabs.tabBar()
        assert click(tabbar, tabbar.tabRect(1).center())
        assert host.win.tabs.currentIndex() == 1

        # ToggleSwitch click
        switches = host.win.tabs.currentWidget().findChildren(ToggleSwitch)
        sw = switches[2]
        before = sw.isChecked()
        click(sw)
        assert sw.isChecked() != before
        click(sw)
        assert sw.isChecked() == before

        # QSpinBox up arrow click
        spin = host.win.tabs.currentWidget().findChildren(QSpinBox)[1]
        opt = QStyleOptionSpinBox()
        spin.initStyleOption(opt)
        up_rect = spin.style().subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxUp, spin)
        before_spin = spin.value()
        click(spin, up_rect.center())
        assert spin.value() > before_spin

        # QSlider drag
        slider = host.win.tabs.currentWidget().findChildren(QSlider)[0]
        p1 = slider.mapTo(host.win, QPoint(int(slider.width() * 0.2), slider.height() // 2))
        p2 = slider.mapTo(host.win, QPoint(int(slider.width() * 0.8), slider.height() // 2))
        before_slider = slider.value()
        host.handle_pointer_events([
            ("move", float(p1.x()), float(p1.y())),
            ("down", float(p1.x()), float(p1.y())),
            ("move", float(p2.x()), float(p2.y())),
            ("up", float(p2.x()), float(p2.y())),
        ])
        assert slider.value() != before_slider

        # QScrollArea wheel bubbling
        sa = host.win.tabs.currentWidget().findChildren(QScrollArea)[0]
        sb = sa.verticalScrollBar()
        center = sa.viewport().mapTo(host.win, sa.viewport().rect().center())
        host.handle_pointer_events([
            ("move", float(center.x()), float(center.y())),
            ("scroll", 0.0, -3.0),
        ])
        assert sb.value() > 0

        # Statistics tab preset buttons
        assert click(tabbar, tabbar.tabRect(2).center())
        assert host.win.tabs.currentIndex() == 2
        stats_tab = host.win.tabs.currentWidget()
        click(stats_tab.preset_buttons[3])
        assert stats_tab._active_hours == 3
    finally:
        host.cleanup()


def test_sleep_charging_uses_hardware_charge_now_delta(tmp_path):
    from fbats.health import SessionTracker, summarize

    st = Storage(tmp_path / "sleep_hw.db")
    tr = SessionTracker(st)
    t0 = 1_700_000_000.0
    # Start charging at 30% (819 mAh of 2730 mAh design)
    tr.update(BatteryReading(
        timestamp=t0, percent=30.0, status="Charging", plugged=True,
        current_ma=2000.0, charge_now_mah=819.0, charge_full_design_mah=2730.0,
    ))
    # Headset sleeps for 1 hour while charging to 80% (2184 mAh -> +1365 mAh)
    tr.update(BatteryReading(
        timestamp=t0 + 3600.0, percent=80.0, status="Charging", plugged=True,
        current_ma=1200.0, charge_now_mah=2184.0, charge_full_design_mah=2730.0,
    ))
    # Unplug shortly after waking
    tr.update(BatteryReading(
        timestamp=t0 + 3620.0, percent=80.0, status="Discharging", plugged=False,
        current_ma=-400.0, charge_now_mah=2184.0, charge_full_design_mah=2730.0,
    ))

    summary = summarize(st, design_mah=2730.0)
    assert summary.sessions_used == 1
    assert summary.estimated_mah == pytest.approx(2730.0, rel=0.02)
    assert summary.health_percent == pytest.approx(100.0, rel=0.02)
    st.close()


def test_sleep_charging_without_charge_now_does_not_corrupt_health(tmp_path):
    from fbats.health import SessionTracker, summarize

    st = Storage(tmp_path / "sleep_no_mah.db")
    tr = SessionTracker(st)
    t0 = 1_700_000_000.0
    tr.update(BatteryReading(
        timestamp=t0, percent=30.0, status="Charging", plugged=True,
        current_ma=1800.0, charge_full_design_mah=2730.0,
    ))
    # 2 minutes awake -> small ~60 mAh gain
    tr.update(BatteryReading(
        timestamp=t0 + 120.0, percent=32.0, status="Charging", plugged=True,
        current_ma=1800.0, charge_full_design_mah=2730.0,
    ))
    # 1 hour sleep gap without charge_now_mah -> wakes at 80%
    tr.update(BatteryReading(
        timestamp=t0 + 3720.0, percent=80.0, status="Charging", plugged=True,
        current_ma=900.0, charge_full_design_mah=2730.0,
    ))
    tr.update(BatteryReading(
        timestamp=t0 + 3740.0, percent=80.0, status="Discharging", plugged=False,
        current_ma=-400.0, charge_full_design_mah=2730.0,
    ))

    # Must NOT record a garbage ~120 mAh / 4% health session!
    summary = summarize(st, design_mah=2730.0)
    assert summary.sessions_used == 0
    assert summary.estimated_mah is None
    st.close()


def test_sleep_unplug_and_replug_splits_sessions(tmp_path):
    from fbats.health import SessionTracker

    st = Storage(tmp_path / "sleep_split.db")
    tr = SessionTracker(st)
    t0 = 1_700_000_000.0
    tr.update(BatteryReading(
        timestamp=t0, percent=50.0, status="Charging", plugged=True,
        current_ma=2000.0, charge_now_mah=1365.0, charge_full_design_mah=2730.0,
    ))
    tr.update(BatteryReading(
        timestamp=t0 + 180.0, percent=80.0, status="Charging", plugged=True,
        current_ma=2000.0, charge_now_mah=2184.0, charge_full_design_mah=2730.0,
    ))
    # Long sleep gap; headset was unplugged, used down to 35%, and replugged before waking
    tr.update(BatteryReading(
        timestamp=t0 + 7200.0, percent=35.0, status="Charging", plugged=True,
        current_ma=2000.0, charge_now_mah=955.0, charge_full_design_mah=2730.0,
    ))
    sessions = st.sessions(limit=10)
    assert len(sessions) == 2
    assert sessions[1].end_ts == t0 + 180.0
    assert sessions[0].start_ts == t0 + 7200.0
    assert sessions[0].start_percent == 35.0
    st.close()


def test_summarize_filters_historical_corrupted_outliers(tmp_path):
    from fbats.health import summarize

    st = Storage(tmp_path / "outliers.db")
    sid_bad = st.start_session(1000.0, 20.0)
    st.update_session(sid_bad, end_ts=5000.0, end_percent=80.0, charged_mah=150.0, est_capacity_mah=250.0)
    sid_ok = st.start_session(6000.0, 20.0)
    st.update_session(sid_ok, end_ts=9000.0, end_percent=80.0, charged_mah=1600.0, est_capacity_mah=2666.0)

    summary = summarize(st, design_mah=2730.0)
    assert summary.sessions_used == 1
    assert summary.estimated_mah == pytest.approx(2666.0)
    st.close()


def test_charge_control_reapplies_charging_pause_after_pmic_sleep_reset(tmp_path):
    bat_dir = _make_steam_frame_sysfs(tmp_path, pause_attr=True)
    pause_file = tmp_path / "pm8550b-charger/charging_pause"
    ctrl = SysfsChargeController(bat_dir)

    # Reach 80% -> pauses charging
    assert ctrl.apply(80.0, True, 80, 5) is True
    assert pause_file.read_text() == "1"

    # Simulate PM8550B firmware/kernel resetting charging_pause to 0 during suspend/resume
    pause_file.write_text("0\n")
    ctrl.sync_after_resume()
    assert ctrl.inhibited is False
    assert ctrl.apply(81.0, True, 80, 5) is True
    assert pause_file.read_text() == "1"

    # Even without explicit sync_after_resume, external reset inside hysteresis band is detected & re-applied
    pause_file.write_text("0\n")
    assert ctrl.apply(78.0, True, 80, 5) is True
    assert pause_file.read_text() == "1"


def test_steam_frame_rescaled_ui_percent_does_not_underreport_health(tmp_path):
    """SteamOS UI 100% equals ~90.6% of raw max1720x cell (8.80V cap); health must use raw %."""
    from fbats.health import SessionTracker, summarize

    st = Storage(tmp_path / "sf_health.db")
    tr = SessionTracker(st)
    t0 = 1_700_000_000.0
    # 30% -> 80% UI (+50% UI) corresponds to ~27.2% -> ~72.5% raw (+45.3% raw) on a 2730 mAh pack
    steps = 10
    for i in range(steps + 1):
        frac = i / steps
        ui_pct = 30.0 + 50.0 * frac
        raw_pct = ui_pct * 0.906
        # Total ~1236.7 mAh over 30 minutes (2473.4 mA average)
        tr.update(BatteryReading(
            timestamp=t0 + i * 180.0,
            percent=ui_pct,
            raw_percent=raw_pct,
            status="Charging",
            plugged=True,
            current_ma=2473.4,
            charge_full_design_mah=2730.0,
        ))
    # Unplug at 80% UI
    tr.update(BatteryReading(
        timestamp=t0 + steps * 180.0 + 10.0,
        percent=80.0,
        raw_percent=80.0 * 0.906,
        status="Discharging",
        plugged=False,
        current_ma=-400.0,
        charge_full_design_mah=2730.0,
    ))

    sessions = st.sessions(limit=5)
    assert len(sessions) == 1
    assert sessions[0].start_percent == pytest.approx(30.0)
    assert sessions[0].end_percent == pytest.approx(80.0)

    summary = summarize(st, design_mah=2730.0)
    assert summary.sessions_used == 1
    assert summary.estimated_mah == pytest.approx(2730.0, rel=0.02)
    assert summary.health_percent == pytest.approx(100.0, rel=0.02)
    st.close()


def test_stats_empty_dropdown_and_vr_popup_alignment(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("FBATS_SIMULATE", "1")
    from fbats.vr_overlay import QtOverlayHost

    host = QtOverlayHost(auto_start_about=False)
    empty_st = Storage(tmp_path / "empty_stats.db")
    try:
        host.win.stats.storage = empty_st
        host.win.stats.refresh_sessions()
        host.win.tabs.setCurrentWidget(host.win.stats)
        host.app.processEvents()

        # With 0 sessions, dropdown is disabled with clear placeholder while 1h-24h presets still work
        assert not host.win.stats.selector.isEnabled()
        assert "no sessions yet" in host.win.stats.selector.currentText()
        host.win.stats.select_time_range(3)
        assert "3h" in host.win.stats.selector.currentText()

        # Once a session exists, dropdown enables and aligns directly under the combo box in offscreen mode
        now = time.time()
        sid = empty_st.start_session(now - 1800, 40.0)
        empty_st.update_session(sid, end_ts=now - 600, end_percent=80.0, charged_mah=1100.0)
        host.win.stats.refresh_sessions()
        assert host.win.stats.selector.isEnabled()

        combo = host.win.stats.selector
        cp = combo.mapTo(host.win, combo.rect().center())
        host.handle_pointer_events([
            ("move", float(cp.x()), float(cp.y())),
            ("down", float(cp.x()), float(cp.y())),
            ("up", float(cp.x()), float(cp.y())),
        ])
        popup = host.app.activePopupWidget()
        assert popup is not None and popup.isVisible()
        cb_pos = host.win.mapFromGlobal(combo.mapToGlobal(combo.rect().bottomLeft()))
        pop_pos = host.win.mapFromGlobal(popup.mapToGlobal(popup.rect().topLeft()))
        assert abs(pop_pos.x() - cb_pos.x()) <= 2
        assert abs(pop_pos.y() - cb_pos.y()) <= 2
        popup.close()
    finally:
        host.cleanup()
        empty_st.close()




