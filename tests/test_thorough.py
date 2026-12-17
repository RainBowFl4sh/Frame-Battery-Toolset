"""Gründliche Integrations-, Edge-Case-, CLI- und Kanal-Tests."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import types
import wave
from unittest.mock import MagicMock

from conftest import make_sysfs

from fbats import cli, config, notify
from fbats.analysis import analyze
from fbats.battery import BatteryReading, SysfsBattery
from fbats.charge_control import SysfsChargeController
from fbats.daemon import Daemon
from fbats.health import SessionTracker
from fbats.notify import Kind, Message, Notifier
from fbats.storage import Storage


def _r(pct, plugged=True, status=None, current=2500.0, ts=0.0, power=None):
    status = status or ("Charging" if plugged else "Discharging")
    return BatteryReading(
        timestamp=ts,
        percent=pct,
        status=status,
        plugged=plugged,
        current_ma=current if plugged else -abs(current),
        voltage_v=4.0,
        power_w=power if power is not None else (current if plugged else -abs(current)) / 1000 * 4.0,
    )


# --- battery edge cases -----------------------------------------------------
def test_sysfs_ignores_device_scope_and_picks_system_battery(sysfs):
    make_sysfs(sysfs, {"scope": "Device", "capacity": 99}, name="00-controller")
    make_sysfs(sysfs, {"scope": "System", "capacity": 42, "status": "Discharging"}, name="battery")
    bat = SysfsBattery()
    assert bat.name == "battery"
    assert bat.read().percent == 42


def test_sysfs_power_now_without_current_now_discharging(sysfs):
    make_sysfs(sysfs, {
        "status": "Discharging",
        "capacity": 65,
        "power_now": 12000000,  # 12 W positiv gemeldet, muss beim Entladen negativ sein
        "voltage_now": 4000000,
    })
    r = SysfsBattery().read()
    assert r.power_w == -12.0
    assert abs(r.current_ma - (-3000.0)) < 1e-6


def test_sysfs_capacity_fallback_from_charge(sysfs):
    make_sysfs(sysfs, {"status": "Charging", "charge_now": 3000000, "charge_full": 4000000})
    assert SysfsBattery().read().percent == 75.0


# --- charge_control edge cases ----------------------------------------------
def test_threshold_write_order_raising_and_lowering(sysfs, monkeypatch):
    bat = make_sysfs(sysfs, {"charge_control_start_threshold": 0, "charge_control_end_threshold": 100})
    c = SysfsChargeController(bat)
    writes: list[tuple[str, str]] = []
    orig_write = c._write

    def spy(attr: str, value: str) -> bool:
        writes.append((attr, value))
        return orig_write(attr, value)

    monkeypatch.setattr(c, "_write", spy)

    # Senken: 100 -> 70: erst start=65, dann end=70
    c.apply(50, True, 70, 5)
    assert writes == [("charge_control_start_threshold", "65"), ("charge_control_end_threshold", "70")]

    # Erhöhen: 70 -> 85: erst end=85, dann start=80 (verhindert EINVAL im Kernel)
    writes.clear()
    c.apply(50, True, 85, 5)
    assert writes == [("charge_control_end_threshold", "85"), ("charge_control_start_threshold", "80")]

    # Release: erst end=100, dann start=0
    writes.clear()
    c.release()
    assert writes == [("charge_control_end_threshold", "100"), ("charge_control_start_threshold", "0")]


def test_qualcomm_charging_enabled(sysfs):
    bat = make_sysfs(sysfs, {"charging_enabled": 1})
    c = SysfsChargeController(bat)
    assert c.method == "charging_enabled"
    assert c.apply(80, True, 80, 5) is True
    assert (bat / "charging_enabled").read_text() == "0"
    c.release()
    assert (bat / "charging_enabled").read_text() == "1"


def test_readonly_charge_control_falls_back_to_none(sysfs):
    bat = make_sysfs(sysfs, {"charge_behaviour": "auto"})
    (bat / "charge_behaviour").chmod(0o444)
    try:
        assert SysfsChargeController(bat).method == "none"
    finally:
        (bat / "charge_behaviour").chmod(0o644)


# --- config robustness ------------------------------------------------------
def test_config_handles_corrupt_and_non_dict_json(tmp_path):
    for content in ("{kaputt", "[]", '"text"', "null", "123"):
        p = tmp_path / "bad.json"
        p.write_text(content)
        s = config.load(p)
        assert s.charge_limit_percent == 80
        assert s.notify_low_percent == 20


# --- health edge cases ------------------------------------------------------
def test_capacity_estimate_with_limit_hysteresis_topup():
    st = Storage(":memory:")
    tr = SessionTracker(st)
    # 5000 mAh Akku: lädt 20 % -> 80 % (60 % = 3000 mAh) bei 3000 mA in 60 min
    t = 0.0
    for i in range(61):
        tr.update(_r(20.0 + i, current=3000.0, ts=t))
        t += 60.0
    # Am Kabel bei 80 % pausiert, entlädt leicht auf 75 % (kein Ladestrom)
    for pct in (79.0, 78.0, 77.0, 76.0, 75.0):
        tr.update(_r(pct, plugged=True, status="Not charging", current=0.0, ts=t), limited=True)
        t += 60.0
    # Lädt nach: 75 % -> 80 % (5 % = 250 mAh) bei 3000 mA in 5 min
    for i in range(1, 6):
        tr.update(_r(75.0 + i, current=3000.0, ts=t))
        t += 60.0
    # Abstecken
    tr.update(_r(80.0, plugged=False, current=0.0, ts=t))
    sess = st.sessions()[0]
    assert sess.limited is True
    assert abs(sess.charged_mah - 3250.0) < 30.0
    assert abs(sess.est_capacity_mah - 5000.0) < 60.0


def test_session_ignores_large_standby_gap():
    st = Storage(":memory:")
    tr = SessionTracker(st)
    tr.update(_r(30.0, current=2000.0, ts=0.0))
    # 2 Stunden Lücke (> MAX_GAP_S = 300s) -> darf keine 4000 mAh fantasieren
    tr.update(_r(31.0, current=2000.0, ts=7200.0))
    tr.update(_r(31.0, plugged=False, ts=7260.0))
    assert st.sessions()[0].charged_mah == 0.0


def test_session_resumes_after_daemon_restart():
    st = Storage(":memory:")
    tr1 = SessionTracker(st)
    for i in range(31):
        tr1.update(_r(20.0 + i, current=3000.0, ts=i * 60.0))
    sid = tr1.session_id
    # Neuer SessionTracker (simuliert Daemon-Neustart)
    tr2 = SessionTracker(st)
    assert tr2.session_id == sid
    for i in range(31, 61):
        tr2.update(_r(20.0 + i, current=3000.0, ts=i * 60.0))
    tr2.update(_r(80.0, plugged=False, ts=3700.0))
    sess = st.get_session(sid)
    assert sess.end_ts is not None
    assert sess.est_capacity_mah is not None
    assert abs(sess.est_capacity_mah - 5000.0) < 200.0


# --- storage prune ----------------------------------------------------------
def test_storage_prune_removes_only_old_samples():
    st = Storage(":memory:")
    now = time.time()
    st.add_sample(_r(40.0, ts=now - 100 * 86400), None)
    st.add_sample(_r(50.0, ts=now - 10), None)
    st.prune(keep_days=90)
    rows = st.samples_since(0)
    assert len(rows) == 1
    assert rows[0]["percent"] == 50.0


# --- notify channels --------------------------------------------------------
def test_wav_synthesis_all_kinds():
    for kind in Kind:
        path = notify.tone_file(kind)
        assert path.exists()
        with wave.open(str(path), "rb") as w:
            assert w.getnchannels() == 2
            assert w.getsampwidth() == 2
            assert w.getframerate() == 48000
            frames = w.readframes(w.getnframes())
            assert w.getnframes() > 10000
            assert any(b != 0 for b in frames)


def test_send_desktop_checks_exit_code(monkeypatch):
    monkeypatch.setattr(notify.shutil, "which", lambda cmd: "/usr/bin/notify-send" if cmd == "notify-send" else None)

    monkeypatch.setattr(notify.subprocess, "run", lambda *a, **kw: types.SimpleNamespace(returncode=0))
    assert notify.send_desktop(Message(Kind.FULL, "Voll", "Trennen")) is True

    monkeypatch.setattr(notify.subprocess, "run", lambda *a, **kw: types.SimpleNamespace(returncode=1))
    assert notify.send_desktop(Message(Kind.FULL, "Voll", "Trennen")) is False


def test_play_sound_player_fallback(monkeypatch):
    launched = []

    def fake_popen(cmd, **_kw):
        launched.append(cmd)
        return MagicMock()

    monkeypatch.setattr(notify.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(notify.shutil, "which", lambda c: "/usr/bin/pw-play" if c == "pw-play" else None)
    assert notify.play_sound(Kind.LOW, 0.65) is True
    assert launched[-1][:3] == ["pw-play", "--volume", "0.65"]

    monkeypatch.setattr(notify.shutil, "which", lambda _c: None)
    assert notify.play_sound(Kind.LOW, 0.65) is False


def test_vibrate_with_mocked_controller(monkeypatch):
    dev = MagicMock()
    dev.name = "Steam Frame Controller"
    dev.upload_effect.return_value = 7
    monkeypatch.setattr(notify, "find_rumble_devices", lambda: [dev])
    monkeypatch.setattr(notify.time, "sleep", lambda _s: None)

    threads = []
    orig_thread = notify.threading.Thread

    def capture_thread(*args, **kwargs):
        t = orig_thread(*args, **kwargs)
        threads.append(t)
        return t

    monkeypatch.setattr(notify.threading, "Thread", capture_thread)
    assert notify.vibrate(Kind.TEST, strength=0.8) is True
    for t in threads:
        t.join(timeout=2)
    assert dev.upload_effect.call_count == len(notify.PATTERNS[Kind.TEST])
    assert dev.erase_effect.call_count == len(notify.PATTERNS[Kind.TEST])
    dev.close.assert_called_once()


def test_notifier_channel_switch_combinations(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(notify, "play_sound", lambda *_a: calls.append("sound") or True)
    monkeypatch.setattr(notify, "send_desktop", lambda *_a: calls.append("desktop") or True)
    monkeypatch.setattr(notify, "vibrate", lambda *_a: calls.append("haptics") or True)

    msg = Message(Kind.FULL, "Akku bei 80 %", "Trennen")
    for sound in (False, True):
        for desktop in (False, True):
            for haptics in (False, True):
                calls.clear()
                s = config.Settings(channels=config.Channels(sound=sound, desktop=desktop, haptics=haptics))
                res = Notifier(s).send(msg)
                expected = [k for k, on in (("sound", sound), ("desktop", desktop), ("haptics", haptics)) if on]
                assert set(calls) == set(expected) and len(calls) == len(expected)
                assert set(res.keys()) == set(expected)


# --- daemon end-to-end ------------------------------------------------------
def test_daemon_end_to_end_limit_alerts_and_live_reload(sysfs, monkeypatch):
    bat = make_sysfs(sysfs, {
        "status": "Charging",
        "capacity": 50,
        "current_now": 3000000,
        "voltage_now": 4000000,
        "charge_full_design": 5000000,
        "charge_behaviour": "auto",
    })
    sent: list[Message] = []
    d = Daemon(simulate=False)
    monkeypatch.setattr(d.notifier, "send", lambda msg, *_a, **_kw: sent.append(msg) or {})

    # 1) Normal laden bei 50 %
    d.step()
    assert (bat / "charge_behaviour").read_text().strip() == "auto"
    assert sent == []
    st = json.loads((config.data_dir() / "status.json").read_text())
    assert st["charge_control_method"] == "behaviour"
    assert st["charge_limited"] is False

    # 2) 80 % erreicht -> Laden gestoppt + LIMIT-Benachrichtigung
    (bat / "capacity").write_text("80\n")
    d.step()
    assert (bat / "charge_behaviour").read_text().strip() == "inhibit-charge"
    assert [m.kind for m in sent] == [Kind.LIMIT]
    st = json.loads((config.data_dir() / "status.json").read_text())
    assert st["charge_limited"] is True

    # 3) Live-Config-Reload: Nutzer schaltet Ladelimit aus -> Laden sofort freigegeben
    cfg = config.load()
    cfg.charge_limit_enabled = False
    config.save(cfg)
    # mtime sicher ändern (Dateisystem-Auflösung)
    p = config.config_path()
    os.utime(p, (time.time() + 2, time.time() + 2))
    d.step()
    assert (bat / "charge_behaviour").read_text().strip() == "auto"

    # 4) Abstecken & auf 20 % entladen -> LOW-Warnung
    (bat / "status").write_text("Discharging\n")
    (bat / "capacity").write_text("20\n")
    d.step()
    assert [m.kind for m in sent] == [Kind.LIMIT, Kind.LOW]
    assert sent[-1].urgent is True
    d.storage.close()


# --- analysis edge cases ----------------------------------------------------
def test_analysis_empty_and_single_sample():
    assert analyze([]).points == []
    one = analyze([{"ts": 100.0, "percent": 50.0, "power_w": 10.0, "current_ma": 2500.0}])
    assert len(one.points) == 1
    assert one.duration_min == 0.0
    assert one.slowdown_percent is None


# --- CLI end-to-end ---------------------------------------------------------
def test_cli_status_and_missing_battery(sysfs, capsys):
    # Empty sysfs -> clean exit code 1 without traceback
    assert cli.main(["status"]) == 1
    assert "Error" in capsys.readouterr().err

    # Simulation -> valid JSON with current version
    from fbats import __version__

    assert cli.main(["--simulate", "status"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["version"] == __version__
    assert data["battery"] == "simulated"
    assert data["settings"]["charge_limit_percent"] == 80


def test_daemon_subprocess_releases_inhibit_on_sigterm(sysfs):
    bat = make_sysfs(sysfs, {
        "status": "Charging",
        "capacity": 85,
        "current_now": 2000000,
        "voltage_now": 4000000,
        "charge_behaviour": "auto",
    })
    env = os.environ.copy()
    env["FBATS_SYSFS_ROOT"] = str(sysfs)
    proc = subprocess.Popen(
        [sys.executable, "-m", "fbats", "daemon"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            if (bat / "charge_behaviour").read_text().strip() == "inhibit-charge":
                break
            time.sleep(0.05)
        assert (bat / "charge_behaviour").read_text().strip() == "inhibit-charge"
    finally:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=5)
    # Software charge-inhibit must be released on clean shutdown
    assert proc.returncode == 0
    assert (bat / "charge_behaviour").read_text().strip() == "auto"


# --- updater & changelog ----------------------------------------------------
def test_version_comparison_with_alpha_beta_and_final():
    from fbats.updater import compare_versions

    assert compare_versions("1.0a", "1.0a") == 0
    assert compare_versions("v1.0a", "1.0a") == 0
    assert compare_versions("1.0a", "1.0b") < 0
    assert compare_versions("1.0b", "1.0rc1") < 0
    assert compare_versions("1.0rc1", "1.0") < 0
    assert compare_versions("1.0a", "1.0") < 0
    assert compare_versions("1.0", "1.0.1") < 0
    assert compare_versions("1.1", "1.0.9") > 0


def test_update_check_schedule():
    from fbats.updater import is_check_due

    now = 2_000_000.0
    assert is_check_due(config.Settings(update_check=False), False, now) is False
    assert is_check_due(config.Settings(update_frequency="every_start"), False, now) is True
    assert is_check_due(config.Settings(update_frequency="every_start"), True, now) is False
    assert is_check_due(config.Settings(update_frequency="daily", update_last_check=now - 100), True, now) is False
    assert is_check_due(config.Settings(update_frequency="daily", update_last_check=now - 90000), True, now) is True
    # Clock jumped backwards -> due again
    assert is_check_due(config.Settings(update_frequency="monthly", update_last_check=now + 500), True, now) is True


def test_check_latest_api_and_atom_fallback(monkeypatch):
    import urllib.error

    from fbats import updater

    # 1) Normal API response with .whl asset
    payload = json.dumps({
        "tag_name": "v1.0",
        "html_url": "https://github.com/RainBowFl4sh/Frame-Battery-Toolset/releases/tag/v1.0",
        "assets": [
            {"name": "fbats-1.0-py3-none-any.whl", "browser_download_url": "https://example.com/pkg.whl"},
            {"name": "fbats-1.0-py3-none-any.whl.sha256", "browser_download_url": "https://example.com/pkg.sha256"},
        ],
    }).encode()
    monkeypatch.setattr(updater, "_http_get", lambda url, **_kw: payload)
    rel, err = updater.check_latest()
    assert err is None and rel is not None
    assert rel.version == "1.0"
    assert rel.asset_name.endswith(".whl")
    assert rel.checksum_url.endswith(".sha256")

    # 2) HTTP 403 rate limit -> falls back to releases.atom
    atom_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>1.1</title>
        <link href="https://github.com/RainBowFl4sh/Frame-Battery-Toolset/releases/tag/v1.1"/>
      </entry>
    </feed>"""

    def fake_get(url, **_kw):
        if "api.github.com" in url:
            raise urllib.error.HTTPError(url, 403, "rate limited", {}, None)
        return atom_xml

    monkeypatch.setattr(updater, "_http_get", fake_get)
    rel, err = updater.check_latest()
    assert err is None and rel is not None
    assert rel.version == "1.1"

    # 3) HTTP 404 -> friendly message
    def raise_404(url, **_kw):
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)

    monkeypatch.setattr(updater, "_http_get", raise_404)
    rel, err = updater.check_latest()
    assert rel is None and err == "no release published yet"


def test_changelog_formatting_marks_installed_version():
    from fbats import __version__
    from fbats.updater import load_changelog_text

    text = load_changelog_text(__version__)
    assert f"Version {__version__}  (installed)" in text
    assert "New:" in text
    assert "• " in text


# --- Steam shortcut & uninstall & monitoring pause --------------------------
def test_steam_shortcuts_vdf_add_update_and_remove(tmp_path):
    from fbats.steam_shortcut import add_to_steam, dump_shortcuts_vdf, parse_shortcuts_vdf, remove_from_steam

    steam_root = tmp_path / "Steam"
    cfg = steam_root / "userdata/12345678/config"
    cfg.mkdir(parents=True)
    vdf = cfg / "shortcuts.vdf"

    # Seed an existing Non-Steam game to ensure we never clobber user entries
    existing = [{"appid": -12345, "AppName": "Firefox", "Exe": "/usr/bin/firefox", "tags": {"0": "Web"}}]
    vdf.write_bytes(dump_shortcuts_vdf(existing))

    updated = add_to_steam("/home/deck/.local/bin/fbats", icon="/tmp/fbats.png", steam_root=steam_root)
    assert updated == [vdf]
    assert (cfg / "shortcuts.vdf.fbats.bak").is_file()
    entries = parse_shortcuts_vdf(vdf.read_bytes())
    assert [e["AppName"] for e in entries] == ["Firefox", "Frame Battery Toolset"]
    assert entries[1]["icon"] == "/tmp/fbats.png"
    assert entries[1]["LaunchOptions"] == "ui"

    # Re-adding updates in-place instead of creating a duplicate
    add_to_steam("/usr/bin/fbats", icon="/usr/share/icons/fbats.png", steam_root=steam_root)
    entries2 = parse_shortcuts_vdf(vdf.read_bytes())
    assert len(entries2) == 2
    assert entries2[1]["Exe"] == "/usr/bin/fbats"

    # Removing deletes only FBaTs and preserves Firefox
    removed = remove_from_steam(steam_root=steam_root)
    assert removed == [vdf]
    entries3 = parse_shortcuts_vdf(vdf.read_bytes())
    assert [e["AppName"] for e in entries3] == ["Firefox"]


def test_daemon_pauses_when_monitoring_disabled(sysfs, monkeypatch):
    bat = make_sysfs(sysfs, {
        "status": "Charging",
        "capacity": 85,
        "current_now": 2500000,
        "voltage_now": 4000000,
        "charge_behaviour": "auto",
    })
    sent: list[Message] = []
    d = Daemon(simulate=False)
    monkeypatch.setattr(d.notifier, "send", lambda msg, *_a, **_kw: sent.append(msg) or {})

    d.step()
    assert (bat / "charge_behaviour").read_text().strip() == "inhibit-charge"
    assert len(sent) == 1

    # Turn off background monitoring -> releases inhibit and stops alerts
    cfg = config.load()
    cfg.monitoring_enabled = False
    config.save(cfg)
    p = config.config_path()
    os.utime(p, (time.time() + 2, time.time() + 2))
    d.step()
    assert (bat / "charge_behaviour").read_text().strip() == "auto"
    st = json.loads((config.data_dir() / "status.json").read_text())
    assert st["monitoring_enabled"] is False
    d.storage.close()


def test_cli_uninstall_cleans_user_files_and_steam_shortcut(tmp_path, monkeypatch, capsys):
    from fbats import service
    from fbats.steam_shortcut import add_to_steam, parse_shortcuts_vdf

    fake_home = tmp_path / "home"
    steam_root = fake_home / ".local/share/Steam"
    (steam_root / "userdata/9999/config").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("FBATS_STEAM_ROOT", str(steam_root))
    monkeypatch.setattr(service, "_systemctl", lambda *_a: None)

    bin_link = fake_home / ".local/bin/fbats"
    bin_link.parent.mkdir(parents=True)
    bin_link.write_text("#!/bin/sh\n")
    add_to_steam(str(bin_link), steam_root=steam_root)

    assert cli.main(["uninstall"]) == 0
    assert not bin_link.exists()
    vdf = steam_root / "userdata/9999/config/shortcuts.vdf"
    assert parse_shortcuts_vdf(vdf.read_bytes()) == []
    assert "Uninstalled Frame Battery Toolset" in capsys.readouterr().out


