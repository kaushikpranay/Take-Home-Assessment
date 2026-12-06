"""V07: legitimate symbols are not "garble"; real corruption still is."""

from __future__ import annotations

import pathlib
import random

from tests.edge_v2.helpers_v2 import real_letter, run_batch, with_paragraph

SYMBOL_TEXT = (
    "Claim # 123 pending; see the 50% adjustment & the R&D memo (N/A for this payer)... "
    "Email billing@sunrise-mutual.example or visit https://a.example/b?x=1&y=2 for $45.00 detail."
)
HEADER_PREFIXES = ("Patient", "Date of birth", "Member ID", "Claim number", "Date of service", "Billed amount",
                   "Notice date", "Claim adjustment reason code")


def _corrupt(text: str, rate: float, seed: int, symbols: bool) -> str:
    rng = random.Random(seed)
    out_lines = []
    for ln in text.split("\n"):
        if ln.startswith(HEADER_PREFIXES) or not ln.strip():
            out_lines.append(ln)
            continue
        chars = []
        for ch in ln:
            if ch.isalpha() and rng.random() < rate:
                chars.append(rng.choice("#@%*0123456789~^") if symbols else rng.choice("abcdefghij"))
            else:
                chars.append(ch)
        out_lines.append("".join(chars))
    return "\n".join(out_lines)


def test_V07_garble_symbols(tmp_path: pathlib.Path) -> None:
    clean = ("DOC-001", "DOC-006", "DOC-007", "DOC-003")
    letters = {d: real_letter(d) for d in clean}
    letters.update({f"{d}__symbols": with_paragraph(real_letter(d), SYMBOL_TEXT) for d in clean})
    letters["DOC-011"] = real_letter("DOC-011")
    for i, d in enumerate(("DOC-001", "DOC-002", "DOC-003", "DOC-006", "DOC-007", "DOC-008")):
        letters[f"{d}__garbled{i}"] = _corrupt(real_letter(d), 0.30, seed=100 + i, symbols=True)
    for i, d in enumerate(("DOC-001", "DOC-007")):
        letters[f"{d}__typos{i}"] = _corrupt(real_letter(d), 0.01, seed=7 + i, symbols=False)

    batch = run_batch(tmp_path, letters)
    assert batch.returncode == 0, batch.stderr

    for key in letters:
        closed = [e for e in batch.audit_for(key) if e["event"] == "fail_closed"]
        n_req = len(batch.requests_for(key))
        if key in clean:
            assert not closed and n_req >= 1
        elif "__symbols" in key or "__typos" in key:
            assert not closed and n_req >= 1, f"{key}: wrongly treated as unreadable: {[e['data'] for e in closed]}"
            if "__symbols" in key:
                base = key.split("__")[0]
                assert batch.decisions[key]["category"] == batch.decisions[base]["category"], key
        elif key == "DOC-011":
            assert closed and n_req == 0
        else:
            assert closed and n_req == 0, f"{key}: corrupted letter was sent to the model"
            d = batch.decisions[key]
            assert (d["category"], d["action"], d["human_review"]) == ("unreadable", "human_review", True)
