"""E29: No hard-coding — static scan clean + dynamic behavior from modified config & SOPs."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys

import yaml

from tests.edge.helpers import (
    REPO_ROOT,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
)


def test_E29_no_hardcoding(tmp_path: pathlib.Path) -> None:
    # 1. Static hard-coding scan
    scan = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "scan_hardcoding.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert scan.returncode == 0, f"scan_hardcoding.py failed:\n{scan.stderr}\n{scan.stdout}"

    # 2. Dynamic proof: rename queue in policies.yaml and change Action: in SOP-101
    ws = setup_workspace_copy(tmp_path)
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws["documents"] / "DOC-001.txt")

    pol = yaml.safe_load((ws["config"] / "policies.yaml").read_text(encoding="utf-8"))
    pol["work_queues"]["custom_fix_action"] = "Custom Billing Desk"
    (ws["config"] / "policies.yaml").write_text(yaml.safe_dump(pol), encoding="utf-8")

    sop101_path = ws["sops"] / "SOP-101_missing_or_invalid_info.md"
    sop101_text = sop101_path.read_text(encoding="utf-8").replace(
        "Action: correct_and_resubmit",
        "Action: custom_fix_action",
    )
    sop101_path.write_text(sop101_text, encoding="utf-8")

    res = run_cli(ws["documents"], ws["outbox"], ws["logs"], ws["vault_db"], ws["config"], ws["sops"])
    assert res.returncode == 0, res.stderr

    dec = read_jsonl(ws["logs"] / "decisions.jsonl")[0]
    assert dec["action"] == "custom_fix_action", f"Expected dynamic action from SOP, got {dec}"
    assert dec["queue"] == "Custom Billing Desk", f"Expected dynamic queue from policies.yaml, got {dec}"

    out_files = list(ws["outbox"].glob("*.json"))
    assert len(out_files) == 1
    out_obj = json.loads(out_files[0].read_text(encoding="utf-8"))
    assert out_obj["action"] == "custom_fix_action"
    assert out_obj["queue"] == "Custom Billing Desk"
