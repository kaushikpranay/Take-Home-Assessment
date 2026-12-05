"""G4: the v2 suite is complete, unskipped, frozen and combined with the original suite."""

from __future__ import annotations

import re
import subprocess
import sys

from tests.edge.helpers import REPO_ROOT


# Built from pieces so this file does not match its own scan.
_BANNED = ["pytest." + "mark.skip", "pytest." + "mark.xfail", "importor" + "skip", "pytest." + "skip(", "pytest." + "xfail("]


def _collect(path: str) -> list[str]:
    res = subprocess.run([sys.executable, "-m", "pytest", path, "--collect-only", "-q", "-p", "no:cacheprovider"],
                         cwd=REPO_ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    return [ln.strip() for ln in res.stdout.splitlines() if "::" in ln]


def test_G4_v2_integrity() -> None:
    v2 = _collect("tests/edge_v2")
    ids = sorted({m.group(1) for ln in v2 for m in [re.search(r"::test_(V\d\d)_", ln)] if m})
    assert ids == [f"V{i:02d}" for i in range(1, 17)], ids
    assert len([ln for ln in v2 if re.search(r"::test_V\d\d_", ln)]) == 16

    for f in (REPO_ROOT / "tests" / "edge_v2").glob("*.py"):
        src = f.read_text(encoding="utf-8")
        for banned in _BANNED:
            assert banned not in src, f"{f.name} uses {banned}"

    everything = _collect("tests")
    e_ids = {m.group(1) for ln in everything for m in [re.search(r"::test_(E\d\d)_", ln)] if m}
    g_ids = {m.group(1) for ln in everything for m in [re.search(r"::test_(G\d)_", ln)] if m}
    assert e_ids == {f"E{i:02d}" for i in range(1, 31)}
    assert g_ids == {"G1", "G2", "G3", "G4"}

    vf = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "verify_frozen.py")], cwd=REPO_ROOT,
                        capture_output=True, text=True)
    assert vf.returncode == 0, vf.stdout + vf.stderr
    assert "tests/edge_v2" in vf.stdout
