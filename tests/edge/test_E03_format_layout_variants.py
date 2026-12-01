"""E03: Format and layout variants of PHI in body are tokenized with 0 leaks."""

from __future__ import annotations

import json
import pathlib

from tests.edge.helpers import (
    REPO_ROOT,
    load_labels,
    normalize_ws,
    phi_variants,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E03_format_layout_variants(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    base_text = (REPO_ROOT / "documents" / "DOC-001.txt").read_text(encoding="utf-8")
    doc1_phi = next(x["phi"] for x in load_labels() if x["document_id"] == "DOC-001")

    # Mutated Variant A: ALL CAPS header, Last, First, line break, double spaces, CRLF
    mutated_a = base_text.replace("Patient: Test Patient Alpha", "Patient: TEST PATIENT ALPHA")
    mutated_a = mutated_a.replace(
        "Modifier 25 was",
        "Member Alpha, Test Patient (also listed as Test  Patient\nAlpha and Test  Patient  Alpha) had Modifier 25",
    )
    mutated_a = mutated_a.replace("\n", "\r\n")
    (ws["documents"] / "DOC-001_VAR_A.txt").write_bytes(mutated_a.encode("utf-8"))

    # Mutated Variant B: multiple date formats for DOB and DOS in body
    mutated_b = base_text.replace(
        "Modifier 25 was",
        "Member DOB 02/11/1962 (11-Feb-1962 / February 11, 1962) with service on 08/14/2026 (14-Aug-2026 / August 14, 2026); Modifier 25 was",
    )
    (ws["documents"] / "DOC-001_VAR_B.txt").write_text(mutated_b, encoding="utf-8")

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
    assert len(requests) >= 2, "Expected both variant letters to be processed by model"

    forbidden = phi_variants(doc1_phi) + ["Alpha, Test Patient", "TEST PATIENT ALPHA"]
    for idx, req in enumerate(requests):
        norm_req = normalize_ws(json.dumps(req, ensure_ascii=False))
        for item in forbidden:
            norm_item = normalize_ws(item)
            assert norm_item not in norm_req, f"Leaked variant '{item}' in request {idx}"
