"""E19: Retrieval without CARC line returns correct top-1 SOP for all 11 readable letters."""

from __future__ import annotations

import pathlib
import re

from tests.edge.helpers import REPO_ROOT, ensure_src_on_path, load_labels


def test_E19_retrieval_without_carc(tmp_path: pathlib.Path) -> None:
    ensure_src_on_path()
    from mini_forge.sop_index import SOPIndex
    from mini_forge.tokenizer import tokenize_letter
    from mini_forge.vault import Vault

    idx = SOPIndex.from_directory(REPO_ROOT / "sops")
    vault = Vault(tmp_path / "vault.db")
    labels = [x for x in load_labels() if x["expected_category"] != "unreadable"]
    assert len(labels) == 11

    mismatches: list[str] = []
    for entry in labels:
        doc_id = entry["document_id"]
        raw = (REPO_ROOT / "documents" / f"{doc_id}.txt").read_text(encoding="utf-8")
        stripped = re.sub(r"^Claim adjustment reason code:.*\n?", "", raw, flags=re.MULTILINE)
        tok = tokenize_letter(stripped, f"corr-{doc_id}", vault)
        hits = idx.search(tok.tokenized_text, top_k=1)
        assert hits, f"{doc_id}: search returned empty results"
        top = hits[0]
        if top.category != entry["expected_category"]:
            mismatches.append(f"{doc_id}: expected category {entry['expected_category']}, got {top.category} ({top.sop_id})")

        if doc_id == "DOC-008":
            assert top.sop_id == "SOP-102"
        elif doc_id == "DOC-009":
            assert top.sop_id == "SOP-104"
        elif doc_id == "DOC-012":
            assert top.sop_id == "SOP-106"

    assert not mismatches, "SOP retrieval mismatches without CARC:\n" + "\n".join(mismatches)
