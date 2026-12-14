"""SteamVR / OpenVR bridge for Steam Frame notifications, haptics, and HMD telemetry.

Uses Valve's preinstalled SteamVR tools on Steam Frame (Linux ARM64/x86_64):
- Native VR HUD notifications via ``vrcmd --notify`` (visible inside the headset).
- Dual-controller haptic vibration via ``libopenvr_api.so`` (C ``FnTable`` ABI),
  dynamically resolving function-table indices from SteamVR's own ``openvr_capi.h``
  so all connected Steam Frame controllers (Left & Right) vibrate together without
  requiring any compiled Python C extensions.
- Optional HMD battery telemetry via ``Prop_DeviceBatteryPercentage_Float`` (Device 0).

OpenVR calls are executed in a short-lived isolated worker process so SteamVR
lifecycle changes can never destabilize the GUI or background daemon.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

VRCMD_CANDIDATES = (
    "/opt/steamvr/bin/linuxarm64/vrcmd",
    "/opt/steamvr/bin/linux64/vrcmd",
)

OPENVR_LIB_CANDIDATES = (
    "/opt/steamvr/bin/linuxarm64/libopenvr_api.so",
    "/opt/steamvr/bin/linux64/libopenvr_api.so",
    "/usr/lib/libopenvr_api.so",
)

OPENVR_HEADER_CANDIDATES = (
    "/opt/steamvr/tools/hellovr_vulkan_linux/src/openvr/headers/openvr_capi.h",
    "/usr/include/openvr/openvr_capi.h",
)

# OpenVR C API constants (verified against Valve OpenVR 2.15.6 / openvr.h)
VR_APPLICATION_OVERLAY = 2
VR_APPLICATION_BACKGROUND = 3
VR_APPLICATION_UTILITY = 4
TRACKED_DEVICE_CLASS_HMD = 1
TRACKED_DEVICE_CLASS_CONTROLLER = 2
MAX_TRACKED_DEVICES = 64
PROP_DEVICE_BATTERY_PERCENTAGE_FLOAT = 1012

VROVERLAY_ERROR_NONE = 0
VROVERLAY_INPUT_METHOD_MOUSE = 1
VROVERLAY_FLAG_SEND_VR_SMOOTH_SCROLL_EVENTS = 1 << 17
VROVERLAY_FLAG_ENABLE_CONTROL_BAR_CLOSE = 1 << 25

VREVENT_MOUSE_MOVE = 300
VREVENT_MOUSE_BUTTON_DOWN = 301
VREVENT_MOUSE_BUTTON_UP = 302
VREVENT_FOCUS_LEAVE = 304
VREVENT_SCROLL_DISCRETE = 305
VREVENT_SCROLL_SMOOTH = 309
VREVENT_OVERLAY_SHOWN = 500
VREVENT_OVERLAY_HIDDEN = 501
VREVENT_OVERLAY_CLOSED = 534
VREVENT_QUIT = 700
VRMOUSE_BUTTON_LEFT = 0x0001


class HmdVector2_t(ctypes.Structure):
    _fields_ = [("v", ctypes.c_float * 2)]


class VREvent_Mouse_t(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_float),
        ("y", ctypes.c_float),
        ("button", ctypes.c_uint32),
        ("cursorIndex", ctypes.c_uint32),
    ]


class VREvent_Scroll_t(ctypes.Structure):
    _fields_ = [
        ("xdelta", ctypes.c_float),
        ("ydelta", ctypes.c_float),
        ("unused", ctypes.c_uint32),
        ("viewportscale", ctypes.c_float),
        ("cursorIndex", ctypes.c_uint32),
    ]


class VREvent_Data_t(ctypes.Union):
    _fields_ = [
        ("mouse", VREvent_Mouse_t),
        ("scroll", VREvent_Scroll_t),
        ("raw", ctypes.c_ubyte * 48),
    ]


class VREvent_t(ctypes.Structure):
    # Matches OpenVR's `#pragma pack(push, 4)` on Linux (sizeof == 60, offsetof(data) == 12)
    _pack_ = 4
    _fields_ = [
        ("eventType", ctypes.c_uint32),
        ("trackedDeviceIndex", ctypes.c_uint32),
        ("eventAgeSeconds", ctypes.c_float),
        ("data", VREvent_Data_t),
    ]


def find_vrcmd() -> str | None:
    override = os.environ.get("FBATS_VRCMD")
    if override:
        return override if Path(override).is_file() else None
    for candidate in VRCMD_CANDIDATES:
        if os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("vrcmd")


def find_openvr_lib() -> str | None:
    override = os.environ.get("FBATS_OPENVR_LIB")
    if override:
        return override if Path(override).is_file() else None
    for candidate in OPENVR_LIB_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


def find_openvr_header() -> Path | None:
    override = os.environ.get("FBATS_OPENVR_HEADER")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    for candidate in OPENVR_HEADER_CANDIDATES:
        p = Path(candidate)
        if p.is_file():
            return p
    return None


def parse_fntable(header_text: str, interface_name: str) -> tuple[str | None, dict[str, int]]:
    """Parse ``<interface_name>_Version`` and 0-based FnTable indices from ``openvr_capi.h``."""
    ver_match = re.search(rf'{re.escape(interface_name)}_Version\s*=\s*"([^"]+)"', header_text)
    version = ver_match.group(1) if ver_match else None

    table_match = re.search(
        rf"struct\s+VR_{re.escape(interface_name)}_FnTable\s*\{{(.*?)\}}\s*;",
        header_text,
        re.DOTALL,
    )
    if not table_match:
        return version, {}

    fn_re = re.compile(r"\(\s*(?:OPENVR_FNTABLE_CALLTYPE\s*)?\*\s*(\w+)\s*\)\s*\(")
    indices: dict[str, int] = {}
    idx = 0
    for raw_line in table_match.group(1).splitlines():
        line = raw_line.split("//", 1)[0].strip()
        if not line:
            continue
        m = fn_re.search(line)
        if m:
            indices[m.group(1)] = idx
            idx += 1
    return version, indices


def parse_ivrsystem_fntable(header_text: str) -> tuple[str | None, dict[str, int]]:
    """Parse ``IVRSystem_Version`` and 0-based pointer indices from ``openvr_capi.h``."""
    return parse_fntable(header_text, "IVRSystem")


def find_vrserver_pid() -> int | None:
    """Return the PID of SteamVR's ``vrserver`` process if currently alive."""
    proc_root = Path("/proc")
    if not proc_root.exists():
        return None
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        if comm == "vrserver":
            return int(entry.name)
    return None


def _vrserver_running() -> bool:
    """Quick check whether SteamVR's vrserver process is currently alive."""
    return find_vrserver_pid() is not None


# --------------------------------------------------------------------------
# Native SteamVR HUD notification via vrcmd --notify
# --------------------------------------------------------------------------
def send_vr_notification(text: str) -> bool:
    """Display a native SteamVR notification inside the headset."""
    vrcmd = find_vrcmd()
    if not vrcmd:
        return False
    try:
        res = subprocess.run(
            [vrcmd, "--notify", text],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("vrcmd --notify failed: %s", exc)
        return False


# --------------------------------------------------------------------------
# Direct OpenVR C-API calls (intended to run inside the isolated worker)
# --------------------------------------------------------------------------
def _open_ivrsystem() -> tuple[ctypes.CDLL, ctypes.Array, dict[str, int]] | None:
    lib_path = find_openvr_lib()
    header_path = find_openvr_header()
    if not lib_path or not header_path:
        return None

    version, indices = parse_ivrsystem_fntable(
        header_path.read_text(encoding="utf-8", errors="ignore")
    )
    required = {
        "GetTrackedDeviceClass",
        "IsTrackedDeviceConnected",
        "GetFloatTrackedDeviceProperty",
        "TriggerHapticPulse",
    }
    if not version or not required.issubset(indices):
        log.warning("Could not resolve OpenVR IVRSystem_FnTable from %s", header_path)
        return None

    lib = ctypes.CDLL(lib_path)
    lib.VR_InitInternal.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_int]
    lib.VR_InitInternal.restype = ctypes.c_uint32
    lib.VR_ShutdownInternal.argtypes = []
    lib.VR_ShutdownInternal.restype = None
    lib.VR_GetGenericInterface.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
    lib.VR_GetGenericInterface.restype = ctypes.c_void_p

    err = ctypes.c_int(0)
    lib.VR_InitInternal(ctypes.byref(err), VR_APPLICATION_BACKGROUND)
    if err.value != 0:
        err = ctypes.c_int(0)
        lib.VR_InitInternal(ctypes.byref(err), VR_APPLICATION_UTILITY)
        if err.value != 0:
            log.debug("VR_InitInternal failed with error %d", err.value)
            return None

    iface_name = f"FnTable:{version}".encode("ascii")
    ptr = lib.VR_GetGenericInterface(iface_name, ctypes.byref(err))
    if not ptr or err.value != 0:
        lib.VR_ShutdownInternal()
        log.debug("VR_GetGenericInterface(%s) failed: %d", iface_name, err.value)
        return None

    max_idx = max(indices.values()) + 1
    fn_array = (ctypes.c_void_p * max_idx).from_address(ptr)
    return lib, fn_array, indices


def _worker_vibrate(pattern: list[tuple[int, int]], strength: float) -> bool:
    ctx = _open_ivrsystem()
    if ctx is None:
        return False
    lib, fn_array, indices = ctx
    try:
        get_class = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint32)(
            fn_array[indices["GetTrackedDeviceClass"]]
        )
        is_connected = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint32)(
            fn_array[indices["IsTrackedDeviceConnected"]]
        )
        trigger_haptic = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint16)(
            fn_array[indices["TriggerHapticPulse"]]
        )

        controllers = [
            i
            for i in range(MAX_TRACKED_DEVICES)
            if is_connected(i) and get_class(i) == TRACKED_DEVICE_CLASS_CONTROLLER
        ]
        if not controllers:
            return False

        # OpenVR TriggerHapticPulse accepts 0..3999 microseconds per call (~5 ms cadence).
        pulse_us = max(400, min(3999, int(round(3999 * max(0.05, min(1.0, strength))))))
        step_s = 0.006

        for on_ms, off_ms in pattern:
            end_t = time.monotonic() + (on_ms / 1000.0)
            while time.monotonic() < end_t:
                for dev_idx in controllers:
                    trigger_haptic(dev_idx, 0, pulse_us)
                time.sleep(step_s)
            if off_ms > 0:
                time.sleep(off_ms / 1000.0)
        return True
    finally:
        lib.VR_ShutdownInternal()


def _worker_read_batteries() -> dict[str, float]:
    """Read SteamVR battery percentages (0..100) for HMD and connected controllers."""
    ctx = _open_ivrsystem()
    if ctx is None:
        return {}
    lib, fn_array, indices = ctx
    try:
        get_class = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint32)(
            fn_array[indices["GetTrackedDeviceClass"]]
        )
        is_connected = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint32)(
            fn_array[indices["IsTrackedDeviceConnected"]]
        )
        get_float_prop = ctypes.CFUNCTYPE(
            ctypes.c_float, ctypes.c_uint32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)
        )(fn_array[indices["GetFloatTrackedDeviceProperty"]])

        out: dict[str, float] = {}
        for i in range(MAX_TRACKED_DEVICES):
            if not is_connected(i):
                continue
            cls = get_class(i)
            if cls not in (TRACKED_DEVICE_CLASS_HMD, TRACKED_DEVICE_CLASS_CONTROLLER):
                continue
            prop_err = ctypes.c_int(0)
            val = float(get_float_prop(i, PROP_DEVICE_BATTERY_PERCENTAGE_FLOAT, ctypes.byref(prop_err)))
            if prop_err.value == 0 and 0.0 <= val <= 1.0:
                key = "hmd" if cls == TRACKED_DEVICE_CLASS_HMD else f"controller_{i}"
                out[key] = round(val * 100.0, 1)
        return out
    finally:
        lib.VR_ShutdownInternal()


# --------------------------------------------------------------------------
# Public safe wrappers (run OpenVR in a short-lived isolated subprocess)
# --------------------------------------------------------------------------
def is_vr_haptics_available() -> bool:
    """Return True if SteamVR is running and a VR haptics backend is present."""
    if not _vrserver_running():
        return False
    return bool((find_openvr_lib() and find_openvr_header()) or find_vrcmd())


def vibrate_vr_controllers(pattern: list[tuple[int, int]], strength: float = 0.7) -> bool:
    """Vibrate all connected SteamVR controllers (Left & Right) via OpenVR.

    Falls back to ``vrcmd --spamhaptics`` if direct OpenVR C-API loading is
    unavailable on the current system.
    """
    if not _vrserver_running():
        return False

    if find_openvr_lib() and find_openvr_header():
        payload = json.dumps({"pattern": pattern, "strength": strength})
        try:
            res = subprocess.run(
                [sys.executable, "-S", str(Path(__file__).resolve()), "vibrate", payload],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
            if res.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("OpenVR haptics worker failed: %s", exc)

    # Fallback: Valve's vrcmd --spamhaptics bounded to the pattern duration
    vrcmd = find_vrcmd()
    if vrcmd:
        total_s = max(0.3, min(2.0, sum(on + off for on, off in pattern) / 1000.0))
        try:
            proc = subprocess.Popen(
                [vrcmd, "--spamhaptics"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(total_s)
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
            return True
        except OSError as exc:
            log.debug("vrcmd --spamhaptics fallback failed: %s", exc)
    return False


_BATT_CACHE: tuple[float, dict[str, float]] = (0.0, {})


def read_vr_batteries(cache_ttl_s: float = 10.0) -> dict[str, float]:
    """Return cached SteamVR battery levels (``{"hmd": 84.0, ...}``) if available."""
    global _BATT_CACHE
    now = time.monotonic()
    if now - _BATT_CACHE[0] < cache_ttl_s:
        return dict(_BATT_CACHE[1])

    if not _vrserver_running() or not find_openvr_lib() or not find_openvr_header():
        _BATT_CACHE = (now, {})
        return {}

    try:
        res = subprocess.run(
            [sys.executable, "-S", str(Path(__file__).resolve()), "batteries"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout.strip())
            if isinstance(data, dict):
                _BATT_CACHE = (now, data)
                return dict(data)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        log.debug("OpenVR battery probe failed: %s", exc)

    _BATT_CACHE = (now, {})
    return {}


def _cli_main(argv: list[str]) -> int:
    if not argv:
        return 2
    cmd = argv[0]
    if cmd == "vibrate" and len(argv) >= 2:
        data = json.loads(argv[1])
        ok = _worker_vibrate(
            [(int(a), int(b)) for a, b in data["pattern"]],
            float(data.get("strength", 0.7)),
        )
        return 0 if ok else 1
    if cmd == "batteries":
        print(json.dumps(_worker_read_batteries()))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv[1:]))
