"""Battery readings via the Linux power_supply sysfs interface (/sys/class/power_supply).

On the Steam Frame (Snapdragon 8 Gen 3, Arch-based SteamOS), the Qualcomm kernel
exposes the battery as a ``power_supply`` of type ``Battery``. Units follow the
Linux kernel ABI:

* ``current_now``  -> µA     * ``voltage_now`` -> µV
* ``charge_*``     -> µAh    * ``energy_*``    -> µWh
* ``temp``         -> 0.1 °C * ``capacity``    -> %

Not every driver exposes every attribute, so optional fields may be ``None``.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_SYSFS_ROOT = "/sys/class/power_supply"

PLUGGED_STATES = {"Charging", "Full", "Not charging"}


@dataclass
class BatteryReading:
    timestamp: float
    percent: float
    status: str  # Charging | Discharging | Full | Not charging | Unknown
    plugged: bool
    current_ma: float | None = None  # positive = charging, negative = discharging
    voltage_v: float | None = None
    power_w: float | None = None
    temp_c: float | None = None
    charge_now_mah: float | None = None
    charge_full_mah: float | None = None
    charge_full_design_mah: float | None = None
    cycle_count: int | None = None
    raw_percent: float | None = None  # unscaled kernel fuel-gauge % (before SteamVR UI rescaling)

    @property
    def charging(self) -> bool:
        return self.status == "Charging"

    @property
    def kernel_health_percent(self) -> float | None:
        if self.charge_full_mah and self.charge_full_design_mah:
            return 100.0 * self.charge_full_mah / self.charge_full_design_mah
        return None

    def to_dict(self) -> dict:
        return asdict(self)


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, ValueError):
        return None


def _read_int(path: Path) -> int | None:
    raw = _read(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


class SysfsBattery:
    """Reads the first system battery (or a named one) from sysfs."""

    def __init__(self, root: str | None = None, name: str | None = None):
        self.root = Path(root or os.environ.get("FBATS_SYSFS_ROOT", DEFAULT_SYSFS_ROOT))
        self.path = self._find_battery(name)

    def _find_battery(self, name: str | None) -> Path:
        if name:
            path = self.root / name
            if not path.exists():
                raise FileNotFoundError(f"Battery '{name}' not found under {self.root}")
            return path
        if self.root.exists():
            for entry in sorted(self.root.iterdir()):
                if _read(entry / "type") == "Battery" and _read(entry / "scope") != "Device":
                    return entry
        raise FileNotFoundError(f"No battery found under {self.root}")

    @property
    def name(self) -> str:
        return self.path.name

    def _external_power_online(self) -> bool:
        for entry in self.root.iterdir():
            if entry == self.path:
                continue
            ptype = _read(entry / "type")
            if ptype in {"Mains", "USB", "USB_PD", "USB_C", "Wireless"} or "charger" in entry.name.lower():
                if _read_int(entry / "online") == 1:
                    return True
        return False

    def read(self) -> BatteryReading:
        p = self.path
        status = _read(p / "status") or "Unknown"
        percent: float | None = _read_int(p / "capacity")
        voltage_uv = _read_int(p / "voltage_now")
        current_ua = _read_int(p / "current_now")
        power_uw = _read_int(p / "power_now")
        temp = _read_int(p / "temp")

        voltage_v = voltage_uv / 1e6 if voltage_uv is not None else None

        charge_now = _read_int(p / "charge_now")
        charge_full = _read_int(p / "charge_full")
        charge_design = _read_int(p / "charge_full_design")
        if charge_full is None and voltage_v:
            # Some drivers only expose energy_* (µWh) -> convert to µAh.
            for attr in ("energy_now", "energy_full", "energy_full_design"):
                val = _read_int(p / attr)
                if val is not None:
                    conv = val / voltage_v
                    if attr == "energy_now":
                        charge_now = int(conv)
                    elif attr == "energy_full":
                        charge_full = int(conv)
                    else:
                        charge_design = int(conv)

        if percent is None and charge_now and charge_full:
            percent = round(100 * charge_now / charge_full)
        raw_percent = float(percent) if percent is not None else None

        # On Steam Frame in VR Mode, prefer SteamVR's reported HMD battery percentage
        # when available so the UI matches SteamOS's calibrated HUD indicator.
        if self.root == Path(DEFAULT_SYSFS_ROOT):
            from . import openvr_bridge

            vr_hmd = openvr_bridge.read_vr_batteries().get("hmd")
            if vr_hmd is not None and 1.0 <= vr_hmd <= 100.0:
                percent = vr_hmd

        current_ma = None
        if current_ua is not None:
            # Sign convention varies across drivers -> normalize by status.
            current_ma = abs(current_ua) / 1000.0
            if status == "Discharging":
                current_ma = -current_ma
            elif status != "Charging" and current_ua < 0:
                current_ma = -current_ma

        power_w = None
        if power_uw is not None:
            discharging = status == "Discharging" or (current_ma is not None and current_ma < 0)
            power_w = abs(power_uw) / 1e6 * (-1 if discharging else 1)
            if current_ma is None and voltage_v:
                current_ma = power_w / voltage_v * 1000.0
        elif current_ma is not None and voltage_v is not None:
            power_w = current_ma / 1000.0 * voltage_v

        plugged = status in PLUGGED_STATES
        if not plugged:
            try:
                plugged = self._external_power_online()
            except OSError:
                pass

        return BatteryReading(
            timestamp=time.time(),
            percent=float(percent if percent is not None else 0),
            status=status,
            plugged=plugged,
            current_ma=current_ma,
            voltage_v=voltage_v,
            power_w=power_w,
            temp_c=temp / 10.0 if temp is not None else None,
            charge_now_mah=charge_now / 1000.0 if charge_now is not None else None,
            charge_full_mah=charge_full / 1000.0 if charge_full is not None else None,
            charge_full_design_mah=charge_design / 1000.0 if charge_design is not None else None,
            cycle_count=_read_int(p / "cycle_count"),
            raw_percent=raw_percent,
        )


class SimulatedBattery:
    """Simulated battery for development/demo without real hardware.

    Charges along a realistic CC/CV curve (current tapers above ~80%) and then
    discharges. ``speed`` accelerates simulated time.
    """

    name = "simulated"

    def __init__(self, design_mah: float = 5000.0, start_percent: float = 35.0, speed: float = 60.0):
        self.design_mah = design_mah
        self.full_mah = design_mah * 0.93
        self.charge_mah = self.full_mah * start_percent / 100
        self.speed = speed
        self.plugged = True
        self.inhibited = False
        self._last = time.time()

    def set_plugged(self, plugged: bool) -> None:
        self.plugged = plugged

    def read(self) -> BatteryReading:
        now = time.time()
        dt_h = (now - self._last) * self.speed / 3600.0
        self._last = now
        pct = 100 * self.charge_mah / self.full_mah

        if self.plugged and not self.inhibited and pct < 100:
            # Constant current up to 80%, then exponential taper (CV phase)
            current = 4500.0 if pct < 80 else 4500.0 * math.exp(-(pct - 80) / 7)
            current = max(current, 150.0)
            status = "Charging"
        elif self.plugged:
            current = 0.0
            status = "Full" if pct >= 99.5 else "Not charging"
        else:
            current = -1800.0
            status = "Discharging"

        self.charge_mah = min(self.full_mah, max(0.0, self.charge_mah + current * dt_h))
        pct = 100 * self.charge_mah / self.full_mah
        if pct <= 5:
            self.plugged = True
        voltage = 3.4 + 0.0085 * pct + (0.05 if current > 0 else 0)
        return BatteryReading(
            timestamp=now,
            percent=round(pct, 1),
            status=status,
            plugged=self.plugged,
            current_ma=current,
            voltage_v=voltage,
            power_w=current / 1000 * voltage,
            temp_c=30 + (6 if current > 2000 else 2),
            charge_now_mah=self.charge_mah,
            charge_full_mah=self.full_mah,
            charge_full_design_mah=self.design_mah,
            cycle_count=42,
        )


def open_battery(simulate: bool | None = None):
    if simulate is None:
        simulate = os.environ.get("FBATS_SIMULATE") == "1"
    if simulate:
        return SimulatedBattery()
    return SysfsBattery()
