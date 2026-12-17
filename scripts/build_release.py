#!/usr/bin/env python3
"""Build all release deliverables for Frame Battery Toolset.

Outputs (written to ``--out``, default ``dist/release-<version>/``):
  - fbats-<version>-src.zip                 Complete source archive
  - fbats-<version>-diff-from-<prev>.zip    Only added/changed files since <prev> (when --since is set)
  - fbats-<version>-1-any.pkg.tar.zst       Prebuilt Arch Linux / SteamOS package
  - fbats-<pep440>-py3-none-any.whl         Python wheel (used by the built-in updater)
  - SHA256SUMS.txt                              SHA-256 checksums of all archives
  - RELEASE_NOTES.md                            Ready-to-paste GitHub Release notes
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCH_IMAGE = "ghcr.io/archlinux/archlinux:base-devel"


def _read_version(root: Path = ROOT) -> str:
    text = (root / "src/fbats/__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise RuntimeError("Could not find __version__ in src/fbats/__init__.py")
    return m.group(1)


def _read_repo(root: Path = ROOT) -> str:
    text = (root / "src/fbats/__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__repo__\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else "RainBowFl4sh/Frame-Battery-Toolset"


def _git(args: list[str], cwd: Path = ROOT) -> str:
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def extract_changelog_section(markdown: str, version: str) -> str:
    """Return the markdown body for a specific ``## <version>`` section of CHANGELOG.md."""
    lines = markdown.splitlines()
    in_section = False
    buf: list[str] = []
    for line in lines:
        if line.startswith("## "):
            if in_section:
                break
            if line[3:].strip().lstrip("vV") == version.lstrip("vV"):
                in_section = True
            continue
        if in_section:
            buf.append(line)
    return "\n".join(buf).strip()


def build_source_zip(out_dir: Path, version: str, ref: str = "HEAD", root: Path = ROOT) -> Path:
    dest = out_dir / f"fbats-{version}-src.zip"
    subprocess.run(
        ["git", "archive", "--format=zip", f"--prefix=fbats-{version}/", "-o", str(dest), ref],
        cwd=root,
        check=True,
    )
    return dest


def build_diff_zip(
    out_dir: Path,
    version: str,
    since_ref: str,
    target_ref: str = "HEAD",
    root: Path = ROOT,
) -> Path:
    """Build a zip containing only files added/modified since ``since_ref`` (preserving repo paths).

    If files were deleted or renamed away, a ``DELETED_FILES.txt`` manifest is added at the zip root.
    """
    raw = subprocess.check_output(
        ["git", "diff", "--name-status", "-z", "--no-renames", f"{since_ref}..{target_ref}"],
        cwd=root,
    )
    tokens = [t.decode("utf-8") for t in raw.split(b"\x00") if t]
    changed: list[str] = []
    deleted: list[str] = []
    for i in range(0, len(tokens) - 1, 2):
        status, rel_path = tokens[i], tokens[i + 1]
        if status.startswith("D"):
            deleted.append(rel_path)
        else:
            changed.append(rel_path)

    safe_prev = re.sub(r"[^A-Za-z0-9._-]", "_", since_ref)
    dest = out_dir / f"fbats-{version}-diff-from-{safe_prev}.zip"
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel_path in sorted(set(changed)):
            blob = subprocess.check_output(["git", "show", f"{target_ref}:{rel_path}"], cwd=root)
            mode_line = subprocess.check_output(
                ["git", "ls-tree", target_ref, "--", rel_path], cwd=root, text=True
            ).strip()
            mode = int(mode_line.split()[0], 8) if mode_line else 0o100644
            zi = zipfile.ZipInfo(rel_path)
            zi.external_attr = (mode & 0xFFFF) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, blob)
        if deleted:
            manifest = (
                f"# Files deleted between {since_ref} and {version}\n"
                "# Remove these files from the published repository if they exist:\n"
                + "\n".join(sorted(set(deleted)))
                + "\n"
            )
            zf.writestr("DELETED_FILES.txt", manifest.encode("utf-8"))
    return dest


def build_wheel(out_dir: Path, root: Path = ROOT) -> Path:
    build_dir = root / "build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--outdir", str(out_dir)],
        cwd=root,
        check=True,
    )
    wheels = sorted(out_dir.glob("fbats-*.whl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not wheels:
        raise RuntimeError("Wheel build produced no .whl file")
    return wheels[0]


def _build_arch_pkg_makepkg(out_dir: Path, version: str, root: Path = ROOT) -> Path:
    """Build Arch package via native makepkg (when running on Arch Linux)."""
    work = out_dir / "_makepkg_work"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    try:
        archive = subprocess.check_output(["git", "archive", "--format=tar", "HEAD"], cwd=root)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
            tf.extractall(work, filter="data")
        subprocess.run(["makepkg", "-f", "--nodeps"], cwd=work, check=True)
        pkgs = sorted(work.glob("fbats-*.pkg.tar.zst"))
        if not pkgs:
            raise RuntimeError("makepkg produced no .pkg.tar.zst")
        dest = out_dir / pkgs[0].name
        shutil.copy2(pkgs[0], dest)
        return dest
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _build_arch_pkg_docker(out_dir: Path, root: Path = ROOT) -> Path | None:
    """Build Arch package using real makepkg inside the official Arch Linux container."""
    if not shutil.which("docker"):
        return None
    if subprocess.run(["docker", "image", "inspect", ARCH_IMAGE],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        return None
    work = out_dir / "_docker_makepkg"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    try:
        archive = subprocess.check_output(["git", "archive", "--format=tar", "HEAD"], cwd=root)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
            tf.extractall(work, filter="data")
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{work.resolve()}:/work",
            ARCH_IMAGE,
            "bash", "-ec",
            "useradd -m builder && cp -a /work /tmp/build && chown -R builder:builder /tmp/build && "
            "su - builder -c 'cd /tmp/build && PACKAGER=\"Fl4sh <RainBowFl4sh@users.noreply.github.com>\" "
            "makepkg -f --nodeps' && cp /tmp/build/fbats-*.pkg.tar.zst /work/",
        ]
        subprocess.run(cmd, check=True)
        pkgs = sorted(work.glob("fbats-*.pkg.tar.zst"))
        if not pkgs:
            return None
        dest = out_dir / pkgs[0].name
        shutil.copy2(pkgs[0], dest)
        return dest
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _build_arch_pkg_python(out_dir: Path, version: str, root: Path = ROOT) -> Path:
    """Pure-Python fallback that constructs a valid pacman .pkg.tar.zst (any arch)."""
    import zstandard as zstd

    repo = _read_repo(root)
    builddate = int(time.time())
    stage = out_dir / "_arch_stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    try:
        # Mirror PKGBUILD's package() layout exactly
        lib_pkg = stage / "usr/lib/fbats/fbats"
        shutil.copytree(root / "src/fbats", lib_pkg, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(root / "CHANGELOG.md", lib_pkg / "CHANGELOG.md")

        bin_path = stage / "usr/bin/fbats"
        bin_path.parent.mkdir(parents=True, exist_ok=True)
        bin_path.write_text(
            '#!/usr/bin/env sh\n'
            'PYTHONPATH="/usr/lib/fbats${PYTHONPATH:+:$PYTHONPATH}" exec /usr/bin/python3 -m fbats "$@"\n',
            encoding="utf-8",
        )
        bin_path.chmod(0o755)

        copies = [
            (root / "packaging/systemd/fbats.service", stage / "usr/lib/systemd/user/fbats.service"),
            (root / "packaging/systemd/fbats-overlay.service", stage / "usr/lib/systemd/user/fbats-overlay.service"),
            (root / "packaging/udev/90-fbats.rules", stage / "usr/lib/udev/rules.d/90-fbats.rules"),
            (root / "packaging/fbats.desktop", stage / "usr/share/applications/fbats.desktop"),
            (root / "packaging/icons/fbats.svg", stage / "usr/share/icons/hicolor/scalable/apps/fbats.svg"),
            (root / "packaging/icons/fbats-48.png", stage / "usr/share/icons/hicolor/48x48/apps/fbats.png"),
            (root / "packaging/icons/fbats-128.png", stage / "usr/share/icons/hicolor/128x128/apps/fbats.png"),
            (root / "packaging/icons/fbats.png", stage / "usr/share/icons/hicolor/256x256/apps/fbats.png"),
            (root / "CHANGELOG.md", stage / "usr/share/doc/fbats/CHANGELOG.md"),
            (root / "LICENSE", stage / "usr/share/licenses/fbats/LICENSE"),
        ]
        for src, dst in copies:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            dst.chmod(0o644)

        entries: list[tuple[str, Path]] = []
        total_size = 0
        for dirpath, dirnames, filenames in os.walk(stage):
            dirnames.sort()
            filenames.sort()
            rel_dir = Path(dirpath).relative_to(stage)
            if str(rel_dir) != ".":
                entries.append((rel_dir.as_posix(), Path(dirpath)))
            for fn in filenames:
                fp = Path(dirpath) / fn
                entries.append((fp.relative_to(stage).as_posix(), fp))
                total_size += fp.stat().st_size

        pkginfo = "\n".join([
            f"# Generated by scripts/build_release.py ({builddate})",
            "pkgname = fbats",
            "pkgbase = fbats",
            f"pkgver = {version}-1",
            "pkgdesc = Battery monitor, 80% charge limiter, alerts, and charging statistics for the Steam Frame",
            f"url = https://github.com/{repo}",
            f"builddate = {builddate}",
            "packager = RainBowFl4sh",
            f"size = {total_size}",
            "arch = any",
            "license = MIT",
            "depend = python",
            "depend = pyside6",
            "depend = libnotify",
            "depend = pipewire-audio",
            "optdepend = python-evdev: controller rumble notifications",
            "",
        ]).encode("utf-8")
        install_bytes = (root / "fbats.install").read_bytes()

        mtree_lines = [
            "#mtree",
            "/set type=file uid=0 gid=0 mode=644",
            f"./.PKGINFO time={builddate}.0 size={len(pkginfo)} "
            f"md5digest={hashlib.md5(pkginfo).hexdigest()} sha256digest={hashlib.sha256(pkginfo).hexdigest()}",
            f"./.INSTALL time={builddate}.0 size={len(install_bytes)} "
            f"md5digest={hashlib.md5(install_bytes).hexdigest()} "
            f"sha256digest={hashlib.sha256(install_bytes).hexdigest()}",
        ]
        for rel, fp in entries:
            if fp.is_dir():
                mtree_lines.append(f"./{rel} time={builddate}.0 mode=755 type=dir")
            else:
                data = fp.read_bytes()
                mode = "755" if os.access(fp, os.X_OK) else "644"
                mtree_lines.append(
                    f"./{rel} time={builddate}.0 size={len(data)} mode={mode} "
                    f"md5digest={hashlib.md5(data).hexdigest()} sha256digest={hashlib.sha256(data).hexdigest()}"
                )
        mtree_gz = gzip.compress(("\n".join(mtree_lines) + "\n").encode("utf-8"), mtime=builddate)

        dest = out_dir / f"fbats-{version}-1-any.pkg.tar.zst"
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
            def _add_bytes(arcname: str, data: bytes, mode: int = 0o644) -> None:
                ti = tarfile.TarInfo(arcname)
                ti.size = len(data)
                ti.mode = mode
                ti.mtime = builddate
                ti.uid = ti.gid = 0
                ti.uname = ti.gname = "root"
                tf.addfile(ti, io.BytesIO(data))

            _add_bytes(".PKGINFO", pkginfo)
            _add_bytes(".MTREE", mtree_gz)
            _add_bytes(".INSTALL", install_bytes)
            for rel, fp in entries:
                if fp.is_dir():
                    ti = tarfile.TarInfo(rel)
                    ti.type = tarfile.DIRTYPE
                    ti.mode = 0o755
                    ti.mtime = builddate
                    ti.uid = ti.gid = 0
                    ti.uname = ti.gname = "root"
                    tf.addfile(ti)
                else:
                    mode = 0o755 if os.access(fp, os.X_OK) else 0o644
                    _add_bytes(rel, fp.read_bytes(), mode=mode)

        cctx = zstd.ZstdCompressor(level=19)
        dest.write_bytes(cctx.compress(tar_buf.getvalue()))
        return dest
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def build_arch_package(out_dir: Path, version: str, root: Path = ROOT) -> tuple[Path, str]:
    if shutil.which("makepkg"):
        return _build_arch_pkg_makepkg(out_dir, version, root), "makepkg"
    docker_pkg = _build_arch_pkg_docker(out_dir, root)
    if docker_pkg is not None:
        return docker_pkg, f"docker:{ARCH_IMAGE}"
    return _build_arch_pkg_python(out_dir, version, root), "python-zstd"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_checksums(out_dir: Path, files: list[Path]) -> Path:
    dest = out_dir / "SHA256SUMS.txt"
    lines = [f"{sha256_file(f)}  {f.name}" for f in files]
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def write_release_notes(
    out_dir: Path,
    version: str,
    files: list[Path],
    since_ref: str | None = None,
    root: Path = ROOT,
    title: str | None = None,
) -> Path:
    repo = _read_repo(root)
    changelog_md = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    section = extract_changelog_section(changelog_md, version)
    arch_pkg = next(
        (f.name for f in files if f.name.endswith(".pkg.tar.zst")),
        f"fbats-{version}-1-any.pkg.tar.zst",
    )
    wheel = next((f.name for f in files if f.name.endswith(".whl")), f"fbats-{version}-py3-none-any.whl")

    dl_lines = [
        f"- `{arch_pkg}` - Arch Linux package (`sudo pacman -U {arch_pkg}`)",
        f"- `{wheel}` - Python wheel (used by the built-in updater)",
        "- `SHA256SUMS.txt` - checksums of the release packages",
        "- `Source code (zip)` below - SteamOS / Steam Frame source archive (extract and run `bash install.sh`)",
    ]

    if title:
        heading = f"## {version} {title}"
    elif not since_ref:
        heading = f"## {version} Initial alpha release for Steam Frame"
    else:
        heading = f"## {version}"
    alpha_note = (
        "\n> **Alpha release.** Tested on Steam Frame (SteamOS ARM64). "
        "Bug reports and feedback are welcome as GitHub issues.\n"
        if version.endswith("a")
        else ""
    )
    compare_line = (
        f"\n**Full Changelog**: https://github.com/{repo}/compare/{since_ref}...v{version}\n"
        if since_ref
        else ""
    )

    notes = (
        f"{heading}\n"
        f"{alpha_note}\n"
        f"{section}\n\n"
        f"### Downloads\n"
        f"{chr(10).join(dl_lines)}\n\n"
        "If you like the tool and want to say thanks: "
        "[Support it via PayPal](https://www.paypal.com/donate/?hosted_button_id=TNTR6BR72JZ6E) "
        "- completely optional, bug reports and feedback help just as much.\n"
        f"{compare_line}"
    )
    dest = out_dir / "RELEASE_NOTES.md"
    dest.write_text(notes, encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Build release packages, optional repo diff zip, checksums, and release notes."
    )
    p.add_argument("--version", default=None, help="Release version (default: read from __init__.py)")
    p.add_argument("--title", default=None, help="Optional short summary after '## <version>' in RELEASE_NOTES.md")
    p.add_argument("--since", default=None, help="Previous git tag/commit to generate a changed-files-only diff zip")
    p.add_argument("--out", default=None, help="Output directory (default: dist/release-<version>)")
    p.add_argument("--with-src", action="store_true", help="Also build a standalone source zip (not checksummed)")
    p.add_argument("--skip-wheel", action="store_true", help="Skip building the Python wheel")
    p.add_argument("--skip-arch", action="store_true", help="Skip building the Arch package")
    args = p.parse_args(argv)

    version = args.version or _read_version()
    out_dir = Path(args.out) if args.out else (ROOT / "dist" / f"release-{version}")
    out_dir.mkdir(parents=True, exist_ok=True)

    release_assets: list[Path] = []
    extra_archives: list[Path] = []
    if args.with_src:
        extra_archives.append(build_source_zip(out_dir, version))
    if args.since:
        extra_archives.append(build_diff_zip(out_dir, version, args.since))
    if not args.skip_wheel:
        release_assets.append(build_wheel(out_dir))
    arch_method = "skipped"
    if not args.skip_arch:
        pkg, arch_method = build_arch_package(out_dir, version)
        release_assets.append(pkg)

    sums = write_checksums(out_dir, release_assets)
    notes = write_release_notes(out_dir, version, release_assets, since_ref=args.since, title=args.title)

    print(f"Release {version} built in {out_dir} (Arch builder: {arch_method}):")
    for f in [*release_assets, *extra_archives, sums, notes]:
        print(f"  - {f.name} ({f.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
