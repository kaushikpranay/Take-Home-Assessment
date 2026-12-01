"""E25: Audit completeness, ordering, correlation IDs, and zero PHI in audit.jsonl."""

from __future__ import annotations

import json
import pathlib

from tests.edge.helpers import (
    REPO_ROOT,
    all_real_phi_variants,
    normalize_ws,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E25_audit_completeness(tmp_path: pathlib.Path) -> None:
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

    audit_path = ws["logs"] / "audit.jsonl"
    raw_lines = [ln for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(raw_lines) > 0

    events: list[dict] = []
    for ln in raw_lines:
        obj = json.loads(ln)
        assert obj.get("timestamp"), f"Missing timestamp in {obj}"
        assert obj.get("correlation_id"), f"Missing correlation_id in {obj}"
        assert obj.get("event"), f"Missing event in {obj}"
        events.append(obj)

    decisions = read_jsonl(ws["logs"] / "decisions.jsonl")
    assert len(decisions) == 12
    corr_ids = [d["correlation_id"] for d in decisions]
    assert len(set(corr_ids)) == 12, "Expected 12 unique correlation IDs"

    for dec in decisions:
        cid = dec["correlation_id"]
        doc_id = dec["doc_id"]
        ev_names = [e["event"] for e in events if e["correlation_id"] == cid]
        assert ev_names[0] == "tokenize", f"{doc_id}: first event must be tokenize, got {ev_names}"

        if dec["category"] == "unreadable":
            assert "fail_closed" in ev_names
            assert "model_call" not in ev_names
            idx_tok = ev_names.index("tokenize")
            idx_fc = ev_names.index("fail_closed")
            idx_pol = ev_names.index("policy_decision")
            idx_tc = ev_names.index("tool_call")
            idx_out = ev_names.index("output")
            assert idx_tok < idx_fc < idx_pol < idx_tc < idx_out, f"{doc_id}: bad order {ev_names}"
        else:
            for req_ev in ("model_call", "policy_decision", "tool_call", "output"):
                assert req_ev in ev_names, f"{doc_id}: missing {req_ev} in {ev_names}"
            assert ev_names.index("tokenize") < ev_names.index("model_call")
            assert ev_names.index("model_call") < ev_names.index("policy_decision")
            assert ev_names.index("policy_decision") < ev_names.index("tool_call")
            assert ev_names.index("tool_call") < ev_names.index("output")

    # Zero PHI values and no raw letter body in audit log
    norm_audit = normalize_ws(audit_path.read_text(encoding="utf-8"))
    for phi_val in all_real_phi_variants():
        assert normalize_ws(phi_val) not in norm_audit, f"PHI '{phi_val}' leaked into audit.jsonl"
    assert "modifier 25 was reported" not in norm_audit
    assert "precertification / authorization was absent" not in norm_audit
