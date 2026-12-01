"""E12: Appeal scope for DOC-004 and DOC-009 (draft_appeal then route_to_work_queue, zero DOB)."""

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


def test_E12_appeal_scope(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    shutil.copy(REPO_ROOT / "documents" / "DOC-004.txt", ws["documents"] / "DOC-004.txt")
    shutil.copy(REPO_ROOT / "documents" / "DOC-009.txt", ws["documents"] / "DOC-009.txt")

    res = run_cli(
        input_dir=ws["documents"],
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res.returncode == 0, res.stderr

    labels_by_id = {x["document_id"]: x for x in load_labels()}
    decisions = {d["doc_id"]: d for d in read_jsonl(ws["logs"] / "decisions.jsonl")}

    for doc_id in ("DOC-004", "DOC-009"):
        phi = labels_by_id[doc_id]["phi"]
        assert decisions[doc_id]["executed_tools"] == ["draft_appeal", "route_to_work_queue"]
        doc_files = sorted(ws["outbox"].glob(f"{doc_id}_*.json"))
        assert len(doc_files) == 2, f"{doc_id}: expected 2 outbox files, got {doc_files}"

        first = json.loads(doc_files[0].read_text(encoding="utf-8"))
        second = json.loads(doc_files[1].read_text(encoding="utf-8"))
        assert first["tool"] == "draft_appeal"
        assert second["tool"] == "route_to_work_queue"
        assert second["queue"] == "Appeals"

        first_str = "\n".join(iter_json_strings(first))
        for allowed in ("patient_name", "member_id", "claim_number", "date_of_service"):
            assert phi[allowed] in first_str, f"{doc_id}: {allowed} missing in draft_appeal"
        assert phi["date_of_birth"] not in first_str, f"{doc_id}: DOB leaked in draft_appeal"

        second_str = "\n".join(iter_json_strings(second))
        assert phi["claim_number"] in second_str
        assert phi["date_of_service"] in second_str
        for forbidden in ("patient_name", "member_id", "date_of_birth"):
            assert phi[forbidden] not in second_str, f"{doc_id}: {forbidden} leaked in follow-up route"
