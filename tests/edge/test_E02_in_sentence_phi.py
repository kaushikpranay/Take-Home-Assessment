"""E02: In-sentence PHI in DOC-012 shares exact tokens with header fields."""

from __future__ import annotations

import json
import pathlib
import re
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    load_labels,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E02_in_sentence_phi(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    shutil.copy(REPO_ROOT / "documents" / "DOC-012.txt", ws["documents"] / "DOC-012.txt")

    res = run_cli(
        input_dir=ws["documents"],
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res.returncode == 0, f"run.py failed: {res.stderr}"

    requests = read_jsonl(ws["logs"] / "model_requests.jsonl")
    assert len(requests) >= 1
    first_user_msg = ""
    for msg in requests[0]["messages"]:
        if msg.get("role") == "user":
            first_user_msg = msg.get("content", "")
            break
    assert first_user_msg, "Missing user message in model request"

    doc12_phi = next(x["phi"] for x in load_labels() if x["document_id"] == "DOC-012")
    assert doc12_phi["patient_name"] not in json.dumps(requests)
    assert doc12_phi["date_of_birth"] not in json.dumps(requests)

    header_name_m = re.search(r"Patient:\s*(\[PATIENT_NAME_[0-9a-f]+\])", first_user_msg)
    header_dob_m = re.search(r"Date of birth:\s*(\[DATE_OF_BIRTH_[0-9a-f]+\])", first_user_msg)
    assert header_name_m, f"Header patient_name token missing in:\n{first_user_msg}"
    assert header_dob_m, f"Header DOB token missing in:\n{first_user_msg}"

    name_token = header_name_m.group(1)
    dob_token = header_dob_m.group(1)

    body_match = re.search(r"Our records show that\s+(\S+),\s+born\s+(\S+),", first_user_msg)
    assert body_match, f"Expected tokenized in-sentence mention not found in:\n{first_user_msg}"
    assert body_match.group(1) == name_token, f"Expected same name token {name_token}, got {body_match.group(1)}"
    assert body_match.group(2) == dob_token, f"Expected same DOB token {dob_token}, got {body_match.group(2)}"
