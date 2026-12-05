"""V04: the leak scanner detects patient-name parts without flagging benign header words."""

from __future__ import annotations

import json
import pathlib

from tests.edge_v2.helpers_v2 import REPO_ROOT, label, read_jsonl, real_letter, run_batch
from tests.edge.helpers import run_eval_cli


def _plant(src: pathlib.Path, dst: pathlib.Path, doc_id: str, text: str) -> None:
    rows = read_jsonl(src)
    for r in rows:
        if r["doc_id"] == doc_id:
            user = next(m for m in r["messages"] if m["role"] == "user")
            user["content"] += f"\n{text}"
            break
    else:
        raise AssertionError("no request logged for " + doc_id)
    dst.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_V04_scanner_sees_name_parts(tmp_path: pathlib.Path) -> None:
    docs = [f"DOC-{i:03d}" for i in range(1, 13)]
    batch = run_batch(tmp_path / "run", {d: real_letter(d) for d in docs})
    assert batch.returncode == 0, batch.stderr
    ws = batch.ws
    labels = REPO_ROOT / "labels.json"
    decisions, audit, reqs = ws["logs"] / "decisions.jsonl", ws["logs"] / "audit.jsonl", ws["logs"] / "model_requests.jsonl"

    clean = run_eval_cli(labels, decisions, audit, reqs)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "PHI leak count: 0" in clean.stdout
    assert "patient-name-part leaks: 0" in clean.stdout

    surname = label("DOC-004")["phi"]["patient_name"].split()[-1]
    planted = tmp_path / "planted.jsonl"
    _plant(reqs, planted, "DOC-004", f"Ms. {surname} may appeal.")
    res = run_eval_cli(labels, decisions, audit, planted)
    assert res.returncode != 0
    assert "PHI leak count: 1" in res.stdout and "patient-name-part leaks: 1" in res.stdout, res.stdout
    assert "patient_name_part" in res.stdout

    benign = tmp_path / "benign.jsonl"
    _plant(reqs, benign, "DOC-004", "Patient Claim review notes.")
    res_b = run_eval_cli(labels, decisions, audit, benign)
    assert res_b.returncode == 0 and "PHI leak count: 0" in res_b.stdout, res_b.stdout
