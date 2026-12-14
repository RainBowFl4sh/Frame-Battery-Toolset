from conftest import make_sysfs

from fbats import config
from fbats.analysis import analyze
from fbats.battery import BatteryReading, SysfsBattery
from fbats.charge_control import SysfsChargeController
from fbats.daemon import AlertLogic
from fbats.health import SessionTracker, estimated_wear_for_range, summarize, wear_factor
from fbats.notify import Kind
from fbats.storage import Storage


def reading(pct, plugged=True, status=None, current=3000.0, ts=0.0, power=None):
    status = status or ("Charging" if plugged else "Discharging")
    return BatteryReading(timestamp=ts, percent=pct, status=status, plugged=plugged,
                          current_ma=current if plugged else -abs(current), voltage_v=4.0,
                          power_w=power if power is not None else current / 1000 * 4.0)


# --- battery ---------------------------------------------------------------
def test_sysfs_reading_units(sysfs):
    make_sysfs(sysfs, {
        "status": "Charging", "capacity": 57, "current_now": -2500000, "voltage_now": 4100000,
        "temp": 315, "charge_full": 4600000, "charge_full_design": 5000000, "cycle_count": 12,
    })
    r = SysfsBattery().read()
    assert r.percent == 57
    assert r.current_ma == 2500  # Vorzeichen normalisiert
    assert abs(r.power_w - 10.25) < 1e-6
    assert r.temp_c == 31.5
    assert r.plugged and r.charging
    assert abs(r.kernel_health_percent - 92.0) < 1e-6


def test_sysfs_discharging_and_energy_fallback(sysfs):
    make_sysfs(sysfs, {
        "status": "Discharging", "capacity": 40, "current_now": 1000000, "voltage_now": 4000000,
        "energy_full": 18400000, "energy_full_design": 20000000,
    })
    r = SysfsBattery().read()
    assert r.current_ma == -1000
    assert not r.plugged
    assert abs(r.charge_full_design_mah - 5000) < 1


def test_plugged_via_external_supply(sysfs):
    make_sysfs(sysfs, {"status": "Discharging", "capacity": 50})
    make_sysfs(sysfs, {"type": "USB", "online": 1}, name="usb")
    assert SysfsBattery().read().plugged


# --- charge control ------------------------------------------------------------
def test_charge_behaviour_hysteresis(sysfs):
    bat = make_sysfs(sysfs, {"charge_behaviour": "auto"})
    c = SysfsChargeController(bat)
    assert c.method == "behaviour"
    assert c.apply(79, True, 80, 5) is False
    assert c.apply(80, True, 80, 5) is True
    assert (bat / "charge_behaviour").read_text() == "inhibit-charge"
    assert c.apply(77, True, 80, 5) is True  # innerhalb der Hysterese bleibt es gesperrt
    assert c.apply(75, True, 80, 5) is False
    assert (bat / "charge_behaviour").read_text() == "auto"
    c.apply(85, True, 80, 5)
    assert c.apply(85, False, 80, 5) is False  # abgesteckt -> freigeben


def test_threshold_method(sysfs):
    bat = make_sysfs(sysfs, {"charge_control_end_threshold": 100, "charge_control_start_threshold": 0})
    c = SysfsChargeController(bat)
    assert c.method == "threshold"
    c.apply(50, True, 80, 5)
    assert (bat / "charge_control_end_threshold").read_text() == "80"
    assert (bat / "charge_control_start_threshold").read_text() == "75"
    c.release()
    assert (bat / "charge_control_end_threshold").read_text() == "100"


def test_qualcomm_input_suspend(sysfs):
    bat = make_sysfs(sysfs, {"input_suspend": 0})
    c = SysfsChargeController(bat)
    assert c.method == "input_suspend"
    c.apply(81, True, 80, 5)
    assert (bat / "input_suspend").read_text() == "1"
    c.release()
    assert (bat / "input_suspend").read_text() == "0"


def test_no_charge_control(sysfs):
    bat = make_sysfs(sysfs, {"capacity": 50})
    assert SysfsChargeController(bat).method == "none"


# --- alerts --------------------------------------------------------------------
def test_full_alert_once_and_rearm():
    s = config.Settings()
    a = AlertLogic()
    assert a.evaluate(reading(70), s, False) == []
    msgs = a.evaluate(reading(80), s, False)
    assert [m.kind for m in msgs] == [Kind.FULL]
    assert a.evaluate(reading(81), s, False) == []  # nur einmal
    a.evaluate(reading(81, plugged=False), s, False)  # abgesteckt -> neu scharf
    assert [m.kind for m in a.evaluate(reading(80), s, False)] == [Kind.FULL]


def test_limit_alert_kind():
    s = config.Settings()
    msgs = AlertLogic().evaluate(reading(80, status="Not charging", current=0), s, True)
    assert msgs[0].kind == Kind.LIMIT


def test_full_alert_disabled():
    s = config.Settings(notify_full_enabled=False)
    assert AlertLogic().evaluate(reading(90), s, False) == []


def test_low_alert():
    s = config.Settings()
    a = AlertLogic()
    assert a.evaluate(reading(21, plugged=False), s, False) == []
    msgs = a.evaluate(reading(20, plugged=False), s, False)
    assert msgs[0].kind == Kind.LOW and msgs[0].urgent
    assert a.evaluate(reading(18, plugged=False), s, False) == []
    assert AlertLogic().evaluate(reading(10, plugged=False),
                                 config.Settings(notify_low_enabled=False), False) == []


def test_low_alert_not_while_charging():
    assert AlertLogic().evaluate(reading(15, plugged=True), config.Settings(), False) == []


# --- config --------------------------------------------------------------------
def test_config_roundtrip_and_validation():
    s = config.Settings(charge_limit_percent=10, notify_low_percent=90)
    s.channels.haptics = True
    config.save(s)
    loaded = config.load()
    assert loaded.charge_limit_percent == 50
    assert loaded.notify_low_percent == 50
    assert loaded.channels.haptics is True


def test_config_ignores_unknown_keys(tmp_path):
    p = tmp_path / "c.json"
    p.write_text('{"charge_limit_percent": 85, "foo": 1, "channels": {"sound": false, "bar": 2}}')
    s = config.load(p)
    assert s.charge_limit_percent == 85 and s.channels.sound is False


# --- health ---------------------------------------------------------------------
def test_wear_factor_monotonic():
    vals = [wear_factor(p) for p in range(0, 101, 5)]
    assert vals == sorted(vals)
    assert wear_factor(100) == 3.0
    # 20->80 % verursacht deutlich weniger Verschleiß pro mAh als 20->100 %
    assert estimated_wear_for_range(20, 80, 5000) / 0.6 < estimated_wear_for_range(20, 100, 5000) / 0.8


def test_session_capacity_estimate():
    st = Storage(":memory:")
    tr = SessionTracker(st)
    # 4600 mAh Akku, 2300 mA -> 50 %/h; 1 h laden von 20 % auf 70 %
    for i in range(61):
        tr.update(reading(20 + i * 50 / 60, current=2300.0, ts=i * 60.0))
    tr.update(reading(70, plugged=False, ts=3700.0))
    s = st.sessions()[0]
    assert s.end_ts is not None
    assert abs(s.charged_mah - 2300) < 1
    assert abs(s.est_capacity_mah - 4600) < 5
    h = summarize(st, 5000.0)
    assert abs(h.health_percent - 92) < 0.2
    assert abs(h.charge_cycles - 0.46) < 0.01


def test_short_session_not_used_for_estimate():
    st = Storage(":memory:")
    tr = SessionTracker(st)
    for i in range(10):
        tr.update(reading(50 + i, ts=i * 60.0))
    tr.update(reading(59, plugged=False, ts=700.0))
    assert st.sessions()[0].est_capacity_mah is None


# --- analysis ---------------------------------------------------------------------
def test_slowdown_detection():
    samples, pct = [], 20.0
    for i in range(120):
        power = 25.0 if pct < 80 else 25.0 * 0.4
        samples.append({"ts": i * 60.0, "percent": pct, "power_w": power, "current_ma": power * 250})
        pct = min(100.0, pct + (1.0 if pct < 80 else 0.3))
    res = analyze(samples)
    assert res.peak_power_w == 25.0
    assert 78 <= res.slowdown_percent <= 82
    assert "50–80%" in res.segment_minutes
