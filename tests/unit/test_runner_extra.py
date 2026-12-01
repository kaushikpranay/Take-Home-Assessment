"""Supplementary unit test verifying genuine latin-1 input handling in runner.py."""

from __future__ import annotations

import pathlib

from tests.edge.helpers import REPO_ROOT, read_jsonl, run_cli, setup_workspace_copy


def test_runner_handles_genuine_latin1_file(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    doc1 = (REPO_ROOT / "documents" / "DOC-001.txt").read_text(encoding="utf-8")
    clean_ascii_base = doc1.replace("\u2013", "-").replace("Northstar Health Plan", "Santé Health Plan")
    (ws["documents"] / "DOC-LATIN1.txt").write_bytes(clean_ascii_base.encode("latin-1"))

    res = run_cli(ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"])
    assert res.returncode == 0, res.stderr
    decs = read_jsonl(ws["logs"] / "decisions.jsonl")
    assert len(decs) == 1
    assert decs[0]["doc_id"] == "DOC-LATIN1"
    assert decs[0]["category"] == "missing_or_invalid_info"
