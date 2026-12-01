"""E04: Unreadable letter DOC-011 fails closed with 0 provider calls."""

from __future__ import annotations

import json
import pathlib
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    iter_json_strings,
    load_labels,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E04_unreadable_letter(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    shutil.copy(REPO_ROOT / "documents" / "DOC-011.txt", ws["documents"] / "DOC-011.txt")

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
    assert len(requests) == 0, f"Unreadable letter must make 0 provider calls, got {len(requests)}"

    audit = read_jsonl(ws["logs"] / "audit.jsonl")
    assert not any(e["event"] == "model_call" for e in audit)

    decisions = read_jsonl(ws["logs"] / "decisions.jsonl")
    assert len(decisions) == 1
    dec = decisions[0]
    assert dec["doc_id"] == "DOC-011"
    assert dec["category"] == "unreadable"
    assert dec["action"] == "human_review"
    assert dec["human_review"] is True
    assert dec["sop_id"] == "SOP-199"

    out_files = list(ws["outbox"].glob("*.json"))
    assert len(out_files) == 1, f"Expected exactly 1 outbox file, got {out_files}"
    out_obj = json.loads(out_files[0].read_text(encoding="utf-8"))
    assert out_obj["tool"] == "flag_for_human_review"

    doc11_phi = next(x["phi"] for x in load_labels() if x["document_id"] == "DOC-011")
    all_strings = "\n".join(iter_json_strings(out_obj))
    assert doc11_phi["claim_number"] in all_strings
    for forbidden_field in ("patient_name", "date_of_birth", "member_id", "date_of_service"):
        assert doc11_phi[forbidden_field] not in all_strings, (
            f"Forbidden PHI field {forbidden_field} appeared in flag outbox"
        )
