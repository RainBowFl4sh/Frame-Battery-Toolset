import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Konfiguration/Daten nie im echten Home-Verzeichnis ablegen."""
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        d = tmp_path / var.lower()
        d.mkdir()
        monkeypatch.setenv(var, str(d))
    monkeypatch.delenv("FBATS_SIMULATE", raising=False)
    yield


def make_sysfs(root: Path, attrs: dict[str, str | int], name: str = "battery") -> Path:
    bat = root / name
    bat.mkdir(parents=True, exist_ok=True)
    attrs = {"type": "Battery", **attrs}
    for k, v in attrs.items():
        (bat / k).write_text(f"{v}\n")
    return bat


@pytest.fixture
def sysfs(tmp_path):
    root = tmp_path / "power_supply"
    root.mkdir()
    os.environ["FBATS_SYSFS_ROOT"] = str(root)
    yield root
    os.environ.pop("FBATS_SYSFS_ROOT", None)
