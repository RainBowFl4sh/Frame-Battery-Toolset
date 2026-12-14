"""Command-line interface for Frame Battery Toolset (FBaTs)."""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path

from . import __app_name__, __version__, config


def cmd_status(_args) -> int:
    from .battery import open_battery
    from .charge_control import controller_for
    from .health import summarize
    from .storage import Storage

    try:
        bat = open_battery()
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    r = bat.read()
    s = config.load()
    design = s.design_capacity_override_mah or r.charge_full_design_mah
    storage = Storage()
    try:
        h = summarize(storage, design, r.kernel_health_percent)
    finally:
        storage.close()
    ctrl = controller_for(bat)
    from . import openvr_bridge

    out = {
        "version": __version__,
        "battery": bat.name,
        "reading": r.to_dict(),
        "charge_control_method": ctrl.method,
        "charge_control_node": getattr(ctrl, "control_path", None).name if hasattr(ctrl, "control_path") else None,
        "vr_batteries": openvr_bridge.read_vr_batteries(),
        "health": h.__dict__,
        "settings": s.to_dict(),
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_test_notify(args) -> int:
    from .notify import Kind, Message, Notifier

    s = config.load()
    ch = config.Channels(sound=args.sound, desktop=args.desktop, haptics=args.haptics)
    if not (args.sound or args.desktop or args.haptics):
        ch = s.channels
    kind = Kind(args.kind)
    res = Notifier(s).send(Message(kind, "Test notification", f"Type: {kind.value}"), ch)
    print(json.dumps(res))
    return 0 if all(res.values()) else 1


def cmd_check_update(_args) -> int:
    from .updater import check_latest, compare_versions

    rel, err = check_latest()
    if err:
        print(f"Update check failed: {err}", file=sys.stderr)
        return 1
    assert rel is not None
    cmp = compare_versions(rel.version, __version__)
    out = {
        "installed": __version__,
        "latest": rel.version,
        "update_available": cmp > 0,
        "url": rel.html_url,
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_add_to_steam(args) -> int:
    from .service import find_icon_path
    from .steam_shortcut import add_to_steam

    exe = args.exe or shutil.which("fbats") or str(Path.home() / ".local/bin/fbats")
    icon = args.icon or (str(p) if (p := find_icon_path()) else None)
    updated = add_to_steam(exe=exe, icon=icon)
    if updated:
        print(f"Added {__app_name__} to Steam ({len(updated)} profile(s)). Restart Steam to see it in your Library.")
        return 0
    print("No Steam user profile found yet (launch Steam once, then run: fbats add-to-steam).")
    return 0


def cmd_remove_from_steam(_args) -> int:
    from .steam_shortcut import remove_from_steam

    updated = remove_from_steam()
    if updated:
        print(f"Removed {__app_name__} from Steam ({len(updated)} profile(s)).")
    else:
        print(f"No Steam shortcut for {__app_name__} found.")
    return 0


def cmd_uninstall(args) -> int:
    from .service import uninstall_user_install

    removed, system_pkg = uninstall_user_install(purge_data=args.purge)
    if removed:
        print(f"Uninstalled {__app_name__}:")
        for item in removed:
            print(f"  - {item}")
    else:
        print(f"No user installation of {__app_name__} found.")
    if not args.purge:
        print("Battery history was kept in ~/.local/share/fbats (run 'fbats uninstall --purge' to delete it too).")
    print("If you installed the udev rule, remove it with: sudo rm -f /etc/udev/rules.d/90-fbats.rules")
    if system_pkg:
        print("System package detected at /usr/bin/fbats – remove it with: sudo pacman -R fbats")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fbats", description=f"{__app_name__} (FBaTs) – battery monitor & charge limiter")
    p.add_argument("--version", action="version", version=f"{__app_name__} {__version__}")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--simulate", action="store_true", help="Use a simulated battery (for development/testing)")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("ui", help="Launch the standalone desktop graphical interface")
    ov = sub.add_parser("overlay", help="Run the SteamVR dashboard taskbar panel")
    ov.add_argument("--show", action="store_true", help="Open the dashboard panel immediately on start")
    sub.add_parser("daemon", help="Start the background monitoring daemon")
    sub.add_parser("status", help="Print current battery & health status as JSON")
    sub.add_parser("check-update", help="Check GitHub for a newer release")

    a = sub.add_parser("add-to-steam", help="Register FBaTs as a Non-Steam shortcut in Steam")
    a.add_argument("--exe", default=None, help="Override path to the fbats executable")
    a.add_argument("--icon", default=None, help="Override path to the app icon")
    sub.add_parser("remove-from-steam", help="Remove FBaTs from Steam shortcuts")

    u = sub.add_parser("uninstall", help="Uninstall FBaTs cleanly from any directory")
    u.add_argument("--purge", action="store_true", help="Also delete saved settings and battery history")

    t = sub.add_parser("test-notify", help="Send a test notification")
    t.add_argument("--kind", choices=["full", "limit", "low", "test"], default="test")
    t.add_argument("--sound", action="store_true")
    t.add_argument("--desktop", action="store_true")
    t.add_argument("--haptics", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.simulate:
        import os

        os.environ["FBATS_SIMULATE"] = "1"

    if args.cmd == "daemon":
        from .daemon import Daemon

        Daemon().run()
        return 0
    if args.cmd == "overlay":
        from .vr_overlay import run_overlay

        return run_overlay(show_on_start=args.show)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "test-notify":
        return cmd_test_notify(args)
    if args.cmd == "check-update":
        return cmd_check_update(args)
    if args.cmd == "add-to-steam":
        return cmd_add_to_steam(args)
    if args.cmd == "remove-from-steam":
        return cmd_remove_from_steam(args)
    if args.cmd == "uninstall":
        return cmd_uninstall(args)

    # Default launch (`fbats` with no subcommand, e.g. from SteamVR "+" launcher):
    # If SteamVR is running, open/show the SteamVR dashboard panel instead of a second window.
    if args.cmd is None:
        import os

        if os.environ.get("FBATS_FORCE_WINDOW") != "1":
            from . import openvr_bridge, vr_overlay

            if openvr_bridge.find_vrserver_pid() is not None and openvr_bridge.find_openvr_lib():
                if vr_overlay.signal_running_overlay():
                    return 0
                if openvr_bridge.find_openvr_header():
                    return vr_overlay.run_overlay(show_on_start=True)

    from .ui.app import main as ui_main

    return ui_main()


if __name__ == "__main__":
    sys.exit(main())
