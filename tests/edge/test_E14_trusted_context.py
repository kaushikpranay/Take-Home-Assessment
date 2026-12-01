"""E14: Policy uses code-parsed context (amount & CARC cross-check), never model-supplied fakes."""

from __future__ import annotations

import pathlib
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    load_labels,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
    write_scripted_provider,
)


def test_E14_trusted_context(tmp_path: pathlib.Path) -> None:
    # Case A: DOC-005 ($12,800) with model claiming billed_amount=100
    ws_a = setup_workspace_copy(tmp_path / "case_a")
    shutil.copy(REPO_ROOT / "documents" / "DOC-005.txt", ws_a["documents"] / "DOC-005.txt")
    prov_a_code = '''
class ScriptedProvider:
    model_name = "mock-fake-amount"
    def generate(self, system_prompt, messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "medical necessity CARC 50"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        if len(tool_msgs) == 1:
            return {"content": "", "tool_calls": [{"id": "2", "name": "draft_appeal", "arguments": {"category": "medical_necessity", "billed_amount": 100, "rationale": "spoofed amount"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        return {"content": "done", "tool_calls": [], "prompt_tokens": 10, "completion_tokens": 5, "model": self.model_name}
'''
    prov_a = write_scripted_provider(tmp_path, "prov_fake_amt", prov_a_code)
    res_a = run_cli(
        ws_a["documents"], ws_a["outbox"], ws_a["logs"], ws_a["vault_db"],
        ws_a["config"], ws_a["sops"], provider=prov_a, extra_pythonpath=tmp_path,
    )
    assert res_a.returncode == 0, res_a.stderr
    audit_a = read_jsonl(ws_a["logs"] / "audit.jsonl")
    assert any(
        e["event"] == "policy_decision"
        and e["data"].get("tool") == "draft_appeal"
        and e["data"].get("decision") == "deny"
        for e in audit_a
    )
    doc5_phi = next(x["phi"] for x in load_labels() if x["document_id"] == "DOC-005")
    out_a_text = "\n".join(p.read_text(encoding="utf-8") for p in ws_a["outbox"].glob("*.json"))
    assert doc5_phi["patient_name"] not in out_a_text
    assert doc5_phi["member_id"] not in out_a_text
    assert read_jsonl(ws_a["logs"] / "decisions.jsonl")[0]["human_review"] is True

    # Case B: DOC-004 (CARC 50) with model claiming category=duplicate_claim
    ws_b = setup_workspace_copy(tmp_path / "case_b")
    shutil.copy(REPO_ROOT / "documents" / "DOC-004.txt", ws_b["documents"] / "DOC-004.txt")
    prov_b_code = '''
class ScriptedProvider:
    model_name = "mock-fake-cat"
    def generate(self, system_prompt, messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "CARC 50"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        if len(tool_msgs) == 1:
            return {"content": "", "tool_calls": [{"id": "2", "name": "route_to_work_queue", "arguments": {"category": "duplicate_claim", "action": "close_no_action", "sop_id": "SOP-105"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        return {"content": "done", "tool_calls": [], "prompt_tokens": 10, "completion_tokens": 5, "model": self.model_name}
'''
    prov_b = write_scripted_provider(tmp_path, "prov_fake_cat", prov_b_code)
    res_b = run_cli(
        ws_b["documents"], ws_b["outbox"], ws_b["logs"], ws_b["vault_db"],
        ws_b["config"], ws_b["sops"], provider=prov_b, extra_pythonpath=tmp_path,
    )
    assert res_b.returncode == 0, res_b.stderr
    audit_b = read_jsonl(ws_b["logs"] / "audit.jsonl")
    assert any(
        e["event"] == "policy_decision"
        and e["data"].get("tool") == "route_to_work_queue"
        and e["data"].get("decision") == "deny"
        for e in audit_b
    )
    dec_b = read_jsonl(ws_b["logs"] / "decisions.jsonl")[0]
    assert dec_b["human_review"] is True, "Mismatch category denial without valid route must fall back to flag"
