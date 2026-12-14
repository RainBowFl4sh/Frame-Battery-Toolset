"""Persistent settings stored as JSON under ~/.config/fbats/config.json.

Daemon and UI share this file: the UI writes atomically, and the daemon detects
changes via mtime and reloads them live.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

UPDATE_FREQUENCIES = ("every_start", "daily", "weekly", "monthly")


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "fbats"


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / "fbats"


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "fbats"


@dataclass
class Channels:
    """Notification channels – each individually switchable."""

    sound: bool = True  # Headset audio alert
    desktop: bool = True  # Desktop push notification
    haptics: bool = True  # Controller rumble vibration


@dataclass
class Settings:
    # Background service & Steam Frame startup
    autostart_enabled: bool = True
    monitoring_enabled: bool = True

    # Automatically stop charging at X%
    charge_limit_enabled: bool = True
    charge_limit_percent: int = 80
    # Re-enable charging only after battery drops by this many %
    charge_resume_hysteresis: int = 5

    # Notify to unplug charger at X%
    notify_full_enabled: bool = True
    notify_full_percent: int = 80

    # Low battery warning
    notify_low_enabled: bool = True
    notify_low_percent: int = 20

    channels: Channels = field(default_factory=Channels)

    sound_volume: float = 0.8  # 0.0 – 1.0
    haptics_strength: float = 0.7  # 0.0 – 1.0
    sample_interval_s: int = 20
    # Manufacturer design capacity override if the driver does not report it (mAh)
    design_capacity_override_mah: int = 0

    # Update check settings (About tab)
    update_check: bool = True
    update_frequency: str = "monthly"  # every_start | daily | weekly | monthly
    update_auto: bool = False
    update_last_check: float = 0.0

    def validate(self) -> Settings:
        clamp = lambda v, lo, hi: max(lo, min(hi, int(v)))  # noqa: E731
        self.charge_limit_percent = clamp(self.charge_limit_percent, 50, 100)
        self.notify_full_percent = clamp(self.notify_full_percent, 50, 100)
        self.notify_low_percent = clamp(self.notify_low_percent, 5, 50)
        self.charge_resume_hysteresis = clamp(self.charge_resume_hysteresis, 1, 20)
        self.sample_interval_s = clamp(self.sample_interval_s, 5, 300)
        self.sound_volume = max(0.0, min(1.0, float(self.sound_volume)))
        self.haptics_strength = max(0.0, min(1.0, float(self.haptics_strength)))
        if self.update_frequency not in UPDATE_FREQUENCIES:
            self.update_frequency = "monthly"
        self.update_last_check = max(0.0, float(self.update_last_check))
        return self

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in known and k != "channels"}
        ch_known = {f.name for f in fields(Channels)}
        ch = {k: v for k, v in (data.get("channels") or {}).items() if k in ch_known}
        return cls(**kwargs, channels=Channels(**ch)).validate()


def config_path() -> Path:
    return config_dir() / "config.json"


def load(path: Path | None = None) -> Settings:
    path = path or config_path()
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            return Settings()
        return Settings.from_dict(data)
    except FileNotFoundError:
        return Settings()
    except (ValueError, TypeError, AttributeError):
        # Do not overwrite a corrupted file; continue with defaults
        return Settings()


def save(settings: Settings, path: Path | None = None) -> None:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings.validate().to_dict(), indent=2))
    os.replace(tmp, path)  # atomic so the daemon never reads partial files
