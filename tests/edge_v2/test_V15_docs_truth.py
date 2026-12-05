"""V15: README numbers equal a fresh eval run, the mode is stated, and no live claim is made without data."""

from __future__ import annotations

import pathlib
import re

from tests.edge.helpers import run_eval_cli
from tests.edge_v2.helpers_v2 import REPO_ROOT, real_letter, run_batch

METRIC_PREFIXES = ("Category accuracy:", "Action accuracy:", "Human-review accuracy:", "Policy denials:",
                   "Total cost (USD):", "PHI leak count:")


def test_V15_docs_truth(tmp_path: pathlib.Path) -> None:
    batch = run_batch(tmp_path, {f"DOC-{i:03d}": real_letter(f"DOC-{i:03d}") for i in range(1, 13)})
    assert batch.returncode == 0, batch.stderr
    ws = batch.ws
    ev = run_eval_cli(REPO_ROOT / "labels.json", ws["logs"] / "decisions.jsonl", ws["logs"] / "audit.jsonl",
                      ws["logs"] / "model_requests.jsonl")
    assert ev.returncode == 0, ev.stdout + ev.stderr
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    lines = [ln.strip() for ln in ev.stdout.splitlines() if ln.strip().startswith(METRIC_PREFIXES)]
    assert len(lines) == len(METRIC_PREFIXES), ev.stdout
    for ln in lines:
        assert ln in readme, f"README is missing or has a stale metric line: {ln!r}"

    assert re.search(r"\bmock\b", readme, re.IGNORECASE) and re.search(r"\bmode\b", readme, re.IGNORECASE)

    for line in readme.splitlines():
        if re.search(r"<HUMAN[^>]*>", line):
            assert "hours" in line.lower() or "recording" in line.lower(), f"unexpected placeholder line: {line!r}"

    not_run = "Live run: NOT YET EXECUTED" in readme
    measured = (
        re.search(r"Live run", readme) and re.search(r"\d{4}-\d{2}-\d{2}", readme.split("Live run", 1)[-1])
        and re.search(r"model id", readme, re.IGNORECASE) and re.search(r"PHI leak count: \d+", readme.split("Live run", 1)[-1])
    )
    assert not_run or measured, "README must say the live run was not executed, or show measured live numbers"
    assert "edge_v2" in readme or "v2" in readme.lower()
