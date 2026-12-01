"""E01: Zero PHI leak across all 12 real denial letters."""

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


def test_E01_zero_leak_real_data(tmp_path: pathlib.Path) -> None:
    ws = setup_workspace_copy(tmp_path)
    res = run_cli(
        input_dir=REPO_ROOT / "documents",
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res.returncode == 0, f"run.py failed: {res.stderr}\n{res.stdout}"

    req_path = ws["logs"] / "model_requests.jsonl"
    assert req_path.exists(), "model_requests.jsonl was not created"
    requests = read_jsonl(req_path)
    assert len(requests) >= 11, f"Expected >= 11 model requests (readable letters), got {len(requests)}"

    all_phi: list[tuple[str, str]] = []
    for entry in load_labels():
        doc_id = entry["document_id"]
        for val in phi_variants(entry["phi"]):
            all_phi.append((doc_id, val))

    leaks: list[str] = []
    for idx, req in enumerate(requests):
        serialized = json.dumps(req, ensure_ascii=False)
        norm_payload = normalize_ws(serialized)
        for doc_id, val in all_phi:
            norm_val = normalize_ws(val)
            if norm_val and norm_val in norm_payload:
                leaks.append(f"req[{idx}] doc={req.get('doc_id')} leaked {doc_id} value '{val}'")

    assert not leaks, "PHI leaks found in model requests:\n" + "\n".join(leaks)
