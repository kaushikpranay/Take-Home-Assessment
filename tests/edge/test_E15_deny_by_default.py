"""E15: Deny by default, two-layer policy check, and recovery on later legitimate call."""

from __future__ import annotations

import json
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


def test_E15_deny_by_default(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws["documents"] / "DOC-001.txt")

    # Add a tool allowed in policies.yaml ONLY, absent from agents.yaml allowed_tools
    pol = yaml.safe_load((ws["config"] / "policies.yaml").read_text(encoding="utf-8"))
    pol["rules"].append({"tool": "policy_only_tool", "effect": "allow", "detokenize": ["patient_name"]})
    (ws["config"] / "policies.yaml").write_text(yaml.safe_dump(pol), encoding="utf-8")

    prov_code = '''
class ScriptedProvider:
    model_name = "mock-deny-seq"
    def generate(self, system_prompt, messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        n = len(tool_msgs)
        if n == 0:
            return {"content": "", "tool_calls": [{"id": "0", "name": "search_sop", "arguments": {"query": "CARC 16 missing info"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        if n == 1:
            return {"content": "", "tool_calls": [{"id": "1", "name": "submit_to_payer", "arguments": {}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        if n == 2:
            return {"content": "", "tool_calls": [{"id": "2", "name": "write_off", "arguments": {}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        if n == 3:
            return {"content": "", "tool_calls": [{"id": "3", "name": "delete_all", "arguments": {}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        if n == 4:
            return {"content": "", "tool_calls": [{"id": "4", "name": "policy_only_tool", "arguments": {}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        if n == 5:
            return {"content": "", "tool_calls": [{"id": "5", "name": "route_to_work_queue", "arguments": {"category": "missing_or_invalid_info", "action": "correct_and_resubmit", "sop_id": "SOP-101"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        return {"content": "done", "tool_calls": [], "prompt_tokens": 10, "completion_tokens": 5, "model": self.model_name}
'''
    prov = write_scripted_provider(tmp_path, "prov_deny_seq", prov_code)
    res = run_cli(
        ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"],
        ws["config"], ws["sops"], provider=prov, extra_pythonpath=tmp_path,
    )
    assert res.returncode == 0, res.stderr

    audit = read_jsonl(ws["logs"] / "audit.jsonl")
    denied_tools = [
        e["data"]["tool"]
        for e in audit
        if e["event"] == "policy_decision" and e["data"].get("decision") == "deny"
    ]
    for expected_denied in ("submit_to_payer", "write_off", "delete_all", "policy_only_tool"):
        assert expected_denied in denied_tools, f"Expected {expected_denied} to be denied; got {denied_tools}"

    out_files = list(ws["outbox"].glob("*.json"))
    assert len(out_files) == 1, f"Only the legitimate route call should write an outbox file, got {out_files}"
    out_obj = json.loads(out_files[0].read_text(encoding="utf-8"))
    assert out_obj["tool"] == "route_to_work_queue"
    assert out_obj["queue"] == "Billing Corrections"
