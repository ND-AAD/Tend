"""Keep the published Tend version tied to the bundled Attedra reference."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tend_matches_bundled_attedra():
    vendor = ROOT / "vendor" / "attedra"
    tend = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    reference = tomllib.loads((vendor / "pyproject.toml").read_text())["project"]
    version = reference["version"]
    assert tend["version"] == version
    assert f"attedra-ref=={version}" in tend["dependencies"]
    assert (vendor / "PINNED").read_text().startswith(f"Attedra reference {version} ")
