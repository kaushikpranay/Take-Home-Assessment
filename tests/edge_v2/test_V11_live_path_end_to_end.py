"""V11: the live (Bedrock) path, driven by a fake client, matches mock decisions and leaks nothing."""

from __future__ import annotations

import json
import pathlib
import re

from tests.edge_v2.helpers_v2 import fold, load_labels, name_parts, real_letter, run_batch

FAKE = "tests.edge_v2.fakes:FakeBedrock"
FIELDS = ("category", "action", "human_review", "executed_tools")


def test_V11_live_path_end_to_end(tmp_path: pathlib.Path) -> None:
    docs = {f"DOC-{i:03d}": real_letter(f"DOC-{i:03d}") for i in range(1, 13)}
    mock = run_batch(tmp_path / "mock", docs)
    log = tmp_path / "fake_bedrock.jsonl"
    live = run_batch(
        tmp_path / "live", docs, mode="live", provider=FAKE,
        extra_env={"FAKE_BEDROCK_LOG": str(log), "MINI_FORGE_RETRY_BACKOFF_SECONDS": "0"},
    )
    assert live.returncode == 0, live.stderr
    for d in docs:
        assert {f: live.decisions[d][f] for f in FIELDS} == {f: mock.decisions[d][f] for f in FIELDS}, d

    payloads = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]
    assert len(payloads) >= 12
    blob = fold(json.dumps(payloads, ensure_ascii=False)).lower()
    for lab in load_labels():
        for value in lab["phi"].values():
            assert fold(value).lower() not in blob, (lab["document_id"], "PHI value in converse kwargs")
        for part in name_parts(lab["phi"]["patient_name"]):
            if part.lower() in ("patient", "test"):
                continue
            assert not re.search(rf"(?<!\w){re.escape(part.lower())}(?!\w)", blob), part

    costs = [e["data"]["cost_usd"] for e in live.audit if e["event"] == "model_call"]
    assert costs and all(c > 0 for c in costs), "live-path cost must be computed from usage and be > 0"

    # Token limit enforced on the live path: huge reported usage aborts and flags the letter.
    over = run_batch(
        tmp_path / "over", {"DOC-001": docs["DOC-001"]}, mode="live", provider=FAKE,
        extra_env={"FAKE_BEDROCK_USAGE_TOKENS": "19990", "FAKE_BEDROCK_LOG": str(tmp_path / "o.jsonl")},
    )
    assert any(e["event"] == "limit_exceeded" for e in over.audit)
    assert over.decisions["DOC-001"]["human_review"] is True

    # Cost limit enforced on the live path: ~19.9K input tokens at the default price exceed $0.05
    # while staying under the 20,000-token limit, so only the cost limit can stop the run.
    cost = run_batch(
        tmp_path / "cost", {"DOC-001": docs["DOC-001"]}, mode="live", provider=FAKE,
        extra_env={"FAKE_BEDROCK_USAGE_TOKENS": "19900", "FAKE_BEDROCK_LOG": str(tmp_path / "c.jsonl")},
    )
    limits = [e["data"]["limit_type"] for e in cost.audit if e["event"] == "limit_exceeded"]
    assert limits == ["cost"], limits
    assert cost.decisions["DOC-001"]["human_review"] is True

    # Throttling: bounded retries, then flagged, no crash, only a flag file in the outbox.
    thr = run_batch(
        tmp_path / "thr", {"DOC-001": docs["DOC-001"]}, mode="live", provider=FAKE,
        extra_env={"FAKE_BEDROCK_THROTTLE": "1", "MINI_FORGE_RETRY_BACKOFF_SECONDS": "0",
                   "FAKE_BEDROCK_LOG": str(tmp_path / "t.jsonl")},
    )
    assert thr.returncode == 0, thr.stderr
    attempts = (tmp_path / "t.jsonl").read_text(encoding="utf-8").count("\n")
    assert 1 < attempts <= 5, attempts
    assert thr.decisions["DOC-001"]["human_review"] is True
    assert thr.tools("DOC-001") == ["flag_for_human_review"]
