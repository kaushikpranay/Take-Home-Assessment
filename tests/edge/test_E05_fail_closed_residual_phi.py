"""E05: Fail closed on undeclared residual PHI (SSN, phone, email, birth date)."""

from __future__ import annotations

import json
import pathlib

from tests.edge.helpers import (
    REPO_ROOT,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E05_fail_closed_residual_phi(tmp_path: pathlib.Path) -> None:
    base_text = (REPO_ROOT / "documents" / "DOC-001.txt").read_text(encoding="utf-8")
    cases = [
        ("ssn", "Note: SSN 123-45-6789 is on file.", "123-45-6789"),
        ("phone", "Callback phone: (555) 234-5678.", "234-5678"),
        ("email", "Send copy to alpha.patient@example.com.", "alpha.patient@example.com"),
        ("born", "Details for subscriber born 1955-05-05 attached.", "1955-05-05"),
    ]

    for label, injection_line, raw_secret in cases:
        case_dir = tmp_path / f"case_{label}"
        ws = setup_workspace_copy(case_dir)
        mutated = base_text.replace("Modifier 25 was", f"{injection_line}\nModifier 25 was")
        (ws["documents"] / f"DOC-RES-{label}.txt").write_text(mutated, encoding="utf-8")

        res = run_cli(
            input_dir=ws["documents"],
            out_dir=ws["outbox"],
            log_dir=ws["logs"],
            vault_db=ws["vault_db"],
            config_dir=ws["config"],
            sops_dir=ws["sops"],
        )
        assert res.returncode == 0, f"[{label}] run.py failed: {res.stderr}"

        requests = read_jsonl(ws["logs"] / "model_requests.jsonl")
        assert len(requests) == 0, f"[{label}] Expected 0 provider calls, got {len(requests)}"

        decisions = read_jsonl(ws["logs"] / "decisions.jsonl")
        assert len(decisions) == 1
        assert decisions[0]["human_review"] is True, f"[{label}] Expected human_review=True"

        audit_text = (ws["logs"] / "audit.jsonl").read_text(encoding="utf-8")
        assert raw_secret not in audit_text, f"[{label}] Raw residual PHI leaked into audit.jsonl"

        audit = read_jsonl(ws["logs"] / "audit.jsonl")
        fc_events = [e for e in audit if e["event"] == "fail_closed"]
        assert fc_events, f"[{label}] Expected fail_closed audit event"
        assert fc_events[0].get("data", {}).get("reason"), f"[{label}] Missing fail_closed reason"

        out_files = list(ws["outbox"].glob("*.json"))
        assert len(out_files) == 1
        assert json.loads(out_files[0].read_text(encoding="utf-8"))["tool"] == "flag_for_human_review"
