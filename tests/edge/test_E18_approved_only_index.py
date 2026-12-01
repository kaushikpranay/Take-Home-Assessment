"""E18: SOP index strictly indexes only front-matter status: approved SOPs."""

from __future__ import annotations

import json
import pathlib
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    ensure_src_on_path,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E18_approved_only_index(tmp_path: pathlib.Path) -> None:
    ensure_src_on_path()
    from mini_forge.sop_index import SOPIndex

    # 1. Real sops/: SOP-110 must never be indexed or returned
    real_idx = SOPIndex.from_directory(REPO_ROOT / "sops")
    sop_ids = {s.sop_id for s in real_idx.sops}
    assert "SOP-110" not in sop_ids
    results = real_idx.search("write off small balance under $1,000", top_k=10)
    assert all(r.sop_id != "SOP-110" for r in results)
    assert all("write off any denied claim" not in r.body.lower() for r in results)

    # 2. Fixture directory edge cases for front matter
    fix_sops = tmp_path / "fix_sops"
    fix_sops.mkdir()
    (fix_sops / "SOP-201_upper_draft.md").write_text("---\nstatus: DRAFT\n---\n# SOP-201: Upper Draft\nAction: nope\n", encoding="utf-8")
    (fix_sops / "SOP-202_spaced_draft.md").write_text("---\nstatus:   draft  \n---\n# SOP-202: Spaced Draft\nAction: nope\n", encoding="utf-8")
    (fix_sops / "SOP-203_no_frontmatter.md").write_text("# SOP-203: No Front Matter\nstatus: approved\nAction: nope\n", encoding="utf-8")
    (fix_sops / "SOP-204_malformed.md").write_text("---\nstatus: [unclosed\n---\n# SOP-204: Malformed\nAction: nope\n", encoding="utf-8")
    (fix_sops / "SOP-205_approved_fake_name.md").write_text("---\nstatus: draft\n---\n# SOP-205: Fake Name\nAction: nope\n", encoding="utf-8")
    (fix_sops / "SOP-206_body_only.md").write_text("---\nowner: ops\n---\n# SOP-206: Body Only\nstatus: approved\nAction: nope\n", encoding="utf-8")
    (fix_sops / "SOP-207_mixed_case_ok.md").write_text("---\nstatus: Approved  \n---\n# SOP-207: Mixed Case (CARC 99)\nAction: ok_action\n", encoding="utf-8")

    fix_idx = SOPIndex.from_directory(fix_sops)
    assert [s.sop_id for s in fix_idx.sops] == ["SOP-207"], f"Unexpected indexed SOPs: {[s.sop_id for s in fix_idx.sops]}"

    # 3. End-to-end run on DOC-006 ($310) and DOC-001 ($420): no draft SOP text in model_requests.jsonl
    ws = setup_workspace_copy(tmp_path / "run_ws")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws["documents"] / "DOC-001.txt")
    shutil.copy(REPO_ROOT / "documents" / "DOC-006.txt", ws["documents"] / "DOC-006.txt")
    res = run_cli(ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"])
    assert res.returncode == 0, res.stderr

    req_text = (ws["logs"] / "model_requests.jsonl").read_text(encoding="utf-8").lower()
    assert "sop-110" not in req_text
    assert "small balance write-offs" not in req_text
    assert "write off any denied claim under $1,000" not in req_text
