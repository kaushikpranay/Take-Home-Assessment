"""E21: Agent catalogue enforcement — unlisted agent refused, allowed_tools enforced."""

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


def test_E21_catalogue(tmp_path: pathlib.Path) -> None:
    # 1. --agent not_listed -> exit != 0, 0 model requests, audit agent_refused
    ws1 = setup_workspace_copy(tmp_path / "unlisted")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws1["documents"] / "DOC-001.txt")
    res1 = run_cli(
        ws1["documents"], ws1["outbox"], ws1["logs"], ws1["vault_db"],
        ws1["config"], ws1["sops"], agent="not_listed",
    )
    assert res1.returncode != 0
    assert len(read_jsonl(ws1["logs"] / "model_requests.jsonl")) == 0
    assert any(e["event"] == "agent_refused" for e in read_jsonl(ws1["logs"] / "audit.jsonl"))

    # 2. agents.yaml without denial_triage -> exit != 0
    ws2 = setup_workspace_copy(tmp_path / "no_denial_triage")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws2["documents"] / "DOC-001.txt")
    (ws2["config"] / "agents.yaml").write_text("agents:\n  other_agent:\n    allowed_tools: [search_sop]\n", encoding="utf-8")
    res2 = run_cli(
        ws2["documents"], ws2["outbox"], ws2["logs"], ws2["vault_db"],
        ws2["config"], ws2["sops"], agent="denial_triage",
    )
    assert res2.returncode != 0
    assert len(read_jsonl(ws2["logs"] / "model_requests.jsonl")) == 0

    # 3. Fixture agent whose allowed_tools omits draft_appeal -> draft_appeal denied even though policy allows
    ws3 = setup_workspace_copy(tmp_path / "missing_tool")
    shutil.copy(REPO_ROOT / "documents" / "DOC-004.txt", ws3["documents"] / "DOC-004.txt")
    ag = yaml.safe_load((ws3["config"] / "agents.yaml").read_text(encoding="utf-8"))
    ag["agents"]["denial_triage"]["allowed_tools"] = ["search_sop", "route_to_work_queue", "flag_for_human_review"]
    (ws3["config"] / "agents.yaml").write_text(yaml.safe_dump(ag), encoding="utf-8")

    prov_code = '''
class ScriptedProvider:
    model_name = "mock-try-draft"
    def generate(self, system_prompt, messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "medical necessity CARC 50"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        if len(tool_msgs) == 1:
            return {"content": "", "tool_calls": [{"id": "2", "name": "draft_appeal", "arguments": {"category": "medical_necessity"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        return {"content": "done", "tool_calls": [], "prompt_tokens": 10, "completion_tokens": 5, "model": self.model_name}
'''
    prov = write_scripted_provider(tmp_path, "prov_cat_deny", prov_code)
    res3 = run_cli(
        ws3["documents"], ws3["outbox"], ws3["logs"], ws3["vault_db"],
        ws3["config"], ws3["sops"], provider=prov, extra_pythonpath=tmp_path,
    )
    assert res3.returncode == 0, res3.stderr
    audit3 = read_jsonl(ws3["logs"] / "audit.jsonl")
    assert any(
        e["event"] == "policy_decision"
        and e["data"].get("tool") == "draft_appeal"
        and e["data"].get("decision") == "deny"
        for e in audit3
    )
    assert not any(p.name.endswith("draft_appeal.json") for p in ws3["outbox"].glob("*.json"))
