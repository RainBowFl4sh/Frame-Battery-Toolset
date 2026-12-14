"""Notification channels: headset sound, desktop push notification, controller vibration.

Each channel is independent and can be toggled individually in Settings.
A failure in one channel never blocks the others.
"""

from __future__ import annotations

import logging
import math
import shutil
import struct
import subprocess
import threading
import time
import wave
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from . import __app_name__
from .config import Channels, Settings, cache_dir

log = logging.getLogger(__name__)

APP_NAME = __app_name__


class Kind(StrEnum):
    FULL = "full"  # Charge target reached -> unplug cable
    LIMIT = "limit"  # Charging automatically stopped
    LOW = "low"  # Battery low -> charge soon
    TEST = "test"


@dataclass
class Message:
    kind: Kind
    title: str
    body: str
    urgent: bool = False


# --------------------------------------------------------------------------
# Audio
# --------------------------------------------------------------------------
TONES = {
    # (frequency Hz, duration s) – ascending = charged, descending = low
    Kind.FULL: [(660, 0.12), (880, 0.12), (1320, 0.22)],
    Kind.LIMIT: [(660, 0.12), (880, 0.12), (1320, 0.22)],
    Kind.LOW: [(880, 0.18), (660, 0.18), (440, 0.35)],
    Kind.TEST: [(880, 0.15), (880, 0.15)],
}


def _render_tone(path: Path, notes: list[tuple[float, float]], rate: int = 48000) -> None:
    frames = bytearray()
    for freq, dur in notes:
        n = int(rate * dur)
        fade = int(rate * 0.01)
        for i in range(n):
            env = min(1.0, i / fade, (n - i) / fade)
            sample = int(0.6 * env * 32767 * math.sin(2 * math.pi * freq * i / rate))
            frames += struct.pack("<hh", sample, sample)  # Stereo
        frames += b"\x00\x00\x00\x00" * int(rate * 0.04)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


def tone_file(kind: Kind) -> Path:
    path = cache_dir() / f"tone-{kind.value}.wav"
    if not path.exists():
        _render_tone(path, TONES[kind])
    return path


def play_sound(kind: Kind, volume: float = 0.8) -> bool:
    """Plays an alert tone on the default audio device (headset) via PipeWire/Pulse."""
    path = tone_file(kind)
    if shutil.which("pw-play"):
        cmd = ["pw-play", "--volume", f"{volume:.2f}", str(path)]
    elif shutil.which("paplay"):
        cmd = ["paplay", f"--volume={int(volume * 65536)}", str(path)]
    elif shutil.which("aplay"):
        cmd = ["aplay", "-q", str(path)]
    else:
        log.warning("No audio player found (pw-play/paplay/aplay)")
        return False
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError as exc:
        log.error("Failed to play sound: %s", exc)
        return False


# --------------------------------------------------------------------------
# Push notification (SteamVR HUD via vrcmd --notify + freedesktop D-Bus)
# --------------------------------------------------------------------------
def send_desktop(msg: Message) -> bool:
    from . import openvr_bridge

    vr_ok = False
    if openvr_bridge.find_vrcmd():
        vr_text = f"{msg.title} – {msg.body}" if msg.body else msg.title
        vr_ok = openvr_bridge.send_vr_notification(vr_text)

    icon = "battery-caution" if msg.kind == Kind.LOW else "battery-full-charging"
    cmd: list[str] | None = None
    if shutil.which("notify-send"):
        cmd = ["notify-send", "-a", APP_NAME, "-i", icon,
               "-u", "critical" if msg.urgent else "normal", msg.title, msg.body]
    elif shutil.which("gdbus"):
        cmd = ["gdbus", "call", "--session",
               "--dest", "org.freedesktop.Notifications",
               "--object-path", "/org/freedesktop/Notifications",
               "--method", "org.freedesktop.Notifications.Notify",
               APP_NAME, "0", icon, msg.title, msg.body, "[]", "{}", "8000"]

    desktop_ok = False
    if cmd:
        if vr_ok:
            # VR HUD notification already succeeded; fire desktop notification non-blocking
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                desktop_ok = True
            except OSError:
                pass
        else:
            try:
                res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                desktop_ok = res.returncode == 0
                if not desktop_ok:
                    log.error("Desktop push notification failed (exit code %d)", res.returncode)
            except (OSError, subprocess.SubprocessError) as exc:
                log.error("Desktop push notification failed: %s", exc)
    elif not vr_ok:
        log.warning("Neither vrcmd, notify-send, nor gdbus found")

    return vr_ok or desktop_ok


# --------------------------------------------------------------------------
# Controller vibration (SteamVR OpenVR haptics + Linux evdev Force-Feedback)
# --------------------------------------------------------------------------
PATTERNS = {
    # (on ms, off ms)
    Kind.FULL: [(150, 100), (150, 100), (400, 0)],
    Kind.LIMIT: [(150, 100), (150, 100), (400, 0)],
    Kind.LOW: [(500, 150), (500, 0)],
    Kind.TEST: [(200, 100), (200, 0)],
}


def find_rumble_devices():
    try:
        import evdev  # type: ignore
        from evdev import ecodes
    except ImportError:
        log.warning("python-evdev not installed – evdev controller vibration unavailable")
        return []
    devices = []
    for p in evdev.list_devices():
        try:
            dev = evdev.InputDevice(p)
            ff = dev.capabilities().get(ecodes.EV_FF, [])
            if ecodes.FF_RUMBLE in ff:
                devices.append(dev)
            else:
                dev.close()
        except OSError:
            continue  # missing permissions etc.
    return devices


def _rumble_device(dev, pattern, strength: float) -> None:
    from evdev import ecodes, ff

    mag = int(0xFFFF * max(0.05, min(1.0, strength)))
    try:
        for on_ms, off_ms in pattern:
            effect = ff.Effect(
                ecodes.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(on_ms, 0),
                ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=mag, weak_magnitude=mag)),
            )
            eid = dev.upload_effect(effect)
            dev.write(ecodes.EV_FF, eid, 1)
            time.sleep((on_ms + off_ms) / 1000)
            dev.erase_effect(eid)
    except OSError as exc:
        log.error("Vibration failed on %s: %s", dev.name, exc)
    finally:
        dev.close()


def vibrate(kind: Kind, strength: float = 0.7) -> bool:
    from . import openvr_bridge

    if openvr_bridge.is_vr_haptics_available():
        threading.Thread(
            target=openvr_bridge.vibrate_vr_controllers,
            args=(PATTERNS[kind], strength),
            daemon=True,
        ).start()
        return True

    devices = find_rumble_devices()
    if not devices:
        log.info("No controllers with rumble support found")
        return False
    for dev in devices:
        threading.Thread(target=_rumble_device, args=(dev, PATTERNS[kind], strength), daemon=True).start()
    return True


# --------------------------------------------------------------------------
class Notifier:
    def __init__(self, settings: Settings):
        self.settings = settings

    def send(self, msg: Message, channels: Channels | None = None) -> dict[str, bool]:
        ch = channels or self.settings.channels
        results: dict[str, bool] = {}
        log.info("Notification: %s – %s", msg.title, msg.body)

        # Fire haptics first (async worker) and VR/desktop push in parallel with audio
        # so headset chime, VR toast, and controller rumble land simultaneously.
        if ch.haptics:
            results["haptics"] = vibrate(msg.kind, self.settings.haptics_strength)

        desktop_thread: threading.Thread | None = None
        if ch.desktop:
            def _run_desktop() -> None:
                results["desktop"] = send_desktop(msg)

            desktop_thread = threading.Thread(target=_run_desktop, daemon=True)
            desktop_thread.start()

        if ch.sound:
            results["sound"] = play_sound(msg.kind, self.settings.sound_volume)

        if desktop_thread is not None:
            desktop_thread.join(timeout=5.0)
            results.setdefault("desktop", False)

        return results
