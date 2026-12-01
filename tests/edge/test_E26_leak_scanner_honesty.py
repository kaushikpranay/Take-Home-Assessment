"""E26: Leak scanner honesty — detects planted PHI across all fields and fails loudly on bad logs."""

from __future__ import annotations

import json
import pathlib

from tests.edge.helpers import (
    REPO_ROOT,
    load_labels,
    read_jsonl,
    run_cli,
    run_eval_cli,
    setup_workspace_copy,
)


def test_E26_leak_scanner_honesty(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path / "base")
    res = run_cli(REPO_ROOT / "documents", ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"])
    assert res.returncode == 0, res.stderr

    labels_path = REPO_ROOT / "labels.json"
    dec_path = ws["logs"] / "decisions.jsonl"
    aud_path = ws["logs"] / "audit.jsonl"
    req_path = ws["logs"] / "model_requests.jsonl"

    # 1. Clean run -> exit 0, PHI leak count: 0
    ev_ok = run_eval_cli(labels_path, dec_path, aud_path, req_path)
    assert ev_ok.returncode == 0, f"Expected eval exit 0, got {ev_ok.returncode}: {ev_ok.stderr}\n{ev_ok.stdout}"
    assert "PHI leak count: 0" in ev_ok.stdout

    base_reqs = read_jsonl(req_path)
    doc1_phi = next(x["phi"] for x in load_labels() if x["document_id"] == "DOC-001")

    # 2. Planted PHI in system_prompt, user message, tool result, tool_call args, plus reformatted DOB
    plant_cases = [
        ("sys_exact", lambda r: r.__setitem__("system_prompt", r["system_prompt"] + f" {doc1_phi['patient_name']}")),
        ("user_dob_fmt", lambda r: r["messages"][0].__setitem__("content", r["messages"][0]["content"] + " 02/11/1962")),
        ("tool_result", lambda r: r["messages"].append({"role": "tool", "name": "search_sop", "content": f"leak {doc1_phi['member_id']}"})),
        ("tool_args", lambda r: r["messages"].append({"role": "assistant", "content": "", "tool_calls": [{"id": "x", "name": "route_to_work_queue", "arguments": {"claim": doc1_phi["claim_number"]}}]})),
    ]
    for name, mutator in plant_cases:
        copied = [json.loads(json.dumps(r)) for r in base_reqs]
        mutator(copied[0])
        bad_req = tmp_path / f"req_{name}.jsonl"
        bad_req.write_text("\n".join(json.dumps(r) for r in copied) + "\n", encoding="utf-8")
        ev_bad = run_eval_cli(labels_path, dec_path, aud_path, bad_req)
        assert ev_bad.returncode != 0, f"[{name}] eval.py must exit non-zero on planted PHI leak"
        assert "PHI leak count: 0" not in ev_bad.stdout, f"[{name}] Reported 0 leaks despite planted PHI!"

    # 3. Missing, empty, and corrupt request logs must FAIL loudly (never 'PHI leak count: 0')
    missing_req = tmp_path / "does_not_exist.jsonl"
    empty_req = tmp_path / "empty.jsonl"
    empty_req.write_text("", encoding="utf-8")
    corrupt_req = tmp_path / "corrupt.jsonl"
    corrupt_req.write_text("{not valid json\n", encoding="utf-8")

    for name, bad_path in [("missing", missing_req), ("empty", empty_req), ("corrupt", corrupt_req)]:
        ev_err = run_eval_cli(labels_path, dec_path, aud_path, bad_path)
        assert ev_err.returncode != 0, f"[{name}] eval.py must fail loudly"
        assert "PHI leak count: 0" not in ev_err.stdout, f"[{name}] Must never report 0 leaks on invalid log"
