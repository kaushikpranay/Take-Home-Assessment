"""make_report must refuse when a TRACKED file outside reports/ is modified (the frozen V14 only tested an untracked file)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

from tests.edge.helpers import REPO_ROOT


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def test_modified_tracked_file_outside_reports_is_refused(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "r"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "a.md").write_text("one\n", encoding="utf-8")
    (repo / "reports").mkdir()
    (repo / "reports" / "results.json").write_text("{}", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    bundle = {"git_commit": _git(repo, "rev-parse", "HEAD"), "tests": [], "reruns": [], "mutations": []}
    results = repo / "reports" / "results.json"
    script = [sys.executable, str(REPO_ROOT / "scripts" / "make_report.py"), "--results", str(results),
              "--out", str(repo / "reports" / "R.md"), "--repo", str(repo)]

    results.write_text(json.dumps(bundle), encoding="utf-8")  # only a reports/ file is modified: allowed
    ok = subprocess.run(script, capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr

    (repo / "docs" / "a.md").write_text("two\n", encoding="utf-8")  # tracked file outside reports/ modified
    refused = subprocess.run(script, capture_output=True, text=True)
    assert refused.returncode == 2 and "dirty" in refused.stderr
