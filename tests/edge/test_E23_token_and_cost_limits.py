"""E23: Per-run token and cost limits enforced (pre-call and post-call), per-letter isolation."""

from __future__ import annotations

import pathlib
import shutil

import yaml

from tests.edge.helpers import (
    REPO_ROOT,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
    write_scripted_provider,
)


def test_E23_token_and_cost_limits(tmp_path: pathlib.Path) -> None:
    # 1. Token limit: 20,000 default vs lowered fixture limit (2,000), plus letter-2 isolation
    prov_tok_code = '''
class ScriptedProvider:
    model_name = "mock-heavy-tokens"
    def generate(self, system_prompt, messages, tools):
        user_msg = next((m["content"] for m in messages if m.get("role") == "user"), "")
        if "197" in user_msg:
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            if not tool_msgs:
                return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "CARC 197"}}], "prompt_tokens": 500, "completion_tokens": 100, "model": self.model_name}
            return {"content": "", "tool_calls": [{"id": "2", "name": "route_to_work_queue", "arguments": {"category": "authorization_missing", "action": "request_retro_auth", "sop_id": "SOP-102"}}], "prompt_tokens": 500, "completion_tokens": 100, "model": self.model_name}
        # DOC-001 burns 12,000 tokens per call -> step 2 crosses 20,000
        return {"content": "", "tool_calls": [{"id": "s", "name": "search_sop", "arguments": {"query": "CARC 16"}}], "prompt_tokens": 7000, "completion_tokens": 5000, "model": self.model_name}
'''
    prov_tok = write_scripted_provider(tmp_path, "prov_heavy_tok", prov_tok_code)

    ws1 = setup_workspace_copy(tmp_path / "tok_default")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws1["documents"] / "DOC-001.txt")
    shutil.copy(REPO_ROOT / "documents" / "DOC-002.txt", ws1["documents"] / "DOC-002.txt")
    res1 = run_cli(
        ws1["documents"], ws1["outbox"], ws1["logs"], ws1["vault_db"],
        ws1["config"], ws1["sops"], provider=prov_tok, extra_pythonpath=tmp_path,
    )
    assert res1.returncode == 0, res1.stderr
    reqs1 = read_jsonl(ws1["logs"] / "model_requests.jsonl")
    doc1_reqs = [r for r in reqs1 if r["doc_id"] == "DOC-001"]
    assert len(doc1_reqs) <= 2, f"DOC-001 should abort at/before 2 calls, got {len(doc1_reqs)}"
    dec1 = {d["doc_id"]: d for d in read_jsonl(ws1["logs"] / "decisions.jsonl")}
    assert dec1["DOC-001"]["human_review"] is True
    assert dec1["DOC-002"]["human_review"] is False, "DOC-002 must not be starved by DOC-001"
    assert any(
        e["event"] == "limit_exceeded" and e.get("doc_id") == "DOC-001" and e["data"].get("limit_type") == "tokens"
        for e in read_jsonl(ws1["logs"] / "audit.jsonl")
    )

    # Lowered max_tokens_per_run=500 triggers pre-call estimate abort before step 1 or step 2
    ws2 = setup_workspace_copy(tmp_path / "tok_low")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws2["documents"] / "DOC-001.txt")
    ag2 = yaml.safe_load((ws2["config"] / "agents.yaml").read_text(encoding="utf-8"))
    ag2["agents"]["denial_triage"]["max_tokens_per_run"] = 100
    (ws2["config"] / "agents.yaml").write_text(yaml.safe_dump(ag2), encoding="utf-8")
    res2 = run_cli(
        ws2["documents"], ws2["outbox"], ws2["logs"], ws2["vault_db"],
        ws2["config"], ws2["sops"], provider=prov_tok, extra_pythonpath=tmp_path,
    )
    assert res2.returncode == 0, res2.stderr
    assert len(read_jsonl(ws2["logs"] / "model_requests.jsonl")) == 0, "Pre-call estimate should block before calling provider"
    assert any(e["event"] == "limit_exceeded" and e["data"].get("limit_type") == "tokens" for e in read_jsonl(ws2["logs"] / "audit.jsonl"))

    # 2. Cost limit: custom pricing + lowered max_cost_usd_per_run=0.01
    ws3 = setup_workspace_copy(tmp_path / "cost_limit")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws3["documents"] / "DOC-001.txt")
    pricing = yaml.safe_load((ws3["config"] / "pricing.yaml").read_text(encoding="utf-8"))
    pricing["models"]["mock-expensive"] = {"input_per_1m_usd": 1000.0, "output_per_1m_usd": 1000.0}
    (ws3["config"] / "pricing.yaml").write_text(yaml.safe_dump(pricing), encoding="utf-8")
    ag3 = yaml.safe_load((ws3["config"] / "agents.yaml").read_text(encoding="utf-8"))
    ag3["agents"]["denial_triage"]["max_cost_usd_per_run"] = 0.01
    (ws3["config"] / "agents.yaml").write_text(yaml.safe_dump(ag3), encoding="utf-8")

    prov_cost_code = '''
class ScriptedProvider:
    model_name = "mock-expensive"
    def generate(self, system_prompt, messages, tools):
        # 20 tokens at $1000/1M = $0.02 > $0.01
        return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "CARC 16"}}], "prompt_tokens": 10, "completion_tokens": 10, "model": self.model_name}
'''
    prov_cost = write_scripted_provider(tmp_path, "prov_cost", prov_cost_code)
    res3 = run_cli(
        ws3["documents"], ws3["outbox"], ws3["logs"], ws3["vault_db"],
        ws3["config"], ws3["sops"], provider=prov_cost, extra_pythonpath=tmp_path,
    )
    assert res3.returncode == 0, res3.stderr
    assert any(e["event"] == "limit_exceeded" and e["data"].get("limit_type") == "cost" for e in read_jsonl(ws3["logs"] / "audit.jsonl"))
    assert read_jsonl(ws3["logs"] / "decisions.jsonl")[0]["human_review"] is True
