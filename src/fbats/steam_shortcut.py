"""Register / remove Frame Battery Toolset in Steam's shortcuts.vdf (Non-Steam app).

Uses a minimal pure-Python binary VDF reader/writer so adding FBaTs to Steam
requires zero external dependencies and preserves all existing shortcuts.
"""

from __future__ import annotations

import logging
import os
import shutil
import struct
import zlib
from pathlib import Path
from typing import Any

from . import __app_name__

log = logging.getLogger(__name__)

_TYPE_MAP = 0x00
_TYPE_STR = 0x01
_TYPE_INT = 0x02
_TYPE_END = 0x08


def _read_cstr(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", errors="replace"), end + 1


def _parse_map(data: bytes, pos: int) -> tuple[dict[str, Any], int]:
    out: dict[str, Any] = {}
    n = len(data)
    while pos < n:
        kind = data[pos]
        pos += 1
        if kind == _TYPE_END:
            return out, pos
        key, pos = _read_cstr(data, pos)
        if kind == _TYPE_MAP:
            val, pos = _parse_map(data, pos)
        elif kind == _TYPE_STR:
            val, pos = _read_cstr(data, pos)
        elif kind == _TYPE_INT:
            val = struct.unpack_from("<i", data, pos)[0]
            pos += 4
        else:
            raise ValueError(f"Unsupported binary VDF field type 0x{kind:02x} for key {key!r}")
        out[key] = val
    return out, pos


def parse_shortcuts_vdf(data: bytes) -> list[dict[str, Any]]:
    """Decode Steam's binary shortcuts.vdf into a list of shortcut dicts."""
    if not data:
        return []
    root, _ = _parse_map(data, 0)
    shortcuts_map = root.get("shortcuts")
    if not isinstance(shortcuts_map, dict):
        return []
    # Keep numerical order when keys are digits
    items = sorted(
        shortcuts_map.items(),
        key=lambda kv: (0, int(kv[0])) if kv[0].isdigit() else (1, kv[0]),
    )
    return [v for _, v in items if isinstance(v, dict)]


def _dump_map(obj: dict[str, Any], out: bytearray) -> None:
    for key, val in obj.items():
        kbytes = str(key).encode("utf-8") + b"\x00"
        if isinstance(val, dict):
            out.append(_TYPE_MAP)
            out += kbytes
            _dump_map(val, out)
        elif isinstance(val, int) and not isinstance(val, bool):
            out.append(_TYPE_INT)
            out += kbytes
            out += struct.pack("<i", val)
        else:
            out.append(_TYPE_STR)
            out += kbytes
            out += str(val).encode("utf-8") + b"\x00"
    out.append(_TYPE_END)


def dump_shortcuts_vdf(shortcuts: list[dict[str, Any]]) -> bytes:
    """Encode a list of shortcut dicts into Steam's binary shortcuts.vdf format."""
    root = {"shortcuts": {str(i): entry for i, entry in enumerate(shortcuts)}}
    out = bytearray()
    _dump_map(root, out)
    return bytes(out)


def shortcut_appid(exe: str, app_name: str) -> int:
    """Compute Steam's signed 32-bit shortcut appid (CRC32 of exe + appname | 0x80000000)."""
    raw = (exe + app_name).encode("utf-8")
    unsigned = (zlib.crc32(raw) & 0xFFFFFFFF) | 0x80000000
    return struct.unpack("<i", struct.pack("<I", unsigned))[0]


def steam_config_dirs(steam_root: Path | None = None) -> list[Path]:
    """Find Steam userdata/<id>/config directories on Linux/SteamOS."""
    override = os.environ.get("FBATS_STEAM_ROOT")
    candidates: list[Path] = []
    if steam_root is not None:
        candidates.append(steam_root)
    elif override:
        candidates.append(Path(override))
    else:
        home = Path.home()
        candidates.extend([
            home / ".local/share/Steam",
            home / ".steam/steam",
            home / ".steam/root",
        ])

    seen_real: set[Path] = set()
    dirs: list[Path] = []
    for base in candidates:
        userdata = base / "userdata"
        if not userdata.is_dir():
            continue
        for user_dir in sorted(userdata.iterdir()):
            if not user_dir.is_dir() or not user_dir.name.isdigit() or user_dir.name == "0":
                continue
            cfg = user_dir / "config"
            real = cfg.resolve()
            if real not in seen_real:
                seen_real.add(real)
                cfg.mkdir(parents=True, exist_ok=True)
                dirs.append(cfg)
    return dirs


def _is_fbats_entry(entry: dict[str, Any], app_name: str) -> bool:
    name = str(entry.get("AppName") or entry.get("appname") or "").strip().lower()
    exe = str(entry.get("Exe") or entry.get("exe") or "").strip('"').lower()
    return name == app_name.lower() or exe.endswith("/fbats") or exe == "fbats"


def add_to_steam(
    exe: str,
    icon: str | None = None,
    app_name: str = __app_name__,
    steam_root: Path | None = None,
) -> list[Path]:
    """Add or update Frame Battery Toolset in every Steam user's shortcuts.vdf."""
    exe_clean = str(Path(exe))
    quoted_exe = f'"{exe_clean}"' if " " in exe_clean else exe_clean
    start_dir = str(Path(exe_clean).parent)
    icon_str = str(icon) if icon else ""
    new_entry: dict[str, Any] = {
        "appid": shortcut_appid(quoted_exe, app_name),
        "AppName": app_name,
        "Exe": quoted_exe,
        "StartDir": f'"{start_dir}"' if " " in start_dir else start_dir,
        "icon": icon_str,
        "ShortcutPath": "",
        "LaunchOptions": "ui",
        "IsHidden": 0,
        "AllowDesktopConfig": 1,
        "AllowOverlay": 1,
        "OpenVR": 0,
        "Devkit": 0,
        "DevkitGameID": "",
        "DevkitOverrideAppID": 0,
        "LastPlayTime": 0,
        "FlatpakAppID": "",
        "tags": {"0": "Tools"},
    }

    updated: list[Path] = []
    for cfg in steam_config_dirs(steam_root):
        vdf = cfg / "shortcuts.vdf"
        shortcuts: list[dict[str, Any]] = []
        if vdf.is_file():
            try:
                shortcuts = parse_shortcuts_vdf(vdf.read_bytes())
                backup = cfg / "shortcuts.vdf.fbats.bak"
                if not backup.exists():
                    shutil.copy2(vdf, backup)
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not parse %s (%s) – skipping to avoid data loss", vdf, exc)
                continue

        replaced = False
        for i, entry in enumerate(shortcuts):
            if _is_fbats_entry(entry, app_name):
                shortcuts[i] = new_entry
                replaced = True
                break
        if not replaced:
            shortcuts.append(new_entry)

        tmp = vdf.with_suffix(".vdf.tmp")
        tmp.write_bytes(dump_shortcuts_vdf(shortcuts))
        os.replace(tmp, vdf)
        updated.append(vdf)
        log.info("Registered '%s' in %s", app_name, vdf)
    return updated


def remove_from_steam(app_name: str = __app_name__, steam_root: Path | None = None) -> list[Path]:
    """Remove Frame Battery Toolset from every Steam user's shortcuts.vdf."""
    updated: list[Path] = []
    for cfg in steam_config_dirs(steam_root):
        vdf = cfg / "shortcuts.vdf"
        if not vdf.is_file():
            continue
        try:
            shortcuts = parse_shortcuts_vdf(vdf.read_bytes())
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not parse %s: %s", vdf, exc)
            continue
        filtered = [e for e in shortcuts if not _is_fbats_entry(e, app_name)]
        if len(filtered) == len(shortcuts):
            continue
        tmp = vdf.with_suffix(".vdf.tmp")
        tmp.write_bytes(dump_shortcuts_vdf(filtered))
        os.replace(tmp, vdf)
        updated.append(vdf)
        log.info("Removed '%s' from %s", app_name, vdf)
    return updated
