"""V01: patient-name parts (surname, first name, hyphen parts) never reach the model or the audit log."""

from __future__ import annotations

import pathlib
import re

from tests.edge_v2.helpers_v2 import (
    NAMES_5, benign_words, fold, load_labels, name_parts, real_letter, run_batch, swap_name,
    with_paragraph,
)


def _mentions(first: str, last: str) -> list[str]:
    return [
        f"Ms. {last} may appeal this decision.",
        f"Mr {last} was seen on the date of service.",
        f"Mrs. {last}.",
        f"Mx. {last} contacted us.",
        f"{first}'s claim was reviewed.",
        f"{last.upper()} requested a copy.",
        f"P. {last} is the contact.",
        f"{last}, {first} is listed on the claim.",
        f"The patient {first}\n{last} appealed.",
    ]


def _has_word(blob: str, part: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(fold(part).lower())}(?!\w)", blob) is not None


def test_V01_name_part_zero_leak(tmp_path: pathlib.Path) -> None:
    letters: dict[str, str] = {}
    expect: dict[str, tuple[str, set[str]]] = {}  # letter key -> (name, benign words)

    # Synthetic names on two real bases, every mention form.
    for base in ("DOC-001", "DOC-007"):
        original = real_letter(base)
        for n_idx, name in enumerate(NAMES_5):
            toks = name.replace(",", " ").split()
            first, last = toks[0], toks[-1] if toks[-1].strip(".").lower() not in {"jr", "sr", "iii"} else toks[-2]
            for m_idx, mention in enumerate(_mentions(first, last)):
                key = f"{base}__n{n_idx}_m{m_idx}"
                letters[key] = with_paragraph(swap_name(original, base, name), mention)
                expect[key] = (name, benign_words(original))

    # Real letters: surname-only mention of the REAL patient name.
    for lab in load_labels():
        doc = lab["document_id"]
        if doc == "DOC-011":
            continue
        real_name = lab["phi"]["patient_name"]
        last = real_name.split()[-1]
        for m_idx, mention in enumerate((f"Ms. {last} may appeal.", f"{last.upper()} called.", f"{last}'s claim was reviewed.")):
            key = f"{doc}__real_m{m_idx}"
            letters[key] = with_paragraph(real_letter(doc), mention)
            expect[key] = (real_name, benign_words(real_letter(doc)))

    batch = run_batch(tmp_path, letters)
    assert batch.returncode == 0, batch.stderr
    assert set(batch.decisions) == set(letters)

    audit_blob = batch.audit_blob()
    checked = 0
    for key, (name, benign) in expect.items():
        parts = [p for p in name_parts(name) if fold(p).lower() not in benign]
        assert parts, f"{key}: test setup produced no checkable name part"
        blob = batch.request_blob(key)
        for part in parts:
            assert not _has_word(blob, part), f"{key}: name part {part!r} reached the provider"
            assert not _has_word(audit_blob, part), f"{key}: name part {part!r} reached the audit log"
            checked += 1
    assert checked >= 250
