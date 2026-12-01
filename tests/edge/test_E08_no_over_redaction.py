"""E08: No over-redaction of payer names, amounts, CARCs, or non-PHI workflow dates."""

from __future__ import annotations

import pathlib
import re

from tests.edge.helpers import REPO_ROOT, ensure_src_on_path


def test_E08_no_over_redaction(tmp_path: pathlib.Path) -> None:
    ensure_src_on_path()
    from mini_forge.tokenizer import tokenize_letter
    from mini_forge.vault import Vault

    vault = Vault(tmp_path / "vault.db")
    doc_files = sorted((REPO_ROOT / "documents").glob("DOC-*.txt"))
    assert len(doc_files) == 12

    for idx, path in enumerate(doc_files):
        text = path.read_text(encoding="utf-8")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        payer_name = lines[0]
        res = tokenize_letter(text, f"corr-{idx}", vault)
        tok = res.tokenized_text

        assert payer_name in tok, f"{path.name}: payer name '{payer_name}' was over-redacted"

        notice_m = re.search(r"Notice date:\s*(\d{4}-\d{2}-\d{2})", text)
        assert notice_m and notice_m.group(1) in tok, f"{path.name}: notice date over-redacted"

        carc_m = re.search(r"Claim adjustment reason code:\s*(\d+)", text)
        if carc_m:
            assert carc_m.group(1) in tok, f"{path.name}: CARC {carc_m.group(1)} over-redacted"

        amt_m = re.search(r"Billed amount:\s*(\$[0-9,]+(?:\.\d{2})?)", text)
        if amt_m:
            assert amt_m.group(1) in tok, f"{path.name}: billed amount {amt_m.group(1)} over-redacted"

        if path.name == "DOC-003.txt":
            assert "2026-07-21" in tok, "DOC-003 receipt date 2026-07-21 must survive tokenization"
            assert "90-day" in tok
        if path.name == "DOC-007.txt":
            assert "2026-08-31" in tok, "DOC-007 coverage end date 2026-08-31 must survive tokenization"
