"""Render UI screenshots with simulated battery data (for README/docs).

    QT_QPA_PLATFORM=offscreen python scripts/screenshots.py docs/
"""

import os
import sys
import tempfile
import time as _time
from pathlib import Path

out = Path(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "docs")
out.mkdir(parents=True, exist_ok=True)
tmp = tempfile.mkdtemp()
for v in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ[v] = os.path.join(tmp, v)
os.environ["FBATS_SIMULATE"] = "1"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from fbats import config  # noqa: E402
from fbats.battery import BatteryReading  # noqa: E402
from fbats.daemon import Daemon  # noqa: E402
from fbats.ui.app import MainWindow  # noqa: E402
from fbats.ui.widgets import STYLESHEET  # noqa: E402
from fbats.updater import fetch_avatar  # noqa: E402

# Pre-fetch GitHub avatar and mark a recent update check for a realistic About tab screenshot
fetch_avatar()
cfg = config.load()
cfg.update_last_check = _time.time()
config.save(cfg)

d = Daemon()
bat = d.battery
bat.speed = 1.0
bat.charge_mah = bat.full_mah * 0.18
d.settings.charge_limit_enabled = False  # one full charge to 100% for a complete CC/CV curve
fake_now = _time.time() - 362 * 60


def run(minutes: int, plugged: bool) -> None:
    global fake_now
    bat.set_plugged(plugged)
    for _ in range(minutes):
        fake_now += 60
        bat._last = fake_now - 60
        real = _time.time
        _time.time = lambda t=fake_now: t
        try:
            d.step()
        finally:
            _time.time = real


run(150, True)   # Charge session 18% -> 100%
run(120, False)  # Discharge
d.settings.charge_limit_enabled = True
run(90, True)    # Charge session with 80% limit
run(1, False)
# Current real-time state: plugged in, 80% limit reached and paused
bat.charge_mah = bat.full_mah * 0.80
bat.set_plugged(True)
bat._last = _time.time()
d.step()  # hits 80% and inhibits charging
bat._last = _time.time()
d.step()  # reads paused state (0 W)
d.storage.close()

app = QApplication([])
app.setStyleSheet(STYLESHEET)
win = MainWindow(auto_start_about=False)
win.resize(1280, 860)
win.show()
for i, name in enumerate(["overview", "settings", "stats", "about"]):
    win.tabs.setCurrentIndex(i)
    if name == "stats":
        win.stats.refresh_sessions()
        win.stats.selector.setCurrentIndex(3)  # full 20% -> 100% CC/CV curve
    app.processEvents()
    win.grab().save(str(out / f"screenshot-{name}.png"))

if "--extra" in sys.argv:
    # 80% limited charge session
    win.tabs.setCurrentIndex(2)
    win.stats.selector.setCurrentIndex(2)
    app.processEvents()
    win.grab().save(str(out / "screenshot-stats-limited.png"))

    # 24-hour view (charge + discharge + limit)
    win.stats.selector.setCurrentIndex(0)
    app.processEvents()
    win.grab().save(str(out / "screenshot-stats-24h.png"))

    # Overview at low battery (18%, discharging, warm)
    win.tabs.setCurrentIndex(0)
    low_r = BatteryReading(
        timestamp=_time.time(),
        percent=18.0,
        status="Discharging",
        plugged=False,
        current_ma=-2450.0,
        voltage_v=3.54,
        power_w=-8.7,
        temp_c=41.5,
        charge_now_mah=837.0,
        charge_full_mah=4650.0,
        charge_full_design_mah=5000.0,
        cycle_count=42,
    )
    win.overview.update_view(
        low_r,
        {"charge_control_method": "threshold", "charge_limited": False},
        win.settings,
    )
    app.processEvents()
    win.grab().save(str(out / "screenshot-overview-low.png"))

win.close()
app.processEvents()
print("Screenshots saved to", out)
