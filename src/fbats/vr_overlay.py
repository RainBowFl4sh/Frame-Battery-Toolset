"""SteamVR Dashboard Overlay runner for Frame Battery Toolset (FBaTs).

Inspired by Steam Frame native dashboard panels (such as frame-mic-tuner):
- Starts silently with ``steamvr.service`` in the background and registers our
  FBaTs icon directly on the SteamVR bottom taskbar (without popping open on boot).
- Renders the full PySide6 ``MainWindow`` (Overview, Settings, Statistics, About)
  offscreen and submits frames to SteamVR via a double-buffered Vulkan 1.1
  ``VkImage`` -> ``IVROverlay::SetOverlayTexture`` pipeline (zero flicker, zero
  filename-cache staleness, zero ``SetOverlayRaw`` shared-memory issues).
- Forwards SteamVR laser-pointer hover, clicks, slider drags, and thumbstick
  scrolling into Qt widgets, supports single-instance ``SIGUSR1`` panel activation
  from Steam's ``+`` launcher, and self-heals if ``vrdashboard`` restarts.
"""

from __future__ import annotations

import ctypes
import fcntl
import logging
import os
import signal
import tempfile
import time
from pathlib import Path

from . import openvr_bridge as ovr
from . import service
from .vk_overlay import VRTexture_t, VulkanOverlayUploader

log = logging.getLogger(__name__)

DASHBOARD_KEY = "fbats.dashboard"
DASHBOARD_NAME = "FBaTs"
PANEL_WIDTH = 1280
PANEL_HEIGHT = 860
# Same physical pixel density as native Steam Frame panels (~429 px/m -> ~2.98 m wide)
PANEL_WIDTH_METERS = PANEL_WIDTH * (2.8 / 1200.0)

EXIT_USER_QUIT = 3
OPEN_POLL_S = 0.033
CLOSED_POLL_S = 0.25
HEALTH_CHECK_S = 3.0
SHUTDOWN_WAIT_S = 0.4


def _runtime_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and Path(xdg).is_dir():
        return Path(xdg)
    run_user = Path(f"/run/user/{os.getuid()}")
    if run_user.is_dir():
        return run_user
    return Path(tempfile.gettempdir())


def _shm_dir() -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return shm
    return _runtime_dir()


def lock_file_path() -> Path:
    return _runtime_dir() / "fbats-overlay.lock"


def is_launched_by_systemd() -> bool:
    """Return True only when invoked directly by ``fbats-overlay.service``.

    Steam itself runs under ``steam.service`` and passes ``INVOCATION_ID`` to
    children launched from the ``+`` menu, so checking ``/proc/self/cgroup`` is
    required to distinguish systemd autostart from a user launch.
    """
    if "INVOCATION_ID" not in os.environ:
        return False
    try:
        cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return service.OVERLAY_SERVICE_NAME in cgroup


def signal_running_overlay() -> bool:
    """If ``fbats overlay`` is already running, send ``SIGUSR1`` to open its panel."""
    path = lock_file_path()
    if not path.exists():
        return False
    try:
        fd = os.open(str(path), os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raw = os.pread(fd, 32, 0).decode("ascii", errors="ignore").strip()
            if raw.isdigit():
                pid = int(raw)
                try:
                    os.kill(pid, signal.SIGUSR1)
                    return True
                except OSError:
                    return False
            return False
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
    finally:
        os.close(fd)


class _InstanceLock:
    """Exclusive flock holding the active overlay PID."""

    def __init__(self, path: Path | None = None):
        self.path = path or lock_file_path()
        self.fd: int | None = None

    def acquire(self) -> int | None:
        """Acquire the lock. Returns ``None`` on success, or the existing PID if busy."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raw = os.pread(fd, 32, 0).decode("ascii", errors="ignore").strip()
            os.close(fd)
            return int(raw) if raw.isdigit() else -1
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{os.getpid()}\n".encode("ascii"), 0)
        self.fd = fd
        return None

    def release(self) -> None:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass


class OpenVROverlaySession:
    """Thin ctypes wrapper over ``libopenvr_api.so`` ``IVRSystem`` + ``IVRCompositor`` + ``IVROverlay``."""

    def __init__(self) -> None:
        self._lib: ctypes.CDLL | None = None
        self._connected = False
        self._vrserver_pid: int | None = None
        self.main_handle = ctypes.c_uint64(0)
        self.thumb_handle = ctypes.c_uint64(0)
        self._sys: dict[str, object] = {}
        self._comp: dict[str, object] = {}
        self._ov: dict[str, object] = {}
        self.vk = VulkanOverlayUploader()

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def vk_ready(self) -> bool:
        return self.vk.ready

    def vrserver_alive(self) -> bool:
        if self._vrserver_pid is None:
            return True
        try:
            os.kill(self._vrserver_pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False

    def connect(self) -> bool:
        if self._connected:
            return True
        lib_path = ovr.find_openvr_lib()
        header_path = ovr.find_openvr_header()
        if not lib_path or not header_path:
            log.warning("OpenVR runtime or openvr_capi.h not found")
            return False

        header_text = header_path.read_text(encoding="utf-8", errors="ignore")
        sys_ver, sys_idx = ovr.parse_fntable(header_text, "IVRSystem")
        comp_ver, comp_idx = ovr.parse_fntable(header_text, "IVRCompositor")
        ov_ver, ov_idx = ovr.parse_fntable(header_text, "IVROverlay")
        req_sys = {"GetOutputDevice", "PollNextEvent", "AcknowledgeQuit_Exiting"}
        req_ov = {
            "FindOverlay",
            "CreateDashboardOverlay",
            "DestroyOverlay",
            "SetOverlayWidthInMeters",
            "SetOverlayInputMethod",
            "SetOverlayMouseScale",
            "SetOverlayFlag",
            "IsOverlayVisible",
            "ShowDashboard",
            "PollNextOverlayEvent",
            "ClearOverlayTexture",
            "SetOverlayTexture",
            "SetOverlayFromFile",
        }
        if not sys_ver or not ov_ver or not req_sys.issubset(sys_idx) or not req_ov.issubset(ov_idx):
            log.error("Required OpenVR FnTable entries missing in %s", header_path)
            return False

        lib = ctypes.CDLL(lib_path)
        lib.VR_InitInternal.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_int]
        lib.VR_InitInternal.restype = ctypes.c_uint32
        lib.VR_ShutdownInternal.argtypes = []
        lib.VR_ShutdownInternal.restype = None
        lib.VR_GetGenericInterface.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        lib.VR_GetGenericInterface.restype = ctypes.c_void_p

        # 1) Probe with Background type first so we NEVER auto-launch SteamVR in Desktop Mode
        err = ctypes.c_int(0)
        lib.VR_InitInternal(ctypes.byref(err), ovr.VR_APPLICATION_BACKGROUND)
        if err.value != 0:
            return False
        lib.VR_ShutdownInternal()

        # 2) Reconnect as Overlay application
        err = ctypes.c_int(0)
        lib.VR_InitInternal(ctypes.byref(err), ovr.VR_APPLICATION_OVERLAY)
        if err.value != 0:
            log.warning("VR_InitInternal(Overlay) failed: %d", err.value)
            return False

        sys_ptr = lib.VR_GetGenericInterface(f"FnTable:{sys_ver}".encode("ascii"), ctypes.byref(err))
        if not sys_ptr or err.value != 0:
            lib.VR_ShutdownInternal()
            return False
        ov_ptr = lib.VR_GetGenericInterface(f"FnTable:{ov_ver}".encode("ascii"), ctypes.byref(err))
        if not ov_ptr or err.value != 0:
            lib.VR_ShutdownInternal()
            return False

        sys_arr = (ctypes.c_void_p * (max(sys_idx.values()) + 1)).from_address(sys_ptr)
        ov_arr = (ctypes.c_void_p * (max(ov_idx.values()) + 1)).from_address(ov_ptr)

        u64 = ctypes.c_uint64
        u32 = ctypes.c_uint32
        c_int = ctypes.c_int
        c_bool = ctypes.c_bool
        c_float = ctypes.c_float
        c_char_p = ctypes.c_char_p
        vp = ctypes.c_void_p
        p_u64 = ctypes.POINTER(u64)
        p_ev = ctypes.POINTER(ovr.VREvent_t)
        p_vec2 = ctypes.POINTER(ovr.HmdVector2_t)
        p_tex = ctypes.POINTER(VRTexture_t)

        self._sys = {
            "GetOutputDevice": ctypes.CFUNCTYPE(None, p_u64, c_int, vp)(sys_arr[sys_idx["GetOutputDevice"]]),
            "PollNextEvent": ctypes.CFUNCTYPE(c_bool, p_ev, u32)(sys_arr[sys_idx["PollNextEvent"]]),
            "AcknowledgeQuit_Exiting": ctypes.CFUNCTYPE(None)(sys_arr[sys_idx["AcknowledgeQuit_Exiting"]]),
        }
        self._ov = {
            "FindOverlay": ctypes.CFUNCTYPE(c_int, c_char_p, p_u64)(ov_arr[ov_idx["FindOverlay"]]),
            "CreateDashboardOverlay": ctypes.CFUNCTYPE(c_int, c_char_p, c_char_p, p_u64, p_u64)(
                ov_arr[ov_idx["CreateDashboardOverlay"]]
            ),
            "DestroyOverlay": ctypes.CFUNCTYPE(c_int, u64)(ov_arr[ov_idx["DestroyOverlay"]]),
            "SetOverlayWidthInMeters": ctypes.CFUNCTYPE(c_int, u64, c_float)(
                ov_arr[ov_idx["SetOverlayWidthInMeters"]]
            ),
            "SetOverlayInputMethod": ctypes.CFUNCTYPE(c_int, u64, c_int)(
                ov_arr[ov_idx["SetOverlayInputMethod"]]
            ),
            "SetOverlayMouseScale": ctypes.CFUNCTYPE(c_int, u64, p_vec2)(
                ov_arr[ov_idx["SetOverlayMouseScale"]]
            ),
            "SetOverlayFlag": ctypes.CFUNCTYPE(c_int, u64, c_int, c_bool)(ov_arr[ov_idx["SetOverlayFlag"]]),
            "IsOverlayVisible": ctypes.CFUNCTYPE(c_bool, u64)(ov_arr[ov_idx["IsOverlayVisible"]]),
            "ShowDashboard": ctypes.CFUNCTYPE(None, c_char_p)(ov_arr[ov_idx["ShowDashboard"]]),
            "PollNextOverlayEvent": ctypes.CFUNCTYPE(c_bool, u64, p_ev, u32)(
                ov_arr[ov_idx["PollNextOverlayEvent"]]
            ),
            "ClearOverlayTexture": ctypes.CFUNCTYPE(c_int, u64)(ov_arr[ov_idx["ClearOverlayTexture"]]),
            "SetOverlayTexture": ctypes.CFUNCTYPE(c_int, u64, p_tex)(ov_arr[ov_idx["SetOverlayTexture"]]),
            "SetOverlayFromFile": ctypes.CFUNCTYPE(c_int, u64, c_char_p)(
                ov_arr[ov_idx["SetOverlayFromFile"]]
            ),
        }

        # 3) Optional IVRCompositor -> initialize double-buffered Vulkan GPU texture uploader
        req_comp = {"GetVulkanInstanceExtensionsRequired", "GetVulkanDeviceExtensionsRequired"}
        if comp_ver and req_comp.issubset(comp_idx):
            comp_err = ctypes.c_int(0)
            comp_ptr = lib.VR_GetGenericInterface(
                f"FnTable:{comp_ver}".encode("ascii"), ctypes.byref(comp_err)
            )
            if comp_ptr and comp_err.value == 0:
                comp_arr = (ctypes.c_void_p * (max(comp_idx.values()) + 1)).from_address(comp_ptr)
                get_inst_exts = ctypes.CFUNCTYPE(u32, c_char_p, u32)(
                    comp_arr[comp_idx["GetVulkanInstanceExtensionsRequired"]]
                )
                get_dev_exts = ctypes.CFUNCTYPE(u32, vp, c_char_p, u32)(
                    comp_arr[comp_idx["GetVulkanDeviceExtensionsRequired"]]
                )
                buf = ctypes.create_string_buffer(4096)
                get_inst_exts(buf, 4096)
                inst_ext_str = buf.value.decode("utf-8", errors="ignore")
                if not self.vk.init(
                    PANEL_WIDTH,
                    PANEL_HEIGHT,
                    inst_ext_str,
                    self._sys["GetOutputDevice"],
                    get_dev_exts,
                ):
                    log.warning("Vulkan uploader unavailable; falling back to rolling PNG files")

        self._lib = lib
        self._connected = True
        self._vrserver_pid = ovr.find_vrserver_pid()
        if not self.create_dashboard_overlay():
            self.shutdown()
            return False
        return True

    def create_dashboard_overlay(self) -> bool:
        if not self._connected:
            return False
        main = ctypes.c_uint64(0)
        thumb = ctypes.c_uint64(0)
        rc = self._ov["CreateDashboardOverlay"](
            DASHBOARD_KEY.encode("utf-8"),
            DASHBOARD_NAME.encode("utf-8"),
            ctypes.byref(main),
            ctypes.byref(thumb),
        )
        if rc != ovr.VROVERLAY_ERROR_NONE:
            log.warning("CreateDashboardOverlay failed: %d", rc)
            return False
        self.main_handle = main
        self.thumb_handle = thumb
        self._ov["SetOverlayWidthInMeters"](main, ctypes.c_float(PANEL_WIDTH_METERS))
        self._ov["SetOverlayInputMethod"](main, ovr.VROVERLAY_INPUT_METHOD_MOUSE)
        scale = ovr.HmdVector2_t((ctypes.c_float * 2)(float(PANEL_WIDTH), float(PANEL_HEIGHT)))
        self._ov["SetOverlayMouseScale"](main, ctypes.byref(scale))
        self._ov["SetOverlayFlag"](main, ovr.VROVERLAY_FLAG_ENABLE_CONTROL_BAR_CLOSE, True)
        self._ov["SetOverlayFlag"](main, ovr.VROVERLAY_FLAG_SEND_VR_SMOOTH_SCROLL_EVENTS, True)

        icon = service.find_icon_path()
        if icon and thumb.value:
            self._ov["SetOverlayFromFile"](thumb, str(icon).encode("utf-8"))
        return True

    def ensure_overlay(self) -> bool:
        """Self-heal the dashboard overlay if SteamVR recreated vrdashboard/vrcompositor."""
        if not self._connected:
            return False
        found = ctypes.c_uint64(0)
        rc = self._ov["FindOverlay"](DASHBOARD_KEY.encode("utf-8"), ctypes.byref(found))
        if rc == ovr.VROVERLAY_ERROR_NONE and self.main_handle.value and found.value == self.main_handle.value:
            return False

        log.info("Dashboard overlay missing or replaced (rc=%d); recreating", rc)
        if self.main_handle.value:
            self._ov["ClearOverlayTexture"](self.main_handle)
            if self.thumb_handle.value:
                self._ov["ClearOverlayTexture"](self.thumb_handle)
            self._ov["DestroyOverlay"](self.main_handle)
        self.main_handle = ctypes.c_uint64(0)
        self.thumb_handle = ctypes.c_uint64(0)
        return self.create_dashboard_overlay()

    def is_visible(self) -> bool:
        return self._connected and bool(self.main_handle.value) and bool(
            self._ov["IsOverlayVisible"](self.main_handle)
        )

    def show_dashboard(self) -> None:
        if self._connected and self.main_handle.value:
            self._ov["ShowDashboard"](DASHBOARD_KEY.encode("utf-8"))

    def submit_panel_rgba(self, rgba_bytes: bytes) -> int:
        if not self._connected or not self.main_handle.value or not self.vk.ready:
            return -1
        return self.vk.upload_and_submit(self.main_handle, rgba_bytes, self._ov["SetOverlayTexture"])

    def set_panel_file(self, path: Path) -> int:
        if not self._connected or not self.main_handle.value:
            return -1
        return int(self._ov["SetOverlayFromFile"](self.main_handle, str(path).encode("utf-8")))

    def poll_events(self) -> tuple[bool, bool, bool, list[tuple[str, float, float]]]:
        """Poll SteamVR system and overlay events.

        Returns ``(vr_quit, overlay_closed, overlay_shown, pointer_events)``.
        """
        vr_quit = False
        overlay_closed = False
        overlay_shown = False
        pointer: list[tuple[str, float, float]] = []
        if not self._connected:
            return vr_quit, overlay_closed, overlay_shown, pointer

        ev = ovr.VREvent_t()
        ev_size = ctypes.sizeof(ovr.VREvent_t)

        while self._sys["PollNextEvent"](ctypes.byref(ev), ev_size):
            if ev.eventType == ovr.VREVENT_QUIT:
                vr_quit = True

        if self.main_handle.value:
            while self._ov["PollNextOverlayEvent"](self.main_handle, ctypes.byref(ev), ev_size):
                et = ev.eventType
                if et == ovr.VREVENT_MOUSE_MOVE:
                    pointer.append(("move", float(ev.data.mouse.x), float(PANEL_HEIGHT - ev.data.mouse.y)))
                elif et == ovr.VREVENT_MOUSE_BUTTON_DOWN and ev.data.mouse.button == ovr.VRMOUSE_BUTTON_LEFT:
                    pointer.append(("down", float(ev.data.mouse.x), float(PANEL_HEIGHT - ev.data.mouse.y)))
                elif et == ovr.VREVENT_MOUSE_BUTTON_UP and ev.data.mouse.button == ovr.VRMOUSE_BUTTON_LEFT:
                    pointer.append(("up", float(ev.data.mouse.x), float(PANEL_HEIGHT - ev.data.mouse.y)))
                elif et == ovr.VREVENT_FOCUS_LEAVE:
                    pointer.append(("leave", 0.0, 0.0))
                elif et in (ovr.VREVENT_SCROLL_SMOOTH, ovr.VREVENT_SCROLL_DISCRETE):
                    pointer.append(("scroll", float(ev.data.scroll.xdelta), float(ev.data.scroll.ydelta)))
                elif et == ovr.VREVENT_OVERLAY_SHOWN:
                    overlay_shown = True
                elif et == ovr.VREVENT_OVERLAY_CLOSED:
                    overlay_closed = True

        if vr_quit:
            self._sys["AcknowledgeQuit_Exiting"]()
        return vr_quit, overlay_closed, overlay_shown, pointer

    def shutdown(self) -> None:
        if not self._connected:
            self.vk.destroy()
            return
        try:
            if self.main_handle.value:
                self._ov["ClearOverlayTexture"](self.main_handle)
                if self.thumb_handle.value:
                    self._ov["ClearOverlayTexture"](self.thumb_handle)
                self._ov["DestroyOverlay"](self.main_handle)
            self.main_handle = ctypes.c_uint64(0)
            self.thumb_handle = ctypes.c_uint64(0)
            # Let vrcompositor drop texture references cleanly before VR_ShutdownInternal
            time.sleep(SHUTDOWN_WAIT_S)
            if self._lib is not None:
                self._lib.VR_ShutdownInternal()
            # OpenVR requires Vulkan resources to be destroyed AFTER VR_ShutdownInternal
            self.vk.destroy()
        finally:
            self._connected = False
            self._lib = None


class QtOverlayHost:
    """Hosts ``MainWindow`` offscreen, composites popups, and forwards OpenVR input."""

    def __init__(self, auto_start_about: bool = True) -> None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication

        from .ui.app import MainWindow
        from .ui.widgets import STYLESHEET

        self.app = QApplication.instance() or QApplication(["fbats-overlay"])
        self.app.setStyleSheet(STYLESHEET)
        self.win = MainWindow(auto_start_about=auto_start_about)
        self.win.setFixedSize(PANEL_WIDTH, PANEL_HEIGHT)
        self.win.show()
        self.app.processEvents()

        self._pressed_widget = None
        self._hovered_widget = None
        self._last_pos = (PANEL_WIDTH / 2.0, PANEL_HEIGHT / 2.0)
        self._button_down = False
        self._last_rgba: bytes | None = None
        self._file_seq = 0
        self._recent_files: list[Path] = []
        self._shm = _shm_dir()

    def _hit_target(self, x: float, y: float):
        from PySide6.QtCore import QPoint

        popup = self.app.activePopupWidget()
        if popup is not None and popup.isVisible():
            win_global = self.win.mapToGlobal(QPoint(int(round(x)), int(round(y))))
            pop_local = popup.mapFromGlobal(win_global)
            if popup.rect().contains(pop_local):
                child = popup.childAt(pop_local) or popup
                return child, child.mapFromGlobal(win_global), win_global
        pt = QPoint(int(round(x)), int(round(y)))
        child = self.win.childAt(pt) or self.win
        return child, child.mapFrom(self.win, pt), self.win.mapToGlobal(pt)

    def _update_hover(self, target, local, gpos) -> bool:
        from PySide6.QtCore import QEvent, QPointF
        from PySide6.QtGui import QEnterEvent

        if target is self._hovered_widget:
            return False
        if self._hovered_widget is not None:
            try:
                self.app.sendEvent(self._hovered_widget, QEvent(QEvent.Leave))
            except RuntimeError:
                pass
        self._hovered_widget = target
        if target is not None:
            try:
                self.app.sendEvent(target, QEnterEvent(QPointF(local), QPointF(local), QPointF(gpos)))
            except RuntimeError:
                pass
        return True

    def handle_pointer_events(self, events: list[tuple[str, float, float]]) -> bool:
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QMouseEvent, QWheelEvent

        dirty = False
        for kind, a, b in events:
            if kind == "move":
                self._last_pos = (a, b)
                if self._button_down and self._pressed_widget is not None:
                    target = self._pressed_widget
                    gpos = self.win.mapToGlobal(QPoint(int(round(a)), int(round(b))))
                    local = target.mapFromGlobal(gpos)
                    ev = QMouseEvent(
                        QEvent.MouseMove, QPointF(local), QPointF(gpos),
                        Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
                    )
                    self.app.sendEvent(target, ev)
                    dirty = True
                else:
                    target, local, gpos = self._hit_target(a, b)
                    if self._update_hover(target, local, gpos):
                        dirty = True
                    ev = QMouseEvent(
                        QEvent.MouseMove, QPointF(local), QPointF(gpos),
                        Qt.NoButton, Qt.NoButton, Qt.NoModifier,
                    )
                    self.app.sendEvent(target, ev)
            elif kind == "down":
                self._last_pos = (a, b)
                self._button_down = True
                popup = self.app.activePopupWidget()
                target, local, gpos = self._hit_target(a, b)
                if popup is not None and popup.isVisible() and target.window() is not popup:
                    popup.close()
                self._update_hover(target, local, gpos)
                w = target
                accepted_widget = target
                while w is not None:
                    w_local = w.mapFromGlobal(gpos)
                    ev = QMouseEvent(
                        QEvent.MouseButtonPress, QPointF(w_local), QPointF(gpos),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
                    )
                    self.app.sendEvent(w, ev)
                    if ev.isAccepted():
                        accepted_widget = w
                        break
                    w = w.parentWidget()
                self._pressed_widget = accepted_widget
                self.app.processEvents()
                dirty = True
            elif kind == "up":
                self._last_pos = (a, b)
                self._button_down = False
                target = self._pressed_widget
                if target is not None:
                    gpos = self.win.mapToGlobal(QPoint(int(round(a)), int(round(b))))
                    local = target.mapFromGlobal(gpos)
                else:
                    target, local, gpos = self._hit_target(a, b)
                self._pressed_widget = None
                ev = QMouseEvent(
                    QEvent.MouseButtonRelease, QPointF(local), QPointF(gpos),
                    Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
                )
                self.app.sendEvent(target, ev)
                self.app.processEvents()
                dirty = True
            elif kind == "leave":
                self._button_down = False
                self._pressed_widget = None
                if self._update_hover(None, QPoint(0, 0), QPoint(0, 0)):
                    dirty = True
            elif kind == "scroll":
                lx, ly = self._last_pos
                target, _local, gpos = self._hit_target(lx, ly)
                px_delta = QPoint(int(round(a * 120)), int(round(b * 120)))
                ang_delta = QPoint(int(round(a * 120)), int(round(b * 120)))
                w = target
                while w is not None:
                    w_local = w.mapFromGlobal(gpos)
                    ev = QWheelEvent(
                        QPointF(w_local), QPointF(gpos), px_delta, ang_delta,
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
                    )
                    self.app.sendEvent(w, ev)
                    if ev.isAccepted():
                        break
                    w = w.parentWidget()
                dirty = True

        if dirty:
            self.app.processEvents()
            self._align_popup()
        return dirty

    def _align_popup(self) -> None:
        """Keep QComboBox popups aligned inside our 1280x860 panel.

        Qt's ``offscreen`` platform plugin reports a fixed 800x800 screen, which causes
        ``QComboBox::showPopup()`` on the right half of the panel to clamp horizontally
        to the left. Re-anchor the popup directly under its combo box within panel bounds.
        """
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QComboBox

        popup = self.app.activePopupWidget()
        if popup is None or not popup.isVisible():
            return
        cb = popup.parentWidget()
        if not isinstance(cb, QComboBox):
            return
        win_origin = self.win.mapToGlobal(QPoint(0, 0))
        below = cb.mapToGlobal(QPoint(0, cb.height()))
        y = below.y()
        if y + popup.height() > win_origin.y() + PANEL_HEIGHT:
            y = max(win_origin.y(), cb.mapToGlobal(QPoint(0, 0)).y() - popup.height())
        max_x = win_origin.x() + PANEL_WIDTH - popup.width()
        x = max(win_origin.x(), min(below.x(), max_x))
        if popup.pos() != QPoint(x, y):
            popup.move(x, y)
            self.app.processEvents()

    def _grab_pixmap(self):
        from PySide6.QtGui import QPainter

        self.app.processEvents()
        self._align_popup()
        pm = self.win.grab()
        popup = self.app.activePopupWidget()
        if popup is not None and popup.isVisible():
            pop_pm = popup.grab()
            offset = self.win.mapFromGlobal(popup.mapToGlobal(popup.rect().topLeft()))
            painter = QPainter(pm)
            painter.drawPixmap(offset, pop_pm)
            painter.end()
        return pm

    def render_rgba(self) -> bytes:
        from PySide6.QtGui import QImage

        img = self._grab_pixmap().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        w, h = img.width(), img.height()
        row_bytes = w * 4
        bpl = img.bytesPerLine()
        raw = memoryview(img.constBits())
        if bpl == row_bytes:
            return raw[: row_bytes * h].tobytes()
        return b"".join(raw[y * bpl : y * bpl + row_bytes].tobytes() for y in range(h))

    def render_to_file(self) -> Path:
        """Fallback renderer using unique rolling filenames so OpenVR never serves stale cache."""
        pm = self._grab_pixmap()
        self._file_seq += 1
        target = self._shm / f"fbats-overlay-{self._file_seq}.png"
        tmp = self._shm / f"fbats-overlay-{self._file_seq}.tmp.png"
        pm.save(str(tmp), "PNG", 100)
        os.replace(tmp, target)
        self._recent_files.append(target)
        while len(self._recent_files) > 3:
            old = self._recent_files.pop(0)
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass
        return target

    def submit_frame(self, vr: OpenVROverlaySession, *, force: bool = False) -> bool:
        if vr.vk_ready:
            rgba = self.render_rgba()
            if not force and rgba == self._last_rgba:
                return True
            rc = vr.submit_panel_rgba(rgba)
            if rc == ovr.VROVERLAY_ERROR_NONE:
                self._last_rgba = rgba
                return True
            log.warning("Vulkan SetOverlayTexture failed (rc=%d); falling back to PNG", rc)
        path = self.render_to_file()
        return vr.set_panel_file(path) == ovr.VROVERLAY_ERROR_NONE

    def cleanup(self) -> None:
        self.win.close()
        self.app.processEvents()
        for p in self._recent_files:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        self._recent_files.clear()


def run_overlay(show_on_start: bool = False) -> int:
    """Run the FBaTs SteamVR dashboard overlay until closed or SteamVR exits."""
    lock = _InstanceLock()
    existing_pid = lock.acquire()
    if existing_pid is not None:
        if is_launched_by_systemd():
            log.info("Overlay already running (pid=%d); systemd instance exiting quietly", existing_pid)
            return EXIT_USER_QUIT
        if existing_pid > 0:
            try:
                os.kill(existing_pid, signal.SIGUSR1)
            except OSError:
                pass
        return 0

    stop_requested = False
    show_requested = show_on_start

    def _on_stop(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True

    def _on_show(_signum, _frame):
        nonlocal show_requested
        show_requested = True

    signal.signal(signal.SIGTERM, _on_stop)
    signal.signal(signal.SIGINT, _on_stop)
    signal.signal(signal.SIGUSR1, _on_show)

    vr = OpenVROverlaySession()
    host: QtOverlayHost | None = None
    exit_code = 0

    try:
        # Wait for SteamVR without starting it automatically
        while not stop_requested:
            if vr.connect():
                break
            for _ in range(6):
                if stop_requested:
                    return 0
                time.sleep(0.5)

        if stop_requested:
            return 0

        host = QtOverlayHost()
        host.submit_frame(vr, force=True)
        if show_requested:
            show_requested = False
            vr.show_dashboard()

        def _boottime() -> float:
            if hasattr(time, "CLOCK_BOOTTIME"):
                return time.clock_gettime(time.CLOCK_BOOTTIME)
            return time.monotonic()

        last_health = time.monotonic()
        last_render = time.monotonic()
        sleep_offset = _boottime() - time.monotonic()
        animate_until = 0.0
        dirty = False

        while not stop_requested:
            if not vr.vrserver_alive():
                log.info("vrserver exited; shutting down overlay")
                break

            now = time.monotonic()
            cur_offset = _boottime() - now
            if cur_offset - sleep_offset >= 10.0:
                log.info(
                    "System resume detected after %.0fs sleep; refreshing SteamVR overlay",
                    cur_offset - sleep_offset,
                )
                vr.ensure_overlay()
                host.win.refresh()
                host.submit_frame(vr, force=True)
                last_health = now
                last_render = now
                dirty = False
            sleep_offset = cur_offset

            if show_requested:
                show_requested = False
                if vr.ensure_overlay():
                    host.submit_frame(vr, force=True)
                vr.show_dashboard()
                dirty = True

            if now - last_health >= HEALTH_CHECK_S:
                last_health = now
                if vr.ensure_overlay():
                    host.submit_frame(vr, force=True)

            vr_quit, ov_closed, ov_shown, pointer = vr.poll_events()
            if vr_quit:
                log.info("Received VREvent_Quit from SteamVR")
                break
            if ov_closed:
                log.info("Overlay closed from SteamVR dashboard control bar")
                exit_code = EXIT_USER_QUIT
                break
            if ov_shown:
                host.win.refresh()
                dirty = True

            if pointer and host.handle_pointer_events(pointer):
                dirty = True
                animate_until = max(animate_until, now + 0.25)

            visible = vr.is_visible()
            if visible:
                host.app.processEvents()
                if dirty or now < animate_until or (now - last_render >= 1.0):
                    host.submit_frame(vr)
                    last_render = now
                    dirty = False
                time.sleep(OPEN_POLL_S)
            else:
                time.sleep(CLOSED_POLL_S)
    finally:
        vr.shutdown()
        if host is not None:
            host.cleanup()
        lock.release()

    return exit_code
