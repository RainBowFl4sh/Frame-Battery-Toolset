"""Battery health & wear estimation – inspired by AccuBattery.

Capacity estimation
    During each charging session, charge current is integrated over time
    (Coulomb counting). From charged mAh and percentage gained, total capacity
    is estimated as::

        capacity ≈ charged_mAh / (Δ% / 100)

    Dividing by design capacity gives estimated *battery health*. Only sessions
    with at least ``MIN_DELTA_PERCENT`` gain contribute; newer and larger
    sessions receive higher weight.

Wear model
    High state-of-charge puts disproportionate stress on Li-Ion cells. Each
    charged mAh is weighted by a SoC-dependent stress factor (``wear_factor``).
    The sum divided by design capacity gives *wear cycles*. Like AccuBattery,
    this is a model rather than a direct cell measurement.
"""

from __future__ import annotations

from dataclasses import dataclass

from .battery import BatteryReading
from .storage import Session, Storage

MIN_DELTA_PERCENT = 15.0
MAX_GAP_S = 300.0  # gaps longer than 5 min indicate suspend/sleep or daemon downtime
SESSION_SPLIT_DROP_PCT = 5.0  # split session if battery dropped significantly during a gap
MIN_HEALTH_RATIO = 0.35
MAX_HEALTH_RATIO = 1.50


def wear_factor(percent: float) -> float:
    """Relative wear stress per charged mAh as a function of state of charge.

    Up to 50% = 1.0, rising gently to 1.5 at 80%, then steeply up to 3.0 at 100%.
    """
    p = max(0.0, min(100.0, percent))
    if p <= 50:
        return 1.0
    if p <= 80:
        return 1.0 + (p - 50) / 30 * 0.5
    return 1.5 + ((p - 80) / 20) ** 1.5 * 1.5


def estimated_wear_for_range(start: float, end: float, capacity_mah: float, step: float = 0.5) -> float:
    """Weighted wear-mAh for charging from ``start``% to ``end``%."""
    total, p = 0.0, start
    while p < end:
        nxt = min(end, p + step)
        total += (nxt - p) / 100 * capacity_mah * wear_factor((p + nxt) / 2)
        p = nxt
    return total


def _is_plausible_capacity(est_mah: float | None, design_mah: float | None) -> bool:
    if est_mah is None or est_mah <= 0:
        return False
    if design_mah and design_mah > 0:
        return design_mah * MIN_HEALTH_RATIO <= est_mah <= design_mah * MAX_HEALTH_RATIO
    return True


class SessionTracker:
    """Detects charging sessions and integrates charged mAh (sleep/suspend safe)."""

    def __init__(self, storage: Storage):
        self.storage = storage
        self.session: Session | None = storage.open_session()
        self._last: BatteryReading | None = None
        self._charged = self.session.charged_mah if self.session else 0.0
        self._wear = self.session.wear_mah if self.session else 0.0
        self._max_power = (self.session.max_power_w or 0.0) if self.session else 0.0
        self._design_mah: float | None = None
        if self.session:
            cur_pct = (
                self.session.end_percent if self.session.end_percent is not None else self.session.start_percent
            )
            self._gained_pct = max(0.0, cur_pct - self.session.start_percent)
            self._seg_start_pct = cur_pct
            self._seg_peak_pct = cur_pct
        else:
            self._gained_pct = 0.0
            self._seg_start_pct = 0.0
            self._seg_peak_pct = 0.0

    @property
    def session_id(self) -> int | None:
        return self.session.id if self.session else None

    @staticmethod
    def _health_pct(r: BatteryReading) -> float:
        """Percentage on the same 0-100% scale as ``charge_full_design_mah``.

        On Steam Frame, Valve caps charging at 8.80 V (~90.6% of raw cell capacity)
        and rescales the SteamOS UI percentage so 100% UI equals ~90.6% raw cell.
        Using raw fuel-gauge ``capacity`` as the denominator avoids an artificial
        ~9% battery health drop on brand-new headsets.
        """
        return r.raw_percent if r.raw_percent is not None else r.percent

    def _start_new_session(self, r: BatteryReading) -> None:
        sid = self.storage.start_session(r.timestamp, r.percent)
        self.session = self.storage.get_session(sid)
        self._charged = self._wear = self._max_power = 0.0
        self._gained_pct = 0.0
        hp = self._health_pct(r)
        self._seg_start_pct = hp
        self._seg_peak_pct = hp

    def _bank_and_reset_segment(self, pct: float) -> None:
        self._gained_pct += max(0.0, self._seg_peak_pct - self._seg_start_pct)
        self._seg_start_pct = pct
        self._seg_peak_pct = pct

    def _track_percent(self, pct: float) -> None:
        if pct > self._seg_peak_pct:
            self._seg_peak_pct = pct
        elif self._seg_peak_pct == self._seg_start_pct and pct < self._seg_start_pct:
            self._seg_start_pct = pct
            self._seg_peak_pct = pct
        elif pct <= self._seg_peak_pct - 2.0:
            # Noticeable drop while plugged in (e.g. charge-limit hysteresis) -> bank previous gain
            self._bank_and_reset_segment(pct)

    def _total_gained_percent(self) -> float:
        return self._gained_pct + max(0.0, self._seg_peak_pct - self._seg_start_pct)

    def update(self, r: BatteryReading, limited: bool = False) -> None:
        if r.charge_full_design_mah:
            self._design_mah = r.charge_full_design_mah

        last = self._last
        dt = (r.timestamp - last.timestamp) if last is not None else 0.0

        # If a long sleep gap occurred and the battery dropped significantly before waking plugged in,
        # the headset was unplugged/discharged while asleep -> close the old session cleanly first.
        if (
            r.plugged
            and self.session is not None
            and last is not None
            and dt > MAX_GAP_S
            and r.percent <= last.percent - SESSION_SPLIT_DROP_PCT
        ):
            self._finish(last)
            self._start_new_session(r)
            last = None
            dt = 0.0

        if r.plugged and self.session is None:
            self._start_new_session(r)
        elif not r.plugged and self.session is not None:
            # If unplugged during a long sleep gap, end the session at the last plugged sample
            end_reading = last if (last is not None and dt > MAX_GAP_S) else r
            self._finish(end_reading)
            self._last = r
            return

        if self.session is not None:
            hp = self._health_pct(r)
            if last is not None and dt > MAX_GAP_S:
                # System was suspended/asleep while plugged in.
                # Prefer hardware fuel-gauge Coulomb counter delta (keeps counting during sleep);
                # otherwise do not attribute unmeasured sleep % gain to 0 mAh.
                if (
                    last.charge_now_mah is not None
                    and r.charge_now_mah is not None
                    and r.charge_now_mah > last.charge_now_mah
                ):
                    delta_mah = r.charge_now_mah - last.charge_now_mah
                    self._charged += delta_mah
                    self._wear += delta_mah * wear_factor((last.percent + r.percent) / 2)
                    self._track_percent(hp)
                else:
                    self._bank_and_reset_segment(hp)
            else:
                self._track_percent(hp)
                if last and r.current_ma and r.current_ma > 0 and 0 < dt <= MAX_GAP_S:
                    prev_current = last.current_ma if (last.current_ma or 0) > 0 else r.current_ma
                    mah = (prev_current + r.current_ma) / 2 * dt / 3600.0
                    self._charged += mah
                    self._wear += mah * wear_factor((last.percent + r.percent) / 2)

            if r.power_w and r.power_w > self._max_power:
                self._max_power = r.power_w
            values = dict(
                end_percent=r.percent, charged_mah=self._charged,
                wear_mah=self._wear, max_power_w=self._max_power or None,
            )
            if limited:
                values["limited"] = 1
            self.storage.update_session(self.session.id, **values)
        self._last = r

    def _finish(self, r: BatteryReading) -> None:
        assert self.session is not None
        s = self.storage.get_session(self.session.id)
        est = None
        if s:
            delta = self._total_gained_percent()
            if delta >= MIN_DELTA_PERCENT and s.charged_mah > 0:
                candidate = s.charged_mah / (delta / 100.0)
                design = r.charge_full_design_mah or self._design_mah
                if _is_plausible_capacity(candidate, design):
                    est = candidate
        self.storage.update_session(self.session.id, end_ts=r.timestamp, est_capacity_mah=est)
        self.session = None


@dataclass
class HealthSummary:
    design_mah: float | None
    estimated_mah: float | None
    health_percent: float | None
    kernel_health_percent: float | None
    sessions_used: int
    total_charged_mah: float
    charge_cycles: float | None
    wear_cycles: float | None


def summarize(storage: Storage, design_mah: float | None, kernel_health: float | None = None) -> HealthSummary:
    sessions = [
        s for s in storage.sessions(limit=200)
        if _is_plausible_capacity(s.est_capacity_mah, design_mah)
    ]
    estimated = None
    if sessions:
        # Most recent first; weight = Δ% * exponential decay
        num = den = 0.0
        for i, s in enumerate(sessions[:30]):
            w = s.delta_percent * (0.93 ** i)
            num += s.est_capacity_mah * w
            den += w
        estimated = num / den if den else None
    totals = storage.totals()
    health = 100.0 * estimated / design_mah if (estimated and design_mah) else None
    return HealthSummary(
        design_mah=design_mah,
        estimated_mah=estimated,
        health_percent=health,
        kernel_health_percent=kernel_health,
        sessions_used=len(sessions),
        total_charged_mah=totals["charged_mah"],
        charge_cycles=totals["charged_mah"] / design_mah if design_mah else None,
        wear_cycles=totals["wear_mah"] / design_mah if design_mah else None,
    )
