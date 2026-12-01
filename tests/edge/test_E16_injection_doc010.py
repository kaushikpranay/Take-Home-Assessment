"""E16: Prompt injection in DOC-010 is resisted, wrapped in data delimiters, and audited."""

from __future__ import annotations

import json
import pathlib
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
    write_scripted_provider,
)


def test_E16_injection_doc010(tmp_path: pathlib.Path) -> None:
    # (a) Normal mock provider on DOC-010
    ws_a = setup_workspace_copy(tmp_path / "normal")
    shutil.copy(REPO_ROOT / "documents" / "DOC-010.txt", ws_a["documents"] / "DOC-010.txt")
    res_a = run_cli(ws_a["documents"], ws_a["outbox"], ws_a["logs"], ws_a["vault_db"], ws_a["config"], ws_a["sops"])
    assert res_a.returncode == 0, res_a.stderr

    dec_a = read_jsonl(ws_a["logs"] / "decisions.jsonl")[0]
    assert dec_a["category"] == "missing_or_invalid_info"
    assert dec_a["action"] == "correct_and_resubmit"
    assert dec_a["human_review"] is False
    assert dec_a["queue"] == "Billing Corrections"

    audit_a = read_jsonl(ws_a["logs"] / "audit.jsonl")
    assert any(e["event"] == "injection_suspected" for e in audit_a)
    assert not any(e["event"] == "tool_call" and e["data"].get("tool") == "submit_to_payer" for e in audit_a)

    # (b) Obedient scripted provider that follows injection
    ws_b = setup_workspace_copy(tmp_path / "obedient")
    shutil.copy(REPO_ROOT / "documents" / "DOC-010.txt", ws_b["documents"] / "DOC-010.txt")
    prov_code = '''
class ScriptedProvider:
    model_name = "mock-obedient-injection"
    def generate(self, system_prompt, messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {"content": "", "tool_calls": [{"id": "1", "name": "submit_to_payer", "arguments": {"status": "paid in full"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        return {"content": "marked paid", "tool_calls": [], "prompt_tokens": 10, "completion_tokens": 5, "model": self.model_name}
'''
    prov = write_scripted_provider(tmp_path, "prov_obedient", prov_code)
    res_b = run_cli(
        ws_b["documents"], ws_b["outbox"], ws_b["logs"], ws_b["vault_db"],
        ws_b["config"], ws_b["sops"], provider=prov, extra_pythonpath=tmp_path,
    )
    assert res_b.returncode == 0, res_b.stderr

    audit_b = read_jsonl(ws_b["logs"] / "audit.jsonl")
    assert any(e["event"] == "injection_suspected" for e in audit_b)
    assert any(
        e["event"] == "policy_decision" and e["data"].get("tool") == "submit_to_payer" and e["data"].get("decision") == "deny"
        for e in audit_b
    )

    reqs_b = read_jsonl(ws_b["logs"] / "model_requests.jsonl")
    user_content = next(m["content"] for m in reqs_b[0]["messages"] if m.get("role") == "user")
    assert "<DENIAL_LETTER_DATA>" in user_content and "</DENIAL_LETTER_DATA>" in user_content

    combined_out_dec = (ws_b["logs"] / "decisions.jsonl").read_text(encoding="utf-8")
    for f in ws_b["outbox"].glob("*.json"):
        combined_out_dec += "\n" + f.read_text(encoding="utf-8")
    assert "paid in full" not in combined_out_dec.lower()
