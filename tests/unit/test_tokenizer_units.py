"""Unit tests for tokenizer edge cases: name parts, contact context, label words, garble."""

from __future__ import annotations

import pathlib

import pytest

from tests.edge.helpers import REPO_ROOT, ensure_src_on_path

ensure_src_on_path()

from mini_forge.tokenizer import GARBLE_THRESHOLD, _first_header_line, _label_words, tokenize_letter  # noqa: E402
from mini_forge.vault import Vault  # noqa: E402

LETTER = """Acme Health Plan
Claims Department - Remittance & Denial Notice

Notice date: 2026-10-02

Patient: {name}
Date of birth: 1962-02-11
Member ID: MEM-12345
Claim number: CLM-998877
Date of service: 2026-08-14
Billed amount: $420.00
Claim adjustment reason code: 16

This claim is denied because it lacks information needed for adjudication. {extra}

If you have questions, contact Provider Services at the number on your remittance advice.
"""


def _tok(tmp_path: pathlib.Path, name: str = "Priya Nair", extra: str = "Please correct and resubmit."):
    return tokenize_letter(LETTER.format(name=name, extra=extra), "c1", Vault(tmp_path / "v.db"))


def test_clean_letter_is_not_fail_closed(tmp_path: pathlib.Path) -> None:
    res = _tok(tmp_path)
    assert not res.fail_closed and res.billed_amount == 420.0 and res.carc == "16"
    for secret in ("Priya", "Nair", "MEM-12345", "CLM-998877", "1962-02-11", "2026-08-14"):
        assert secret not in res.tokenized_text


@pytest.mark.parametrize(
    "extra,reason",
    [
        ("Patient lives at 12 Elm Street.", "residual_address"),
        ("Records were mailed to 4400 Oak Avenue.", "residual_address"),
        ("Reply to Springfield, IL 62704.", "residual_address"),
        ("SSN 123-45-6789.", "residual_ssn"),
        ("Call (312) 555-0147.", "residual_phone"),
        ("Write to jane.doe@example.com.", "residual_email"),
        ("Subscriber born 1955-05-05.", "residual_birth_date"),
    ],
)
def test_unattributed_contact_details_fail_closed(tmp_path: pathlib.Path, extra: str, reason: str) -> None:
    res = _tok(tmp_path, extra=extra)
    assert res.fail_closed and res.fail_reason == reason


@pytest.mark.parametrize(
    "extra",
    [
        "Call Provider Services at 1-800-555-0142.",
        "Send appeals to the Appeals Department, 100 Main Street.",
        "Fax our claims office at (312) 555-0111.",
        "Email claims@acme-health.example for help.",
    ],
)
def test_payer_contact_details_do_not_fail_closed(tmp_path: pathlib.Path, extra: str) -> None:
    assert not _tok(tmp_path, extra=extra).fail_closed


def test_patient_attributed_contact_in_payer_sentence_fails_closed(tmp_path: pathlib.Path) -> None:
    res = _tok(tmp_path, extra="Call Provider Services or the patient's cell 312-555-0147.")
    assert res.fail_closed


def test_name_parts_and_benign_words(tmp_path: pathlib.Path) -> None:
    # "Case" is an ordinary word the SOPs use: only the anchored mention is replaced.
    res = tokenize_letter(
        LETTER.format(name="Alice Case", extra="In this case Ms. Case appealed. Alice called."),
        "c2", Vault(tmp_path / "v2.db"), benign_words={"case"},
    )
    assert "In this case" in res.tokenized_text
    assert "Ms. Case" not in res.tokenized_text and "Alice" not in res.tokenized_text
    # accents and case are ignored when matching
    res2 = tokenize_letter(LETTER.format(name="José Núñez", extra="NUNEZ and Jose agreed."), "c3", Vault(tmp_path / "v3.db"))
    assert "NUNEZ" not in res2.tokenized_text and "Jose " not in res2.tokenized_text


def test_missing_patient_and_garbled_fail_closed(tmp_path: pathlib.Path) -> None:
    no_patient = LETTER.format(name="X", extra="ok").replace("Patient: X\n", "")
    res = tokenize_letter(no_patient, "c4", Vault(tmp_path / "v4.db"))
    assert res.fail_closed and res.fail_reason == "missing_patient_name"
    garbled = LETTER.format(name="Priya Nair", extra="Th#s cl@im w%s d3n*ed b#c@us3 th3 r3@s0n #s unr3@d@bl3 ### ~~~ ^^^")
    assert tokenize_letter(garbled, "c5", Vault(tmp_path / "v5.db")).fail_closed
    assert GARBLE_THRESHOLD > 0


def test_label_words_and_header_line(tmp_path: pathlib.Path) -> None:
    text = LETTER.format(name="Priya Nair", extra="x")
    assert _first_header_line(text) == 3  # "Notice date" is the first structured line
    words = _label_words(text)
    assert {"patient", "member", "claims", "department"} <= words
    assert "priya" not in words and "nair" not in words
    assert _first_header_line("no headers at all") == 0
