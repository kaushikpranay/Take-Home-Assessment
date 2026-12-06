"""The runner's last-resort handler: a crash inside one letter's pipeline flags it and the batch continues."""

from __future__ import annotations

import pathlib

from tests.edge.helpers import REPO_ROOT, read_jsonl, run_cli, setup_workspace_copy

BAD = '''
class ScriptedProvider:
    model_name = "mock-malformed"
    def generate(self, system_prompt, messages, tools):
        return {"content": "", "tool_calls": "not-a-list", "prompt_tokens": 1, "completion_tokens": 1}
'''


def test_pipeline_exception_is_isolated_and_flagged(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path / "ws")
    for d in ("DOC-001", "DOC-006"):
        (ws["documents"] / f"{d}.txt").write_text((REPO_ROOT / "documents" / f"{d}.txt").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "badprov.py").write_text(BAD, encoding="utf-8")
    res = run_cli(ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"],
                  provider="badprov:ScriptedProvider", extra_pythonpath=tmp_path)
    assert res.returncode == 0, res.stderr
    decisions = {d["doc_id"]: d for d in read_jsonl(ws["logs"] / "decisions.jsonl")}
    assert set(decisions) == {"DOC-001", "DOC-006"}
    for d in decisions.values():
        assert d["human_review"] is True and d["executed_tools"] == ["flag_for_human_review"]
    errors = [e for e in read_jsonl(ws["logs"] / "audit.jsonl") if e["event"] == "error"]
    assert {e["doc_id"] for e in errors} == {"DOC-001", "DOC-006"}
    assert "letter_pipeline" in {e["data"]["stage"] for e in errors}
