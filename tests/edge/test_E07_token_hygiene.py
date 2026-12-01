"""E07: Token hygiene — randomness, opacity, intra-letter consistency, vault scoping."""

from __future__ import annotations

import pathlib
import re

from tests.edge.helpers import REPO_ROOT, ensure_src_on_path, load_labels


def test_E07_token_hygiene(tmp_path: pathlib.Path) -> None:
    ensure_src_on_path()
    from mini_forge.tokenizer import tokenize_letter
    from mini_forge.vault import Vault

    vault = Vault(tmp_path / "vault.db")
    doc1 = (REPO_ROOT / "documents" / "DOC-001.txt").read_text(encoding="utf-8")
    doc12 = (REPO_ROOT / "documents" / "DOC-012.txt").read_text(encoding="utf-8")
    doc1_phi = next(x["phi"] for x in load_labels() if x["document_id"] == "DOC-001")

    res1 = tokenize_letter(doc1, "corr-run-1", vault)
    res2 = tokenize_letter(doc1, "corr-run-2", vault)

    assert not res1.fail_closed
    assert not res2.fail_closed

    # Two runs produce different tokens for the same PHI value
    for field in ("patient_name", "date_of_birth", "member_id", "claim_number", "date_of_service"):
        t1 = res1.tokens[field]
        t2 = res2.tokens[field]
        assert t1 != t2, f"Expected fresh random token per run for {field}, got {t1}"
        assert re.match(r"^\[[A-Z_]+_[0-9a-f]{6,16}\]$", t1), f"Invalid token format: {t1}"

        # Token must not contain any PHI substring
        raw_val = doc1_phi[field].lower()
        suffix = t1.rsplit("_", 1)[-1].rstrip("]").lower()
        assert raw_val not in t1.lower()
        for tok_part in re.split(r"[\s\-]+", raw_val):
            if len(tok_part) >= 4:
                assert tok_part not in suffix, f"Token suffix {suffix} leaked PHI chunk {tok_part}"

        # Vault round-trip returns exact original and is scoped by correlation_id
        resolved = vault.resolve("corr-run-1", t1)
        assert resolved == (field, doc1_phi[field])
        assert vault.resolve("corr-run-2", t1) is None

    # Same value in same letter gets the same token (DOC-012 has name + DOB twice)
    res12 = tokenize_letter(doc12, "corr-doc12", vault)
    assert res12.tokenized_text.count(res12.tokens["patient_name"]) == 2
    assert res12.tokenized_text.count(res12.tokens["date_of_birth"]) == 2
