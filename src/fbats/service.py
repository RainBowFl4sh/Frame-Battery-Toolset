"""Manage the systemd --user background service, app icons, and clean uninstallation."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

from .config import cache_dir, config_dir, data_dir
from .steam_shortcut import remove_from_steam

log = logging.getLogger(__name__)

SERVICE_NAME = "fbats.service"
OVERLAY_SERVICE_NAME = "fbats-overlay.service"


def _systemctl(*args: str) -> subprocess.CompletedProcess[str] | None:
    if not shutil.which("systemctl"):
        return None
    try:
        return subprocess.run(
            ["systemctl", "--user", *args],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("systemctl --user %s failed: %s", " ".join(args), exc)
        return None


def _is_unit_enabled(unit: str) -> bool | None:
    res = _systemctl("is-enabled", unit)
    if res is None:
        return None
    out = (res.stdout or "").strip()
    if out in ("enabled", "static", "indirect"):
        return True
    if out in ("disabled", "masked"):
        return False
    return None


def is_autostart_enabled() -> bool | None:
    """Return whether the SteamVR taskbar panel autostart (fbats-overlay.service) is enabled."""
    state = _is_unit_enabled(OVERLAY_SERVICE_NAME)
    if state is not None:
        return state
    return _is_unit_enabled(SERVICE_NAME)


def is_service_active() -> bool | None:
    res = _systemctl("is-active", SERVICE_NAME)
    if res is None:
        return None
    out = (res.stdout or "").strip()
    if out in ("active", "activating", "reloading"):
        return True
    if out in ("inactive", "failed", "deactivating"):
        return False
    return None


def set_autostart(enabled: bool) -> bool:
    """Enable or disable automatic SteamVR taskbar startup of the FBaTs app."""
    action = "enable" if enabled else "disable"
    res = _systemctl(action, OVERLAY_SERVICE_NAME)
    if res is not None and res.returncode == 0:
        return True
    # Fallback on non-VR systems without fbats-overlay.service
    res = _systemctl(action, SERVICE_NAME)
    return res is not None and res.returncode == 0


def set_service_running(running: bool) -> bool:
    """Enable & start, or disable & stop, the background monitoring daemon."""
    res = _systemctl("enable" if running else "disable", "--now", SERVICE_NAME)
    if res is not None and res.returncode == 0:
        return True
    res = _systemctl("start" if running else "stop", SERVICE_NAME)
    return res is not None and res.returncode == 0


def find_icon_path() -> Path | None:
    """Locate the bundled or installed FBaTs icon (prefers PNG for broad Qt/Steam support)."""
    pkg_dir = Path(__file__).resolve().parent
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"))
    candidates = [
        pkg_dir / "icons/fbats.png",
        pkg_dir / "icons/fbats.svg",
        pkg_dir.parents[1] / "packaging/icons/fbats.png",
        pkg_dir.parents[1] / "packaging/icons/fbats.svg",
        xdg_data / "icons/hicolor/256x256/apps/fbats.png",
        xdg_data / "icons/hicolor/scalable/apps/fbats.svg",
        Path("/usr/share/icons/hicolor/256x256/apps/fbats.png"),
        Path("/usr/share/icons/hicolor/scalable/apps/fbats.svg"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def uninstall_user_install(purge_data: bool = False) -> tuple[list[str], bool]:
    """Uninstall Frame Battery Toolset cleanly from anywhere on the system.

    Returns ``(removed_items, system_pkg_detected)``.
    """
    removed: list[str] = []

    # 1. Stop & disable background daemon and SteamVR overlay service
    for unit in (OVERLAY_SERVICE_NAME, SERVICE_NAME):
        res = _systemctl("disable", "--now", unit)
        if res is not None and res.returncode == 0:
            removed.append(f"systemd service ({unit})")

    # 2. Remove Steam shortcut
    for vdf in remove_from_steam():
        removed.append(f"Steam shortcut ({vdf})")

    # 3. Remove user-level launcher, icons, systemd units, CLI symlink, and venv
    home = Path.home()
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local/share"))
    files_to_remove = [
        home / ".local/bin/fbats",
        xdg_cfg / "systemd/user" / SERVICE_NAME,
        xdg_cfg / "systemd/user" / OVERLAY_SERVICE_NAME,
        xdg_data / "applications/fbats.desktop",
        xdg_data / "icons/hicolor/48x48/apps/fbats.png",
        xdg_data / "icons/hicolor/128x128/apps/fbats.png",
        xdg_data / "icons/hicolor/256x256/apps/fbats.png",
        xdg_data / "icons/hicolor/scalable/apps/fbats.svg",
    ]
    for path in files_to_remove:
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
                removed.append(str(path))
        except OSError as exc:
            log.warning("Could not remove %s: %s", path, exc)

    venv_dir = data_dir() / "venv"
    if venv_dir.exists():
        shutil.rmtree(venv_dir, ignore_errors=True)
        removed.append(str(venv_dir))

    if purge_data:
        for d in (config_dir(), data_dir(), cache_dir()):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
                removed.append(str(d))

    _systemctl("daemon-reload")
    system_pkg = Path("/usr/bin/fbats").exists()
    return removed, system_pkg
