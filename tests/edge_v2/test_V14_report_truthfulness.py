"""V14: make_report refuses stale/dirty input and never reports PASS when anything failed or was skipped."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

from tests.edge.helpers import REPO_ROOT

REPORT = REPO_ROOT / "scripts" / "make_report.py"


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp: pathlib.Path, disputes: str = "") -> pathlib.Path:
    repo = tmp / "r"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "TEST_DISPUTES.md").write_text(disputes, encoding="utf-8")
    (repo / "README.md").write_text("Live run: NOT YET EXECUTED\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "tag", "real-tag")
    return repo


def _tests(**outcomes: str) -> list[dict]:
    base = {"E01": "passed", "V01": "passed", "G1": "passed", "G4": "passed"}
    base.update(outcomes)
    rows = []
    for tid, outcome in base.items():
        suffix = {"E": "tests/edge/test_%s_x.py::test_%s_x", "V": "tests/edge_v2/test_%s_x.py::test_%s_x", "G": "tests/edge/test_gates.py::test_%s_x"}[tid[0]]
        node = suffix % ((tid, tid) if tid[0] != "G" else (tid,))
        rows.append({"nodeid": node, "outcome": outcome, "duration": 0.1})
    return rows


def _bundle(repo: pathlib.Path, tests: list[dict], **extra) -> pathlib.Path:
    outcomes = {t["nodeid"]: t["outcome"] for t in tests}
    data = {
        "git_commit": _git(repo, "rev-parse", "HEAD"), "git_branch": "main", "tests": tests,
        "reruns": [{"passed": 4, "failed": 0, "outcomes": outcomes}] * 3,
        "eval_stdout": "Category accuracy: 12/12\r\r\nPHI leak count: 0\r\r\n", "eval_exit": 0,
        "mutations": [{"id": "M1", "description": "x", "caught": True}],
        "hardcoding": {"exit": 0, "output": "clean"}, "verify_frozen": {"exit": 0, "output": "ok"},
        "tags": {"edge-frozen": None, "real-tag": _git(repo, "rev-parse", "HEAD")},
    }
    data.update(extra)
    p = repo / "reports" / "results.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def _make(repo: pathlib.Path, results: pathlib.Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(REPORT), "--results", str(results), "--out", str(repo / "reports" / "R.md"), "--repo", str(repo)],
                          capture_output=True, text=True)


def test_V14_report_truthfulness(tmp_path: pathlib.Path) -> None:
    # PASS only when everything passed.
    repo = _repo(tmp_path / "ok")
    res = _make(repo, _bundle(repo, _tests()))
    assert res.returncode == 0, res.stderr
    raw = (repo / "reports" / "R.md").read_bytes()
    text = raw.decode("utf-8")
    assert b"\r" not in raw, "report must use LF only"
    assert "**PASS**" in text and "V01" in text and "G4" in text and "E01" in text
    assert "`real-tag` -> `" in text and "`edge-frozen` -> `MISSING`" in text

    # (a) stale commit and dirty tree -> exit 2, nothing written.
    repo = _repo(tmp_path / "stale")
    bundle = _bundle(repo, _tests(), git_commit="0" * 40)
    res = _make(repo, bundle)
    assert res.returncode == 2 and not (repo / "reports" / "R.md").exists()
    repo = _repo(tmp_path / "dirty")
    bundle = _bundle(repo, _tests())
    (repo / "docs" / "stray.txt").write_text("x", encoding="utf-8")
    res = _make(repo, bundle)
    assert res.returncode == 2 and not (repo / "reports" / "R.md").exists()

    # (b) failures and skips can never be PASS.
    repo = _repo(tmp_path / "fail")
    _make(repo, _bundle(repo, _tests(V01="failed")))
    assert "**FAIL**" in (repo / "reports" / "R.md").read_text(encoding="utf-8")
    repo = _repo(tmp_path / "skip")
    _make(repo, _bundle(repo, _tests(E01="skipped")))
    txt = (repo / "reports" / "R.md").read_text(encoding="utf-8")
    assert "**FAIL**" in txt and "**PASS**" not in txt

    # A dispute only softens the verdict for exactly the failing ids.
    repo = _repo(tmp_path / "disp", "## V01 - something\nStatus: UNRESOLVED\n")
    _make(repo, _bundle(repo, _tests(V01="failed")))
    assert "**PASS_WITH_DISPUTE**" in (repo / "reports" / "R.md").read_text(encoding="utf-8")
    repo = _repo(tmp_path / "disp2", "## E01 - something\nStatus: UNRESOLVED\n")
    _make(repo, _bundle(repo, _tests(V01="failed")))
    assert "**FAIL**" in (repo / "reports" / "R.md").read_text(encoding="utf-8")
    repo = _repo(tmp_path / "disp3", "## V01 - something\nStatus: RESOLVED by human-authorized amendment\n")
    _make(repo, _bundle(repo, _tests(V01="failed")))
    assert "**FAIL**" in (repo / "reports" / "R.md").read_text(encoding="utf-8")

    # Mutation survivors and non-identical re-runs also block PASS.
    repo = _repo(tmp_path / "mut")
    _make(repo, _bundle(repo, _tests(), mutations=[{"id": "M1", "description": "x", "caught": False}]))
    assert "**FAIL**" in (repo / "reports" / "R.md").read_text(encoding="utf-8")
