"""Background daemon: samples battery data, enforces charge limits, and sends alerts."""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass

from . import config
from .battery import BatteryReading, open_battery
from .charge_control import ChargeController, controller_for
from .health import SessionTracker
from .notify import Kind, Message, Notifier
from .storage import Storage

log = logging.getLogger(__name__)

RESET_MARGIN = 3  # % margin before the same alert can trigger again


@dataclass
class AlertLogic:
    """Decides when notifications should fire (once per event)."""

    full_sent: bool = False
    low_sent: bool = False

    def evaluate(self, r: BatteryReading, s: config.Settings, limited: bool) -> list[Message]:
        out: list[Message] = []

        # --- Charge target reached / unplug charger ----------------------
        target = s.notify_full_percent
        if s.charge_limit_enabled:
            target = min(target, s.charge_limit_percent)
        if not r.plugged or r.percent < target - RESET_MARGIN:
            self.full_sent = False
        elif s.notify_full_enabled and not self.full_sent and r.percent >= target:
            self.full_sent = True
            pct = int(round(r.percent))
            if limited and s.charge_limit_enabled:
                out.append(Message(Kind.LIMIT, f"Battery at {pct}% – Charging stopped",
                                   "Charge limit reached. You can unplug the charger now."))
            else:
                out.append(Message(Kind.FULL, f"Battery at {pct}%",
                                   "Please unplug the charger to extend battery lifespan."))

        # --- Low battery warning -----------------------------------------
        if r.plugged or r.percent > s.notify_low_percent + RESET_MARGIN:
            self.low_sent = False
        elif s.notify_low_enabled and not self.low_sent and r.percent <= s.notify_low_percent:
            self.low_sent = True
            out.append(Message(Kind.LOW, f"Low battery: {int(round(r.percent))}%",
                               "Please charge your Steam Frame soon.", urgent=True))
        return out


class Daemon:
    def __init__(self, simulate: bool | None = None):
        self.battery = open_battery(simulate)
        self.controller: ChargeController = controller_for(self.battery)
        self.storage = Storage()
        self.tracker = SessionTracker(self.storage)
        self.alerts = AlertLogic()
        self.settings = config.load()
        self.notifier = Notifier(self.settings)
        self._cfg_mtime = self._mtime()
        self._stop = threading.Event()
        self._limit_active = False

    @staticmethod
    def _mtime() -> float:
        try:
            return os.stat(config.config_path()).st_mtime
        except OSError:
            return 0.0

    def _reload_if_changed(self) -> bool:
        m = self._mtime()
        if m != self._cfg_mtime:
            self._cfg_mtime = m
            old = self.settings
            self.settings = config.load()
            self.notifier.settings = self.settings
            if (
                self.settings.charge_limit_percent != old.charge_limit_percent
                or self.settings.notify_full_percent != old.notify_full_percent
            ):
                self.alerts.full_sent = False
            if self.settings.notify_low_percent != old.notify_low_percent:
                self.alerts.low_sent = False
            log.info("Settings reloaded")
            return True
        return False

    def _write_status(self, r: BatteryReading, limited: bool | None) -> None:
        status = {
            "reading": r.to_dict(),
            "charge_control_method": self.controller.method,
            "charge_limited": bool(limited),
            "monitoring_enabled": self.settings.monitoring_enabled,
            "session_id": self.tracker.session_id,
            "updated": time.time(),
            "pid": os.getpid(),
        }
        path = config.data_dir() / "status.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status))
        os.replace(tmp, path)

    def step(self) -> BatteryReading:
        self._reload_if_changed()
        s = self.settings
        r = self.battery.read()

        if not s.monitoring_enabled:
            if self._limit_active:
                self.controller.release()
                self._limit_active = False
            self._write_status(r, False)
            return r

        limited: bool | None = None
        if s.charge_limit_enabled:
            limited = self.controller.apply(r.percent, r.plugged, s.charge_limit_percent,
                                            s.charge_resume_hysteresis)
            self._limit_active = True
        elif self._limit_active:
            self.controller.release()
            self._limit_active = False

        self.tracker.update(r, limited=bool(limited))
        self.storage.add_sample(r, self.tracker.session_id)
        for msg in self.alerts.evaluate(r, s, bool(limited)):
            self.notifier.send(msg)
        self._write_status(r, limited)
        return r

    def stop(self, *_):
        self._stop.set()

    def _boottime(self) -> float:
        if hasattr(time, "CLOCK_BOOTTIME"):
            return time.clock_gettime(time.CLOCK_BOOTTIME)
        return time.monotonic()

    def _check_resume(self, last_sleep_offset: float) -> float:
        offset = self._boottime() - time.monotonic()
        slept_s = offset - last_sleep_offset
        if slept_s >= 10.0:
            log.info("System resume detected after %.0fs sleep; syncing charge controller", slept_s)
            self.controller.sync_after_resume()
        return offset

    def _wait_responsive(self, total_s: float) -> None:
        """Sleep up to ``total_s`` seconds (including suspend time), waking immediately on config changes or resume."""
        deadline = self._boottime() + max(1.0, total_s)
        while not self._stop.is_set():
            remaining = deadline - self._boottime()
            if remaining <= 0:
                return
            if self._stop.wait(min(2.0, remaining)):
                return
            if self._mtime() != self._cfg_mtime:
                return

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        log.info("Battery: %s | Charge control: %s", self.battery.name, self.controller.method)
        last_prune = 0.0
        sleep_offset = self._boottime() - time.monotonic()
        try:
            while not self._stop.is_set():
                sleep_offset = self._check_resume(sleep_offset)
                plugged = True
                try:
                    plugged = self.step().plugged
                except Exception:  # noqa: BLE001 – keep daemon running
                    log.exception("Error in sampling cycle")
                if time.time() - last_prune > 86400:
                    self.storage.prune()
                    last_prune = time.time()
                # Sample frequently while plugged in (so charge limit catches thresholds promptly)
                interval = self.settings.sample_interval_s
                wait_s = min(interval, 10) if plugged else min(interval, 20)
                self._wait_responsive(wait_s)
        finally:
            # Never leave software charge-inhibits stuck on exit.
            # Hardware thresholds intentionally stay active.
            if self.controller.method not in ("threshold", "none"):
                self.controller.release()
            self.storage.close()
            log.info("Stopped")
