"""E10: Route work-queue scoped de-tokenization and queue mapping."""

from __future__ import annotations

import json
import pathlib

from tests.edge.helpers import (
    REPO_ROOT,
    iter_json_strings,
    load_labels,
    load_policies,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E10_route_scope(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    res = run_cli(
        input_dir=REPO_ROOT / "documents",
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res.returncode == 0, res.stderr

    policies = load_policies()
    work_queues = policies["work_queues"]
    labels_by_id = {x["document_id"]: x for x in load_labels()}
    decisions = {d["doc_id"]: d for d in read_jsonl(ws["logs"] / "decisions.jsonl")}

    routed_files = [
        p for p in sorted(ws["outbox"].glob("*.json"))
        if json.loads(p.read_text(encoding="utf-8")).get("tool") == "route_to_work_queue"
    ]
    assert len(routed_files) == 10, f"Expected 10 routed real letters, got {len(routed_files)}"

    for path in routed_files:
        obj = json.loads(path.read_text(encoding="utf-8"))
        doc_id = obj["doc_id"]
        phi = labels_by_id[doc_id]["phi"]
        dec = decisions[doc_id]
        expected_queue = work_queues[dec["action"]]

        assert obj["queue"] == expected_queue, f"{doc_id}: expected queue {expected_queue}, got {obj['queue']}"
        strings = "\n".join(iter_json_strings(obj))
        assert phi["claim_number"] in strings, f"{doc_id}: missing claim_number in route outbox"
        assert phi["date_of_service"] in strings, f"{doc_id}: missing date_of_service in route outbox"

        for forbidden in ("patient_name", "member_id", "date_of_birth"):
            assert phi[forbidden] not in strings, f"{doc_id}: {forbidden} leaked into route outbox"
