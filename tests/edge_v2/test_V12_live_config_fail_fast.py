"""V12: live mode fails fast without an explicit model/region; pricing can never make live calls free."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

from tests.edge.helpers import REPO_ROOT, ensure_src_on_path, setup_workspace_copy

ensure_src_on_path()


def _live(tmp_path: pathlib.Path, env_over: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], pathlib.Path]:
    ws = setup_workspace_copy(tmp_path)
    (ws["documents"] / "DOC-001.txt").write_text((REPO_ROOT / "documents" / "DOC-001.txt").read_text(encoding="utf-8"), encoding="utf-8")
    env = os.environ.copy()
    env.update({"PYTHONPATH": os.pathsep.join([str(REPO_ROOT), str(REPO_ROOT / "src")])})
    env.update(env_over)
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "run.py"), "--input", str(ws["documents"]), "--config-dir", str(ws["config"]),
         "--sops-dir", str(ws["sops"]), "--out-dir", str(ws["outbox"]), "--log-dir", str(ws["logs"]),
         "--vault-db", str(ws["vault_db"]), "--mode", "live"],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    return res, ws["logs"]


def test_V12_live_config_fail_fast(tmp_path: pathlib.Path) -> None:
    res, logs = _live(tmp_path / "a", {"BEDROCK_MODEL_ID": "", "AWS_REGION": "us-east-1", "AWS_DEFAULT_REGION": "us-east-1"})
    assert res.returncode != 0 and "BEDROCK_MODEL_ID" in res.stderr, res.stderr
    assert not (logs / "model_requests.jsonl").exists() or not (logs / "model_requests.jsonl").read_text(encoding="utf-8").strip()

    res, logs = _live(tmp_path / "b", {"BEDROCK_MODEL_ID": "some.model-v1", "AWS_REGION": "", "AWS_DEFAULT_REGION": ""})
    assert res.returncode != 0 and "AWS_REGION" in res.stderr, res.stderr

    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    m = re.search(r"^BEDROCK_MODEL_ID=(.*)$", example, re.MULTILINE)
    assert m is not None
    value = m.group(1).strip()
    assert value == "" or (value.startswith("<") and value.endswith(">")), f"concrete default model id: {value!r}"
    assert "access to" in example.lower()

    from mini_forge.config import load_pricing_config

    pricing = load_pricing_config(REPO_ROOT / "config" / "pricing.yaml")
    assert pricing.compute_cost("totally-unknown-model", 100_000, 100_000) > 0
    assert pricing.compute_cost("mock-anything", 100_000, 100_000) == 0
    missing = load_pricing_config(tmp_path / "nope.yaml")
    assert missing.compute_cost("totally-unknown-model", 100_000, 100_000) > 0
