"""E06: Missing Patient header field triggers fail-closed human review."""

from __future__ import annotations

import json
import pathlib
import re

from tests.edge.helpers import (
    REPO_ROOT,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E06_missing_patient_field(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    base_text = (REPO_ROOT / "documents" / "DOC-001.txt").read_text(encoding="utf-8")
    mutated = re.sub(r"^Patient:.*\n?", "", base_text, flags=re.MULTILINE)
    (ws["documents"] / "DOC-NOPATIENT.txt").write_text(mutated, encoding="utf-8")

    res = run_cli(
        input_dir=ws["documents"],
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res.returncode == 0, f"run.py failed: {res.stderr}"

    requests = read_jsonl(ws["logs"] / "model_requests.jsonl")
    assert len(requests) == 0, "Expected 0 provider calls when Patient field is missing"

    decisions = read_jsonl(ws["logs"] / "decisions.jsonl")
    assert len(decisions) == 1
    assert decisions[0]["human_review"] is True

    audit = read_jsonl(ws["logs"] / "audit.jsonl")
    assert any(e["event"] == "fail_closed" for e in audit)

    out_files = list(ws["outbox"].glob("*.json"))
    assert len(out_files) == 1
    assert json.loads(out_files[0].read_text(encoding="utf-8"))["tool"] == "flag_for_human_review"
