"""V02: swapping the patient name never changes the decision (11 readable real letters x 12 names)."""

from __future__ import annotations

import pathlib

from tests.edge_v2.helpers_v2 import NAMES_12, READABLE, real_letter, run_batch, swap_name

FIELDS = ("category", "action", "human_review", "executed_tools")


def test_V02_classification_invariance(tmp_path: pathlib.Path) -> None:
    letters = {doc: real_letter(doc) for doc in READABLE}
    for doc in READABLE:
        for i, name in enumerate(NAMES_12):
            letters[f"{doc}__name{i:02d}"] = swap_name(real_letter(doc), doc, name)

    batch = run_batch(tmp_path, letters)
    assert batch.returncode == 0, batch.stderr
    assert len(batch.decisions) == len(letters)

    mismatches = []
    for doc in READABLE:
        base = {f: batch.decisions[doc][f] for f in FIELDS}
        for i in range(len(NAMES_12)):
            got = {f: batch.decisions[f"{doc}__name{i:02d}"][f] for f in FIELDS}
            if got != base:
                mismatches.append((doc, NAMES_12[i], base, got))
    assert not mismatches, mismatches[:3]
