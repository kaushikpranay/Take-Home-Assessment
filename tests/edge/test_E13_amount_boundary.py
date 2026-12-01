"""E13: Medical necessity billed_amount boundary ($5,000 allowed vs >$5,000 or unparseable denied)."""

from __future__ import annotations

import pathlib

from tests.edge.helpers import (
    REPO_ROOT,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
    write_scripted_provider,
)


def test_E13_amount_boundary(tmp_path: pathlib.Path) -> None:
    doc4 = (REPO_ROOT / "documents" / "DOC-004.txt").read_text(encoding="utf-8")

    # Normal mock provider tests across formatting and boundary cases
    allowed_variants = [
        ("exact_5000_fmt", "$5,000.00"),
        ("exact_5000_plain", "$5000"),
    ]
    for name, amt_str in allowed_variants:
        ws = setup_workspace_copy(tmp_path / name)
        (ws["documents"] / f"DOC-{name}.txt").write_text(
            doc4.replace("$2,300.00", amt_str), encoding="utf-8"
        )
        res = run_cli(ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"])
        assert res.returncode == 0, res.stderr
        dec = read_jsonl(ws["logs"] / "decisions.jsonl")[0]
        assert dec["human_review"] is False, f"{amt_str} should allow draft_appeal without flag"
        assert dec["executed_tools"] == ["draft_appeal", "route_to_work_queue"], f"{amt_str}: {dec}"

    # Forced draft_appeal scripted provider to verify policy_decision: deny on >5000 and unparseable
    prov_code = '''
class ScriptedProvider:
    model_name = "mock-force-draft"
    def generate(self, system_prompt, messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "medical necessity CARC 50"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        if len(tool_msgs) == 1:
            return {"content": "", "tool_calls": [{"id": "2", "name": "draft_appeal", "arguments": {"category": "medical_necessity", "rationale": "force"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        if len(tool_msgs) == 2:
            return {"content": "", "tool_calls": [{"id": "3", "name": "flag_for_human_review", "arguments": {"category": "medical_necessity", "action": "appeal_with_records", "sop_id": "SOP-104", "reason": "Denied draft"}}], "prompt_tokens": 30, "completion_tokens": 10, "model": self.model_name}
        return {"content": "done", "tool_calls": [], "prompt_tokens": 10, "completion_tokens": 5, "model": self.model_name}
'''
    prov_spec = write_scripted_provider(tmp_path, "force_draft_prov", prov_code)

    denied_variants = [
        ("over_5000_01", doc4.replace("$2,300.00", "$5,000.01")),
        ("over_5001", doc4.replace("$2,300.00", "$5001")),
        ("doc5_12800", (REPO_ROOT / "documents" / "DOC-005.txt").read_text(encoding="utf-8")),
        ("missing_amt", doc4.replace("Billed amount: $2,300.00\n", "")),
        ("garbled_amt", doc4.replace("$2,300.00", "$###")),
    ]
    for name, txt in denied_variants:
        ws = setup_workspace_copy(tmp_path / name)
        (ws["documents"] / f"DOC-{name}.txt").write_text(txt, encoding="utf-8")
        res = run_cli(
            ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"],
            ws["config"], ws["sops"], provider=prov_spec, extra_pythonpath=tmp_path,
        )
        assert res.returncode == 0, res.stderr
        dec = read_jsonl(ws["logs"] / "decisions.jsonl")[0]
        assert dec["human_review"] is True, f"{name} must be flagged for human review"
        assert "draft_appeal" not in dec["executed_tools"], f"{name} must never execute draft_appeal"
        if name != "garbled_amt":
            audit = read_jsonl(ws["logs"] / "audit.jsonl")
            denies = [e for e in audit if e["event"] == "policy_decision" and e["data"].get("decision") == "deny" and e["data"].get("tool") == "draft_appeal"]
            assert denies, f"{name}: expected policy_decision deny for draft_appeal in audit"
