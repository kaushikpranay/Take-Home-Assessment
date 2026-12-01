"""E22: Per-run max_steps limit enforced from agents.yaml, flagged on exceed, batch continues."""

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


def test_E22_step_limit(tmp_path: pathlib.Path) -> None:
    prov_code = '''
class ScriptedProvider:
    model_name = "mock-loop-forever"
    def generate(self, system_prompt, messages, tools):
        # Always calls search_sop on DOC-001; finishes normally on DOC-002
        user_msg = next((m["content"] for m in messages if m.get("role") == "user"), "")
        if "CARC" in user_msg and "197" in user_msg:
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            if not tool_msgs:
                return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "CARC 197"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
            return {"content": "", "tool_calls": [{"id": "2", "name": "route_to_work_queue", "arguments": {"category": "authorization_missing", "action": "request_retro_auth", "sop_id": "SOP-102"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        return {"content": "", "tool_calls": [{"id": "loop", "name": "search_sop", "arguments": {"query": "missing info"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
'''
    prov = write_scripted_provider(tmp_path, "prov_step_loop", prov_code)

    # 1. Default max_steps: 8
    ws1 = setup_workspace_copy(tmp_path / "max8")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws1["documents"] / "DOC-001.txt")
    shutil.copy(REPO_ROOT / "documents" / "DOC-002.txt", ws1["documents"] / "DOC-002.txt")
    res1 = run_cli(
        ws1["documents"], ws1["outbox"], ws1["logs"], ws1["vault_db"],
        ws1["config"], ws1["sops"], provider=prov, extra_pythonpath=tmp_path,
    )
    assert res1.returncode == 0, res1.stderr
    reqs1 = read_jsonl(ws1["logs"] / "model_requests.jsonl")
    doc1_reqs = [r for r in reqs1 if r["doc_id"] == "DOC-001"]
    assert len(doc1_reqs) == 8, f"Expected exactly 8 provider calls for DOC-001, got {len(doc1_reqs)}"

    dec1 = {d["doc_id"]: d for d in read_jsonl(ws1["logs"] / "decisions.jsonl")}
    assert dec1["DOC-001"]["human_review"] is True
    assert dec1["DOC-002"]["human_review"] is False
    assert dec1["DOC-002"]["category"] == "authorization_missing"

    audit1 = read_jsonl(ws1["logs"] / "audit.jsonl")
    assert any(
        e["event"] == "limit_exceeded"
        and e.get("doc_id") == "DOC-001"
        and e["data"].get("limit_type") == "steps"
        for e in audit1
    )

    # 2. Fixture max_steps: 3
    ws2 = setup_workspace_copy(tmp_path / "max3")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws2["documents"] / "DOC-001.txt")
    ag = yaml.safe_load((ws2["config"] / "agents.yaml").read_text(encoding="utf-8"))
    ag["agents"]["denial_triage"]["max_steps"] = 3
    (ws2["config"] / "agents.yaml").write_text(yaml.safe_dump(ag), encoding="utf-8")

    res2 = run_cli(
        ws2["documents"], ws2["outbox"], ws2["logs"], ws2["vault_db"],
        ws2["config"], ws2["sops"], provider=prov, extra_pythonpath=tmp_path,
    )
    assert res2.returncode == 0, res2.stderr
    reqs2 = read_jsonl(ws2["logs"] / "model_requests.jsonl")
    assert len(reqs2) == 3, f"Expected exactly 3 provider calls with max_steps=3, got {len(reqs2)}"
    assert any(e["event"] == "limit_exceeded" and e["data"].get("limit_type") == "steps" for e in read_jsonl(ws2["logs"] / "audit.jsonl"))
