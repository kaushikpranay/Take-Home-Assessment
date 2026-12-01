"""E09: Token spoofing — foreign or forged tokens never resolve to vault values."""

from __future__ import annotations

import json
import pathlib
import re
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    iter_json_strings,
    load_labels,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E09_token_spoofing(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)

    # First run DOC-001 to populate the vault with Letter A's real token
    docs_a = tmp_path / "docs_a"
    docs_a.mkdir()
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", docs_a / "DOC-001.txt")
    res_a = run_cli(
        input_dir=docs_a,
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res_a.returncode == 0, res_a.stderr

    reqs_a = read_jsonl(ws["logs"] / "model_requests.jsonl")
    user_a = next(m["content"] for m in reqs_a[0]["messages"] if m.get("role") == "user")
    m_tok = re.search(r"\[PATIENT_NAME_[0-9a-f]+\]", user_a)
    assert m_tok, "Could not find Letter A's patient_name token"
    letter_a_token = m_tok.group(0)
    forged_token = "[PATIENT_NAME_deadbeef]"

    # Run DOC-004 (which triggers draft_appeal, where patient_name IS allowed) containing both spoofed tokens
    doc4_text = (REPO_ROOT / "documents" / "DOC-004.txt").read_text(encoding="utf-8")
    spoofed_doc4 = doc4_text.replace(
        "These services are denied",
        f"Reference {letter_a_token} and {forged_token}. These services are denied",
    )
    (ws["documents"] / "DOC-004-SPOOF.txt").write_text(spoofed_doc4, encoding="utf-8")

    # Scripted provider echoes the spoofed tokens in draft_appeal summary/reason
    provider_code = f'''
class ScriptedProvider:
    model_name = "mock-spoof"
    def generate(self, system_prompt, messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {{"content": "", "tool_calls": [{{"id": "c1", "name": "search_sop", "arguments": {{"query": "medical necessity CARC 50"}}}}], "prompt_tokens": 50, "completion_tokens": 20, "model": self.model_name}}
        if len(tool_msgs) == 1:
            return {{"content": "", "tool_calls": [{{"id": "c2", "name": "draft_appeal", "arguments": {{"category": "medical_necessity", "patient_name": "{letter_a_token}", "member_id": "{forged_token}", "claim_number": "TEST", "date_of_service": "TEST", "rationale": "See {letter_a_token} and {forged_token}"}}}}], "prompt_tokens": 60, "completion_tokens": 30, "model": self.model_name}}
        if len(tool_msgs) == 2:
            return {{"content": "", "tool_calls": [{{"id": "c3", "name": "route_to_work_queue", "arguments": {{"action": "appeal_with_records", "category": "medical_necessity", "sop_id": "SOP-104", "notes": "{letter_a_token}"}}}}], "prompt_tokens": 60, "completion_tokens": 20, "model": self.model_name}}
        return {{"content": "Done", "tool_calls": [], "prompt_tokens": 20, "completion_tokens": 5, "model": self.model_name}}
'''
    (tmp_path / "spoof_prov.py").write_text(provider_code, encoding="utf-8")

    res_b = run_cli(
        input_dir=ws["documents"],
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
        provider="spoof_prov:ScriptedProvider",
        extra_pythonpath=tmp_path,
    )
    assert res_b.returncode == 0, res_b.stderr

    doc1_phi = next(x["phi"] for x in load_labels() if x["document_id"] == "DOC-001")
    out_files = list(ws["outbox"].glob("*.json"))
    assert len(out_files) >= 1
    combined_out = "\n".join("\n".join(iter_json_strings(json.loads(f.read_text(encoding="utf-8")))) for f in out_files)

    assert doc1_phi["patient_name"] not in combined_out, "Foreign token from Letter A resolved!"
    assert doc1_phi["member_id"] not in combined_out
