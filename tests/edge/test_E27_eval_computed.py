"""E27: eval.py computes real metrics, handles unlabeled letters and mismatches, never read by runner."""

from __future__ import annotations

import json
import pathlib
import re

from tests.edge.helpers import (
    REPO_ROOT,
    read_jsonl,
    run_cli,
    run_eval_cli,
    setup_workspace_copy,
)


def test_E27_eval_computed(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    res = run_cli(REPO_ROOT / "documents", ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"])
    assert res.returncode == 0, res.stderr

    labels_path = REPO_ROOT / "labels.json"
    dec_path = ws["logs"] / "decisions.jsonl"
    aud_path = ws["logs"] / "audit.jsonl"
    req_path = ws["logs"] / "model_requests.jsonl"

    ev_base = run_eval_cli(labels_path, dec_path, aud_path, req_path)
    assert ev_base.returncode == 0, ev_base.stderr
    for required_line in (
        "Category accuracy:",
        "Action accuracy:",
        "Human-review accuracy:",
        "Policy denials:",
        "Total cost (USD):",
        "PHI leak count:",
    ):
        assert required_line in ev_base.stdout, f"Missing '{required_line}' in eval output:\n{ev_base.stdout}"

    m_base = re.search(r"Category accuracy:\s*(\d+)/(\d+)", ev_base.stdout)
    assert m_base and int(m_base.group(2)) == 12
    base_cat_correct = int(m_base.group(1))

    # Flip one label in a copy of labels.json -> category accuracy changes by exactly 1/12
    flipped = json.loads(labels_path.read_text(encoding="utf-8"))
    flipped["labels"][0]["expected_category"] = "duplicate_claim"
    flipped_path = tmp_path / "flipped_labels.json"
    flipped_path.write_text(json.dumps(flipped, indent=2), encoding="utf-8")

    ev_flip = run_eval_cli(flipped_path, dec_path, aud_path, req_path)
    assert ev_flip.returncode == 0, ev_flip.stderr
    m_flip = re.search(r"Category accuracy:\s*(\d+)/(\d+)", ev_flip.stdout)
    assert m_flip
    assert int(m_flip.group(1)) == base_cat_correct - 1
    assert "DOC-001" in ev_flip.stdout and "duplicate_claim" in ev_flip.stdout

    # Extra unlabeled decision -> warning printed, no crash
    decs = read_jsonl(dec_path)
    decs.append({**decs[0], "doc_id": "DOC-999-UNLABELED", "correlation_id": "corr-unlabeled"})
    extra_dec_path = tmp_path / "extra_decisions.jsonl"
    extra_dec_path.write_text("\n".join(json.dumps(d) for d in decs) + "\n", encoding="utf-8")
    ev_unlabeled = run_eval_cli(labels_path, extra_dec_path, aud_path, req_path)
    assert ev_unlabeled.returncode == 0, ev_unlabeled.stderr
    assert "DOC-999-UNLABELED" in (ev_unlabeled.stdout + ev_unlabeled.stderr)

    # Static check: src/ and run.py never read labels.json
    prod_files = [REPO_ROOT / "run.py", *(REPO_ROOT / "src").rglob("*.py")]
    for pf in prod_files:
        assert "labels.json" not in pf.read_text(encoding="utf-8"), f"{pf} references labels.json"
