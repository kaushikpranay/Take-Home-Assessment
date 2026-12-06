"""V05: the payer's own contact details are not PHI and must not fail-close a clean letter."""

from __future__ import annotations

import pathlib

from tests.edge_v2.helpers_v2 import READABLE, real_letter, run_batch, with_paragraph

FOOTERS = [
    "Provider Services: 1-800-555-0142",
    "Provider Services (312) 555-0199",
    "Contact Provider Services at +1 312 555 0199 for help.",
    "Call Provider Services at 312.555.0199.",
    "Provider Services 800-555-0142 ext. 204",
    "Fax: (312) 555-0111",
    "Email Provider Services at providerservices@sunrise-mutual.example",
    "Visit https://www.sunrise-mutual.example/appeals for details.",
    "Send appeals to: Appeals Department, 100 Main Street, Springfield, IL 62705",
]
LETTERHEAD_ADDRESS = "Claims Department\nP.O. Box 4471\nSpringfield, IL 62705"


def test_V05_payer_contact_not_phi(tmp_path: pathlib.Path) -> None:
    bases = [d for d in READABLE if d != "DOC-012"][:8]
    letters = {d: real_letter(d) for d in bases}
    for d in bases:
        for i, footer in enumerate(FOOTERS):
            letters[f"{d}__f{i}"] = with_paragraph(real_letter(d), footer)
        first, rest = real_letter(d).split("\n", 1)
        letters[f"{d}__letterhead"] = first + "\n" + LETTERHEAD_ADDRESS + "\n" + rest

    batch = run_batch(tmp_path, letters)
    assert batch.returncode == 0, batch.stderr
    bad = []
    for key in letters:
        base = key.split("__")[0]
        fc = [e for e in batch.audit_for(key) if e["event"] == "fail_closed"]
        got = {f: batch.decisions[key][f] for f in ("category", "action", "human_review", "executed_tools")}
        want = {f: batch.decisions[base][f] for f in got}
        if fc or not batch.requests_for(key) or got != want:
            bad.append((key, [e["data"] for e in fc], got["category"], want["category"]))
    assert not bad, bad[:5]
