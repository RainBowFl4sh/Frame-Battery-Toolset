"""Charge curve analysis (charging speed, slowdown point, segment durations)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import median


@dataclass
class CurvePoint:
    t_min: float  # minutes since start
    percent: float
    power_w: float | None
    current_ma: float | None


@dataclass
class CurveAnalysis:
    points: list[CurvePoint]
    duration_min: float = 0.0
    avg_percent_per_hour: float | None = None
    peak_power_w: float | None = None
    slowdown_percent: float | None = None
    slowdown_t_min: float | None = None
    # Minutes spent in each percentage range
    segment_minutes: dict[str, float] = field(default_factory=dict)


def _get(row, key):
    try:
        return row[key]
    except (KeyError, IndexError):
        return getattr(row, key, None)


def to_points(samples: Sequence) -> list[CurvePoint]:
    if not samples:
        return []
    t0 = _get(samples[0], "ts")
    return [
        CurvePoint(
            t_min=(_get(s, "ts") - t0) / 60.0,
            percent=_get(s, "percent"),
            power_w=_get(s, "power_w"),
            current_ma=_get(s, "current_ma"),
        )
        for s in samples
    ]


def _smooth(values: list[float], window: int = 3) -> list[float]:
    out = []
    for i in range(len(values)):
        lo = max(0, i - window + 1)
        chunk = values[lo : i + 1]
        out.append(sum(chunk) / len(chunk))
    return out


SEGMENTS = [("0–50%", 0, 50), ("50–80%", 50, 80), ("80–100%", 80, 100)]
SLOWDOWN_RATIO = 0.85  # charging power stays below 85% of typical peak


def analyze(samples: Sequence) -> CurveAnalysis:
    pts = to_points(samples)
    res = CurveAnalysis(points=pts)
    if len(pts) < 2:
        return res
    res.duration_min = pts[-1].t_min
    gained = pts[-1].percent - pts[0].percent
    if res.duration_min > 0 and gained > 0:
        res.avg_percent_per_hour = gained / res.duration_min * 60

    # Prefer power, fall back to current as charging speed metric
    use_power = sum(1 for p in pts if p.power_w is not None) >= len(pts) / 2
    raw = [max(0.0, (p.power_w if use_power else p.current_ma) or 0.0) for p in pts]
    if use_power:
        res.peak_power_w = max(raw) if raw else None
    elif any(p.power_w for p in pts):
        res.peak_power_w = max((p.power_w or 0.0) for p in pts)
    smooth = _smooth(raw)
    charging = [v for v in smooth if v > 0]
    if len(charging) >= 4:
        ref = median(sorted(charging)[len(charging) // 2 :])  # typical peak power
        limit = SLOWDOWN_RATIO * ref
        below = 0
        for i, v in enumerate(smooth):
            if i < 2:
                continue
            below = below + 1 if v < limit else 0
            if below >= 3:
                # Walk back past smoothing lag to first raw sample below threshold
                j = i - 2
                while j > 0 and raw[j - 1] < limit:
                    j -= 1
                res.slowdown_percent = pts[j].percent
                res.slowdown_t_min = pts[j].t_min
                break

    for name, lo, hi in SEGMENTS:
        t_lo = next((p.t_min for p in pts if p.percent >= lo), None)
        t_hi = next((p.t_min for p in pts if p.percent >= hi), None)
        if t_lo is not None and t_hi is not None and pts[0].percent <= lo:
            res.segment_minutes[name] = t_hi - t_lo
    return res
