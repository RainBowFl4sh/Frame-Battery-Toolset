"""Charge limiting (e.g. automatically stop charging at 80%).

Depending on the kernel and PMIC driver, different sysfs knobs may be exposed.
This controller probes them in priority order:

1. ``charge_control_end_threshold`` – hardware charge threshold (best option,
   stays active even when the daemon is not running).
2. ``charge_behaviour`` (``auto`` / ``inhibit-charge``) – standard ABI since
   Linux 5.18; managed by the daemon with hysteresis.
3. Qualcomm-specific: ``input_suspend`` (1 = disable charging) or
   ``charging_enabled`` (0 = disable charging).

If none are present or writable, the unplug notification still works. Write
permissions are granted via the bundled udev rule (packaging/udev/90-fbats.rules).
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)


class ChargeController:
    method: str = "none"

    def supported(self) -> bool:
        return self.method != "none"

    def apply(self, percent: float, plugged: bool, limit: int, hysteresis: int) -> bool | None:
        """Apply charge limiting. Returns True if charging is currently inhibited."""
        return None

    def release(self) -> None:
        """Remove charge limit (allow normal charging up to 100%)."""

    def sync_after_resume(self) -> None:
        """Invalidate cached hardware state after system suspend/resume."""


def _writable(path: Path) -> bool:
    import os

    return path.exists() and os.access(path, os.W_OK)


_CONTROL_ATTRS: tuple[tuple[str, str], ...] = (
    ("charge_control_end_threshold", "threshold"),
    ("charge_behaviour", "behaviour"),
    ("charging_pause", "charging_pause"),
    ("input_suspend", "input_suspend"),
    ("charging_enable", "charging_enable"),
    ("charging_enabled", "charging_enabled"),
)


def _candidate_power_supplies(battery_path: Path) -> list[Path]:
    """Return battery_path first, then sibling power_supply nodes (chargers first)."""
    dirs = [battery_path]
    parent = battery_path.parent
    if parent.is_dir():
        siblings = [p for p in sorted(parent.iterdir()) if p != battery_path and p.is_dir()]
        siblings.sort(key=lambda p: (0 if "charger" in p.name.lower() else 1, p.name))
        dirs.extend(siblings)
    return dirs


class SysfsChargeController(ChargeController):
    def __init__(self, battery_path: Path):
        self.path = Path(battery_path)
        self.control_path = self.path
        self.inhibited = False
        self.method = "none"
        self._last_threshold: tuple[int, int] | None = None

        candidates = _candidate_power_supplies(self.path)
        unwritable: list[Path] = []
        for attr, method in _CONTROL_ATTRS:
            for d in candidates:
                target = d / attr
                if _writable(target):
                    self.control_path = d
                    self.method = method
                    break
                if target.exists():
                    unwritable.append(target)
            if self.method != "none":
                break

        if self.method == "none" and unwritable:
            log.warning(
                "Charge limiting attribute found (%s), but not writable – install/update the udev rule (see README).",
                unwritable[0],
            )
        hw_state = self._read_inhibit_state()
        if hw_state is not None:
            self.inhibited = hw_state
        log.info("Charge control method: %s (%s)", self.method, self.control_path.name)

    def _read(self, attr: str) -> str | None:
        try:
            return (self.control_path / attr).read_text().strip()
        except OSError:
            return None

    def _read_inhibit_state(self) -> bool | None:
        if self.method == "behaviour":
            val = self._read("charge_behaviour")
            return ("[inhibit-charge]" in val or val == "inhibit-charge") if val is not None else None
        if self.method == "charging_pause":
            val = self._read("charging_pause")
            return (val == "1") if val is not None else None
        if self.method == "input_suspend":
            val = self._read("input_suspend")
            return (val == "1") if val is not None else None
        if self.method == "charging_enable":
            val = self._read("charging_enable")
            return (val == "0") if val is not None else None
        if self.method == "charging_enabled":
            val = self._read("charging_enabled")
            return (val == "0") if val is not None else None
        return None

    def sync_after_resume(self) -> None:
        self._last_threshold = None
        hw_state = self._read_inhibit_state()
        if hw_state is not None and hw_state != self.inhibited:
            log.info(
                "Hardware charge state changed during sleep (was inhibited=%s, now %s)",
                self.inhibited,
                hw_state,
            )
            self.inhibited = hw_state

    def _write(self, attr: str, value: str) -> bool:
        try:
            (self.control_path / attr).write_text(value)
            return True
        except OSError as exc:
            log.error("Failed to write %s/%s=%s: %s", self.control_path.name, attr, value, exc)
            return False

    def _set_inhibit(self, inhibit: bool) -> None:
        if inhibit == self.inhibited:
            # Verify hardware hasn't reset our charge pause (e.g. after suspend/resume or USB renegotiation)
            if not inhibit:
                return
            hw_state = self._read_inhibit_state()
            if hw_state is None or hw_state == inhibit:
                return
            log.info("Hardware charge inhibit reset externally; re-applying")
        ok = False
        if self.method == "behaviour":
            ok = self._write("charge_behaviour", "inhibit-charge" if inhibit else "auto")
        elif self.method == "charging_pause":
            ok = self._write("charging_pause", "1" if inhibit else "0")
        elif self.method == "input_suspend":
            ok = self._write("input_suspend", "1" if inhibit else "0")
        elif self.method == "charging_enable":
            ok = self._write("charging_enable", "0" if inhibit else "1")
        elif self.method == "charging_enabled":
            ok = self._write("charging_enabled", "0" if inhibit else "1")
        if ok:
            self.inhibited = inhibit
            log.info("Charging %s", "inhibited" if inhibit else "resumed")

    def apply(self, percent: float, plugged: bool, limit: int, hysteresis: int) -> bool | None:
        if self.method == "none":
            return None
        if self.method == "threshold":
            desired = (limit, hysteresis)
            if self._last_threshold != desired:
                start = self.control_path / "charge_control_start_threshold"
                start_val = str(max(0, limit - hysteresis))
                prev_limit = self._last_threshold[0] if self._last_threshold else 100
                if limit > prev_limit:
                    ok = self._write("charge_control_end_threshold", str(limit))
                    if ok and _writable(start):
                        self._write("charge_control_start_threshold", start_val)
                else:
                    if _writable(start):
                        self._write("charge_control_start_threshold", start_val)
                    ok = self._write("charge_control_end_threshold", str(limit))
                if ok:
                    self._last_threshold = desired
            return percent >= limit and plugged
        if not plugged:
            # Never keep charging inhibited while unplugged
            self._set_inhibit(False)
        elif percent >= limit:
            self._set_inhibit(True)
        elif percent <= limit - hysteresis:
            self._set_inhibit(False)
        elif self.inhibited:
            # Inside hysteresis band while inhibited: verify PMIC didn't reset charging_pause
            self._set_inhibit(True)
        return self.inhibited

    def release(self) -> None:
        if self.method == "threshold":
            self._write("charge_control_end_threshold", "100")
            if _writable(self.control_path / "charge_control_start_threshold"):
                self._write("charge_control_start_threshold", "0")
            self._last_threshold = None
        else:
            self._set_inhibit(False)


class SimulatedChargeController(ChargeController):
    method = "simulated"

    def __init__(self, battery):
        self.battery = battery

    def apply(self, percent, plugged, limit, hysteresis):
        if percent >= limit and plugged:
            self.battery.inhibited = True
        elif percent <= limit - hysteresis or not plugged:
            self.battery.inhibited = False
        return self.battery.inhibited

    def release(self):
        self.battery.inhibited = False


def controller_for(battery) -> ChargeController:
    from .battery import SimulatedBattery

    if isinstance(battery, SimulatedBattery):
        return SimulatedChargeController(battery)
    return SysfsChargeController(battery.path)
