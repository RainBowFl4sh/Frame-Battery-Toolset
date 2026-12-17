"""Tests for scripts/build_release.py (source zip, delta diff zip, Arch pkg, release notes)."""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_release as br  # noqa: E402


def _init_mini_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = lambda *args: subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")

    (repo / "src").mkdir()
    (repo / "src/keep.py").write_text("unchanged = 1\n")
    (repo / "src/modify.py").write_text("v = 1\n")
    (repo / "src/remove.py").write_text("bye = True\n")
    (repo / "README.md").write_text("# v1\n")
    git("add", "-A")
    git("commit", "-m", "v1.0a")
    git("tag", "v1.0a")

    # Second version: modify one file, add one file, delete one file, leave keep.py untouched
    (repo / "src/modify.py").write_text("v = 2\n")
    (repo / "src/added.py").write_text("new = True\n")
    (repo / "src/remove.py").unlink()
    git("add", "-A")
    git("commit", "-m", "v1.0b")
    return repo


def test_diff_zip_contains_only_changed_files_and_deleted_manifest(tmp_path):
    repo = _init_mini_repo(tmp_path)
    out = tmp_path / "out"
    out.mkdir()

    zpath = br.build_diff_zip(out, "1.0b", "v1.0a", "HEAD", root=repo)
    assert zpath.name == "fbats-1.0b-diff-from-v1.0a.zip"
    with zipfile.ZipFile(zpath) as zf:
        names = sorted(zf.namelist())
        assert names == ["DELETED_FILES.txt", "src/added.py", "src/modify.py"]
        assert "src/keep.py" not in names
        assert zf.read("src/modify.py").decode() == "v = 2\n"
        assert "src/remove.py" in zf.read("DELETED_FILES.txt").decode()


def test_source_zip_and_release_notes_and_checksums(tmp_path):
    out = tmp_path / "release"
    out.mkdir()
    src_zip = br.build_source_zip(out, "1.0a", root=ROOT)
    assert src_zip.exists()
    with zipfile.ZipFile(src_zip) as zf:
        names = zf.namelist()
        assert "fbats-1.0a/PKGBUILD" in names
        assert "fbats-1.0a/src/fbats/__init__.py" in names

    sums = br.write_checksums(out, [src_zip])
    notes = br.write_release_notes(out, "1.0a", [src_zip], root=ROOT)
    assert br.sha256_file(src_zip) in sums.read_text()
    nt = notes.read_text()
    assert "## 1.0a" in nt
    assert "### Downloads" in nt
    assert "Battery health and wear estimation" in nt
    assert "Source code (zip)" in nt


def test_python_fallback_arch_package_structure(tmp_path):
    import zstandard as zstd

    out = tmp_path / "arch"
    out.mkdir()
    pkg = br._build_arch_pkg_python(out, "1.0a", root=ROOT)
    assert pkg.name == "fbats-1.0a-1-any.pkg.tar.zst"
    raw_tar = zstd.ZstdDecompressor().decompress(pkg.read_bytes())
    with tarfile.open(fileobj=io.BytesIO(raw_tar)) as tf:
        names = set(tf.getnames())
        assert {".PKGINFO", ".MTREE", ".INSTALL", "usr/bin/fbats",
                "usr/lib/fbats/fbats/CHANGELOG.md",
                "usr/lib/systemd/user/fbats.service",
                "usr/lib/systemd/user/fbats-overlay.service",
                "usr/lib/udev/rules.d/90-fbats.rules",
                "usr/share/applications/fbats.desktop",
                "usr/share/licenses/fbats/LICENSE"}.issubset(names)
        pkginfo = tf.extractfile(".PKGINFO").read().decode()
        assert "pkgname = fbats" in pkginfo
        assert "pkgver = 1.0a-1" in pkginfo
        assert "arch = any" in pkginfo
