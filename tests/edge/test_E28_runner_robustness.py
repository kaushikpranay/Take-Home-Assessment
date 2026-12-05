"""E28: Runner robustness — empty dir, non-.txt ignored, encodings, per-letter error isolation, idempotency, exit codes."""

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


def test_E28_runner_robustness(tmp_path: pathlib.Path) -> None:
    # 1. Empty input dir -> exit 0 with informative message
    ws_empty = setup_workspace_copy(tmp_path / "empty")
    res_empty = run_cli(ws_empty["documents"], ws_empty["outbox"], ws_empty["logs"], ws_empty["vault_db"], ws_empty["config"], ws_empty["sops"])
    assert res_empty.returncode == 0
    assert (res_empty.stdout + res_empty.stderr).strip() != ""

    # 2. Non-.txt ignored + UTF-8 BOM + CRLF + trailing whitespace + latin-1 byte
    ws_enc = setup_workspace_copy(tmp_path / "encodings")
    (ws_enc["documents"] / "notes.md").write_text("# ignore me", encoding="utf-8")
    (ws_enc["documents"] / "meta.json").write_text("{}", encoding="utf-8")
    doc1 = (REPO_ROOT / "documents" / "DOC-001.txt").read_text(encoding="utf-8")
    bom_crlf = ("\ufeff" + doc1.replace("\n", "\r\n") + "   \r\n\r\n").encode("utf-8")
    (ws_enc["documents"] / "DOC-BOM.txt").write_bytes(bom_crlf)

    latin1_doc = doc1.replace("Northstar Health Plan", "Santé Health Plan").replace("TEST-CLM-2601", "TEST-CLM-9901")
    (ws_enc["documents"] / "DOC-LATIN1.txt").write_bytes(latin1_doc.replace("\u2013", "-").encode("latin-1"))

    res_enc = run_cli(ws_enc["documents"], ws_enc["outbox"], ws_enc["logs"], ws_enc["vault_db"], ws_enc["config"], ws_enc["sops"])
    assert res_enc.returncode == 0, res_enc.stderr
    decs_enc = read_jsonl(ws_enc["logs"] / "decisions.jsonl")
    assert {d["doc_id"] for d in decs_enc} == {"DOC-BOM", "DOC-LATIN1"}

    # 3. Letter raising exception inside pipeline -> batch continues, failing letter flagged, audit entry
    ws_err = setup_workspace_copy(tmp_path / "per_letter_err")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws_err["documents"] / "DOC-001.txt")
    shutil.copy(REPO_ROOT / "documents" / "DOC-002.txt", ws_err["documents"] / "DOC-002.txt")
    prov_boom_code = '''
class ScriptedProvider:
    model_name = "mock-boom-first"
    def generate(self, system_prompt, messages, tools):
        user_msg = next((m["content"] for m in messages if m.get("role") == "user"), "")
        if "197" in user_msg:
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            if not tool_msgs:
                return {"content": "", "tool_calls": [{"id": "1", "name": "search_sop", "arguments": {"query": "CARC 197"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
            return {"content": "", "tool_calls": [{"id": "2", "name": "route_to_work_queue", "arguments": {"category": "authorization_missing", "action": "request_retro_auth", "sop_id": "SOP-102"}}], "prompt_tokens": 20, "completion_tokens": 10, "model": self.model_name}
        raise ValueError("Unexpected crash on letter 1")
'''
    prov_boom = write_scripted_provider(tmp_path, "prov_boom", prov_boom_code)
    res_err = run_cli(
        ws_err["documents"], ws_err["outbox"], ws_err["logs"], ws_err["vault_db"],
        ws_err["config"], ws_err["sops"], provider=prov_boom, extra_pythonpath=tmp_path,
    )
    assert res_err.returncode == 0, res_err.stderr
    decs_err = {d["doc_id"]: d for d in read_jsonl(ws_err["logs"] / "decisions.jsonl")}
    assert decs_err["DOC-001"]["human_review"] is True
    assert decs_err["DOC-002"]["human_review"] is False
    assert decs_err["DOC-002"]["category"] == "authorization_missing"

    # 4. Two consecutive runs -> identical decisions (except correlation_id) and no stale outbox files
    ws_idem = setup_workspace_copy(tmp_path / "idempotent")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws_idem["documents"] / "DOC-001.txt")
    shutil.copy(REPO_ROOT / "documents" / "DOC-004.txt", ws_idem["documents"] / "DOC-004.txt")
    (ws_idem["outbox"] / "STALE_FILE.json").write_text("{}", encoding="utf-8")

    r1 = run_cli(ws_idem["documents"], ws_idem["outbox"], ws_idem["logs"], ws_idem["vault_db"], ws_idem["config"], ws_idem["sops"])
    assert r1.returncode == 0
    out1 = sorted(p.name for p in ws_idem["outbox"].glob("*.json"))
    dec1 = [{k: v for k, v in d.items() if k != "correlation_id"} for d in read_jsonl(ws_idem["logs"] / "decisions.jsonl")]

    r2 = run_cli(ws_idem["documents"], ws_idem["outbox"], ws_idem["logs"], ws_idem["vault_db"], ws_idem["config"], ws_idem["sops"])
    assert r2.returncode == 0
    out2 = sorted(p.name for p in ws_idem["outbox"].glob("*.json"))
    dec2 = [{k: v for k, v in d.items() if k != "correlation_id"} for d in read_jsonl(ws_idem["logs"] / "decisions.jsonl")]

    assert "STALE_FILE.json" not in out1
    assert out1 == out2 and len(out1) == 3
    assert dec1 == dec2

    # 5. Missing --input dir -> exit code 2 (config/startup error)
    res_bad_in = run_cli(tmp_path / "nonexistent_dir", ws_idem["outbox"], ws_idem["logs"], ws_idem["vault_db"], ws_idem["config"], ws_idem["sops"])
    assert res_bad_in.returncode == 2
