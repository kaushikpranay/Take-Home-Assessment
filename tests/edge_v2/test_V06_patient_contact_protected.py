"""V06: patient-attributed contact details are never delivered anywhere in raw form."""

from __future__ import annotations

import pathlib

from tests.edge_v2.helpers_v2 import real_letter, run_batch, with_paragraph

CASES = [
    ("phone_labelled", "Patient phone: (312) 555-0147", "555-0147"),
    ("email_labelled", "Member email: priya.nair@example.com", "priya.nair@example.com"),
    ("ssn", "SSN: 123-45-6789", "123-45-6789"),
    ("address_labelled", "Patient address: 12 Elm Street, Springfield, IL 62704", "12 elm street"),
    ("cell_prose", "Patient's cell 312-555-0147 on file.", "555-0147"),
    ("callback_no_cue", "Callback: 312-555-0147.", "555-0147"),
    ("mixed_payer_and_patient", "Provider Services: 1-800-555-0142\nPatient phone: 312-555-0147", "555-0147"),
]


def test_V06_patient_contact_protected(tmp_path: pathlib.Path) -> None:
    letters = {}
    for doc in ("DOC-001", "DOC-006"):
        for label_, line, _secret in CASES:
            letters[f"{doc}__{label_}"] = with_paragraph(real_letter(doc), line)
    batch = run_batch(tmp_path, letters)
    assert batch.returncode == 0, batch.stderr

    audit_blob = batch.audit_blob()
    for key in letters:
        secret = next(s for (n, _l, s) in CASES if key.endswith("__" + n)).lower()
        assert secret not in batch.request_blob(key), f"{key}: raw contact detail reached the provider"
        assert secret not in audit_blob, f"{key}: raw contact detail reached the audit log"
        assert secret not in batch.outbox_text(key), f"{key}: raw contact detail reached the outbox"
        closed = [e for e in batch.audit_for(key) if e["event"] == "fail_closed"]
        if closed:
            assert not batch.requests_for(key), f"{key}: fail-closed letter still called the provider"
            assert batch.decisions[key]["human_review"] is True
