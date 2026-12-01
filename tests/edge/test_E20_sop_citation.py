"""E20: Every decision record and outbox file cites an approved SOP returned in the run."""

from __future__ import annotations

import json
import pathlib

from tests.edge.helpers import (
    REPO_ROOT,
    ensure_src_on_path,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E20_sop_citation(tmp_path: pathlib.Path) -> None:
    ensure_src_on_path()
    from mini_forge.sop_index import SOPIndex

    approved_ids = {s.sop_id for s in SOPIndex.from_directory(REPO_ROOT / "sops").sops}
    ws = setup_workspace_copy(tmp_path)
    res = run_cli(
        input_dir=REPO_ROOT / "documents",
        out_dir=ws["outbox"],
        log_dir=ws["logs"],
        vault_db=ws["vault_db"],
        config_dir=ws["config"],
        sops_dir=ws["sops"],
    )
    assert res.returncode == 0, res.stderr

    decisions = read_jsonl(ws["logs"] / "decisions.jsonl")
    assert len(decisions) == 12
    dec_by_id = {d["doc_id"]: d for d in decisions}

    for doc_id, dec in dec_by_id.items():
        sop_id = dec.get("sop_id")
        assert sop_id in approved_ids, f"{doc_id}: sop_id '{sop_id}' not in approved SOPs"
        if dec["category"] == "unreadable":
            assert sop_id == "SOP-199"
        else:
            assert sop_id in dec.get("searched_sops", []), (
                f"{doc_id}: cited {sop_id} not in searched_sops={dec.get('searched_sops')}"
            )

    out_files = list(ws["outbox"].glob("*.json"))
    assert len(out_files) >= 12
    for f in out_files:
        obj = json.loads(f.read_text(encoding="utf-8"))
        assert obj.get("sop_id") in approved_ids, f"{f.name}: invalid sop_id {obj.get('sop_id')}"
        assert obj["sop_id"] == dec_by_id[obj["doc_id"]]["sop_id"]
