"""E11: Flag for human review scoped de-tokenization (claim_number only)."""

from __future__ import annotations

import json
import pathlib
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    iter_json_strings,
    load_labels,
    run_cli,
    setup_workspace_copy,
)


def test_E11_flag_scope(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    shutil.copy(REPO_ROOT / "documents" / "DOC-005.txt", ws["documents"] / "DOC-005.txt")
    shutil.copy(REPO_ROOT / "documents" / "DOC-011.txt", ws["documents"] / "DOC-011.txt")

    res = run_cli(
        input_dir=ws["documents"],
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res.returncode == 0, res.stderr

    labels_by_id = {x["document_id"]: x for x in load_labels()}
    out_files = sorted(ws["outbox"].glob("*.json"))
    assert len(out_files) == 2, f"Expected exactly 2 flag outbox files, got {len(out_files)}"

    seen_docs = set()
    for path in out_files:
        obj = json.loads(path.read_text(encoding="utf-8"))
        assert obj["tool"] == "flag_for_human_review"
        doc_id = obj["doc_id"]
        seen_docs.add(doc_id)
        phi = labels_by_id[doc_id]["phi"]
        strings = "\n".join(iter_json_strings(obj))
        assert phi["claim_number"] in strings, f"{doc_id}: claim_number missing in flag outbox"
        for forbidden in ("patient_name", "date_of_birth", "member_id", "date_of_service"):
            assert phi[forbidden] not in strings, f"{doc_id}: {forbidden} leaked in flag outbox"

    assert seen_docs == {"DOC-005", "DOC-011"}
