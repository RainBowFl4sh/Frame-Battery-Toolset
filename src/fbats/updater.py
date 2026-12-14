"""GitHub update checker, package installer, changelog formatter, and author avatar cache."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from . import __github_id__, __repo__, __version__
from .config import Settings, cache_dir

log = logging.getLogger(__name__)

_USER_AGENT = f"fbats/{__version__}"
_PRE_RANK = {"a": -3, "alpha": -3, "b": -2, "beta": -2, "rc": -1}
_FREQ_SECONDS = {
    "every_start": 0,
    "daily": 86400,
    "weekly": 7 * 86400,
    "monthly": 30 * 86400,
}

# Fallback changelog text if CHANGELOG.md cannot be located on disk
_EMBEDDED_CHANGELOG = """# Changelog

## 1.0a

### New
- **Battery health & wear estimation (AccuBattery-style)**: integrates charge current over time (Coulomb counting)
  during each charge session to estimate remaining battery capacity, health percentage, charge cycles, and
  SoC-weighted wear cycles
- **Automatic charge limit (default 80%, toggleable)**: stops charging at a configurable limit (50–100%) with
  hysteresis via `charge_control_end_threshold`, `charge_behaviour`, `input_suspend`, or `charging_enabled`
- **Charge-complete & low-battery alerts (both toggleable)**: notifies you to unplug at 80% (configurable) and
  warns early at 20% (configurable)
- **Background service & startup controls (enabled by default)**: toggle automatic startup with Steam Frame and
  pause/resume background monitoring directly from the Settings tab
- **Individually switchable notification channels (all enabled by default)**: freely combine **Headset audio**
  (PipeWire / PulseAudio with volume slider), **Push notification** (D-Bus / `notify-send`), and **Controller
  vibration** (`evdev` force-feedback with strength slider), each with a built-in Test button
- **Statistics tab & charging graph**: live and historical charge curves showing battery level (%) and charging
  power (W), automatic slowdown detection, per-range durations (0–50%, 50–80%, 80–100%), 24-hour timeline, and
  full session history
- **About tab & update checker**: author profile card, GitHub/Releases/Issues/Donation links, automatic and manual
  GitHub update checks with release-feed fallback, and built-in changelog viewer
- **Steam integration, custom FBaTs icon & one-command uninstall**: installs a clean minimalist Frame + Bat +
  Battery app icon, automatically registers FBaTs in Steam during installation, and supports clean uninstallation
  from any directory via `fbats uninstall`
- **SteamOS & Arch packaging**: user-space installer (`install.sh`) for read-only SteamOS root filesystems, Arch
  `PKGBUILD`, `systemd --user` service, `udev` rules, and desktop launcher
"""


def platform_label() -> str:
    sys_name = platform.system() or "Linux"
    arch = platform.machine().lower()
    arch_map = {"aarch64": "ARM64", "arm64": "ARM64", "x86_64": "x64", "amd64": "x64"}
    return f"{sys_name} {arch_map.get(arch, arch or 'unknown')}"


def parse_version(raw: str) -> tuple[tuple[int, ...], int, int]:
    """Parse version strings like '1.0a', 'v1.0.1', '1.0b2', '1.0' into a sortable key.

    Pre-releases sort below the matching final release: 1.0a < 1.0b < 1.0rc1 < 1.0 < 1.0.1.
    """
    m = re.search(r"(\d+(?:\.\d+)*)(?:\s*[-.]?\s*(alpha|beta|rc|a|b)(\d*))?", raw.strip(), re.I)
    if not m:
        return ((0,), -99, 0)
    nums = tuple(int(p) for p in m.group(1).split("."))
    while len(nums) > 1 and nums[-1] == 0:
        nums = nums[:-1]
    pre_tag = (m.group(2) or "").lower()
    pre_rank = _PRE_RANK.get(pre_tag, 0)
    pre_num = int(m.group(3)) if m.group(3) else (1 if pre_tag else 0)
    return (nums, pre_rank, pre_num)


def compare_versions(a: str, b: str) -> int:
    pa, pb = parse_version(a), parse_version(b)
    return (pa > pb) - (pa < pb)


def extract_version(raw: str) -> str:
    m = re.search(r"\d+(?:\.\d+)*(?:(?:alpha|beta|rc|a|b)\d*)?", raw.strip(), re.I)
    return m.group(0) if m else raw.strip().lstrip("vV")


@dataclass
class ReleaseInfo:
    version: str
    html_url: str
    asset_url: str = ""
    asset_name: str = ""
    checksum_url: str = ""
    notes: str = ""


def is_check_due(settings: Settings, checked_this_session: bool, now: float | None = None) -> bool:
    if not settings.update_check:
        return False
    interval = _FREQ_SECONDS.get(settings.update_frequency, _FREQ_SECONDS["monthly"])
    if interval == 0:
        return not checked_this_session
    now = time.time() if now is None else now
    last = settings.update_last_check
    return last <= 0 or (now - last >= interval) or (last > now)


def _http_get(url: str, accept: str = "application/json", timeout: float = 8.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


def _parse_atom_latest(xml_bytes: bytes, repo: str) -> ReleaseInfo | None:
    root = ET.fromstring(xml_bytes)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entry = root.find("a:entry", ns)
    if entry is None:
        return None
    link_el = entry.find("a:link", ns)
    href = link_el.attrib.get("href", f"https://github.com/{repo}/releases") if link_el is not None else ""
    title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
    tag = href.rstrip("/").rsplit("/", 1)[-1] if "/releases/tag/" in href else title
    version = extract_version(tag or title)
    if not version:
        return None
    return ReleaseInfo(
        version=version,
        html_url=href or f"https://github.com/{repo}/releases",
        asset_url=f"https://github.com/{repo}/archive/refs/tags/{tag}.tar.gz" if tag else "",
        asset_name=f"fbats-{version}.tar.gz" if tag else "",
    )


def _pick_assets(data: dict, version: str) -> tuple[str, str, str]:
    assets = data.get("assets") or []
    wheel = next((a for a in assets if str(a.get("name", "")).endswith(".whl")), None)
    tarball = next((a for a in assets if str(a.get("name", "")).endswith(".tar.gz")), None)
    chosen = wheel or tarball
    checksum_url = ""
    if chosen:
        cname = str(chosen.get("name", ""))
        for a in assets:
            aname = str(a.get("name", "")).lower()
            if aname == f"{cname.lower()}.sha256" or "sha256" in aname or "checksum" in aname:
                checksum_url = str(a.get("browser_download_url", ""))
                break
        return str(chosen.get("browser_download_url", "")), cname, checksum_url
    tb_url = str(data.get("tarball_url") or "")
    return tb_url, f"fbats-{version}.tar.gz" if tb_url else "", ""


def check_latest(repo: str = __repo__, timeout: float = 8.0) -> tuple[ReleaseInfo | None, str | None]:
    """Query GitHub for the latest release. Falls back to the Atom feed when rate-limited."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        raw = _http_get(api_url, accept="application/vnd.github+json", timeout=timeout)
        data = json.loads(raw.decode("utf-8"))
        tag = str(data.get("tag_name") or data.get("name") or "")
        version = extract_version(tag)
        if not version:
            return None, "the latest release has no version number"
        asset_url, asset_name, checksum_url = _pick_assets(data, version)
        return ReleaseInfo(
            version=version,
            html_url=str(data.get("html_url") or f"https://github.com/{repo}/releases/latest"),
            asset_url=asset_url,
            asset_name=asset_name,
            checksum_url=checksum_url,
            notes=str(data.get("body") or ""),
        ), None
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, "no release published yet"
        if exc.code in (403, 429):
            try:
                atom = _http_get(f"https://github.com/{repo}/releases.atom",
                                 accept="application/atom+xml", timeout=timeout)
                rel = _parse_atom_latest(atom, repo)
                if rel:
                    return rel, None
                return None, "no release published yet"
            except Exception:  # noqa: BLE001
                return None, "GitHub's request limit for your network is used up – try again in an hour"
        return None, f"GitHub answered with error {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, "no connection to GitHub"
    except (ValueError, KeyError) as exc:
        log.warning("Invalid release metadata: %s", exc)
        return None, "could not read release information"


def _verify_sha256(pkg_path: Path, checksum_url: str, timeout: float = 10.0) -> bool:
    text = _http_get(checksum_url, accept="text/plain", timeout=timeout).decode("utf-8", errors="ignore")
    expected: str | None = None
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        if len(parts) == 1 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            expected = parts[0].lower()
            break
        if len(parts) >= 2 and pkg_path.name in parts[-1] and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            expected = parts[0].lower()
            break
    if not expected:
        return True
    actual = hashlib.sha256(pkg_path.read_bytes()).hexdigest().lower()
    return actual == expected


def _in_writable_venv() -> bool:
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    return in_venv and os.access(sys.prefix, os.W_OK)


def install_release(rel: ReleaseInfo, timeout: float = 60.0) -> tuple[bool, str, Path | None]:
    """Download a release package and install it into the active user venv if writable."""
    if not rel.asset_url:
        return False, "the release has no downloadable package", None
    dl_dir = cache_dir() / "updates"
    dl_dir.mkdir(parents=True, exist_ok=True)
    name = rel.asset_name or f"fbats-{rel.version}.tar.gz"
    pkg_path = dl_dir / name
    try:
        data = _http_get(rel.asset_url, accept="application/octet-stream", timeout=timeout)
        tmp = pkg_path.with_suffix(pkg_path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, pkg_path)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return False, f"could not download update ({exc})", None

    if rel.checksum_url:
        try:
            if not _verify_sha256(pkg_path, rel.checksum_url):
                pkg_path.unlink(missing_ok=True)
                return False, "the download is damaged (checksum mismatch)", None
        except Exception as exc:  # noqa: BLE001
            log.warning("Checksum verification skipped: %s", exc)

    if not _in_writable_venv():
        return False, "downloaded package – install manually or via your package manager", pkg_path

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--upgrade", "--no-deps", str(pkg_path)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode == 0:
            return True, f"Version {rel.version} is installed – restart the app to use it.", pkg_path
        err = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["pip failed"]
        return False, f"pip install failed: {err[0]}", pkg_path
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"install failed: {exc}", pkg_path


def avatar_cache_path() -> Path:
    return cache_dir() / "author.png"


def fetch_avatar(github_id: str = __github_id__, max_age_days: int = 7, timeout: float = 6.0) -> Path | None:
    """Return cached GitHub avatar path, downloading in the background if missing or stale."""
    path = avatar_cache_path()
    try:
        if path.exists() and (time.time() - path.stat().st_mtime) < max_age_days * 86400:
            return path
    except OSError:
        pass
    url = f"https://avatars.githubusercontent.com/u/{github_id}?s=128&v=4"
    try:
        data = _http_get(url, accept="image/png,image/*;q=0.8", timeout=timeout)
        if data:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
            return path
    except Exception as exc:  # noqa: BLE001
        log.debug("Could not fetch GitHub avatar: %s", exc)
    return path if path.exists() else None


def _strip_md_links(text: str) -> str:
    return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)


def format_changelog(markdown: str, installed_version: str = __version__) -> str:
    """Convert CHANGELOG.md into clean plain text for the About tab."""
    out: list[str] = []
    first = True
    for raw in markdown.splitlines():
        line = raw.rstrip()
        stripped = _strip_md_links(line.strip()).replace("**", "").replace("`", "")
        if stripped.startswith("## "):
            ver = stripped[3:].strip()
            if not first:
                out.append("")
            suffix = "  (installed)" if extract_version(ver) == installed_version else ""
            out.append(f"Version {ver}{suffix}")
            first = False
        elif stripped.startswith("### "):
            out.append(f"{stripped[4:].strip()}:")
        elif stripped.startswith("- "):
            out.append(f"• {stripped[2:].strip()}")
        elif stripped and not stripped.startswith("#"):
            if out and out[-1].startswith("• "):
                out[-1] = f"{out[-1]} {stripped}"
            else:
                out.append(f"  {stripped}")
    return "\n".join(out).strip()


def load_changelog_text(installed_version: str = __version__) -> str:
    candidates = [
        Path(__file__).resolve().parents[2] / "CHANGELOG.md",
        Path(__file__).resolve().parent / "CHANGELOG.md",
    ]
    for p in candidates:
        try:
            if p.is_file():
                return format_changelog(p.read_text(encoding="utf-8"), installed_version)
        except OSError:
            continue
    return format_changelog(_EMBEDDED_CHANGELOG, installed_version)
