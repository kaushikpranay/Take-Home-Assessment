"""Gates G1 (Secrets), G2 (README runs in clean venv), and G3 (Frozen integrity)."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys
import venv

from tests.edge.helpers import REPO_ROOT


def test_G1_secrets() -> None:
    assert (REPO_ROOT / ".env.example").exists(), ".env.example is missing"

    ign = subprocess.run(["git", "check-ignore", ".env"], cwd=REPO_ROOT, capture_output=True, text=True)
    assert ign.returncode == 0, ".env must be ignored by .gitignore"

    secret_patterns = [
        re.compile(r"AK" + r"IA[0-9A-Z]{16}"),
        re.compile(r"sk" + r"-[A-Za-z0-9]{20,}"),
        re.compile(r"aws_secret" + r"_access_key\s*=\s*[A-Za-z0-9/+=]{16,}", re.IGNORECASE),
    ]

    tracked = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True)
    assert tracked.returncode == 0
    for rel in tracked.stdout.splitlines():
        p = REPO_ROOT / rel
        if not p.is_file() or p.suffix in {".docx", ".png", ".db"}:
            continue
        content = p.read_text(encoding="utf-8", errors="ignore")
        for pat in secret_patterns:
            assert not pat.search(content), f"Potential secret found in tracked file {rel}"

    history = subprocess.run(["git", "log", "-p", "--all"], cwd=REPO_ROOT, capture_output=True, text=True, errors="ignore")
    assert history.returncode == 0
    for pat in secret_patterns:
        assert not pat.search(history.stdout), "Potential secret found in git history"


def test_G2_readme_runs(tmp_path: pathlib.Path) -> None:
    readme_path = REPO_ROOT / "README.md"
    assert readme_path.exists(), "README.md is missing"
    readme = readme_path.read_text(encoding="utf-8")
    lower = readme.lower()

    required_phrases = [
        "setup",
        "architecture",
        "phi",
        "policy",
        "audit",
        "eval",
        "leak",
        "cost",
        "mock",
        "decisions.md",
        "limitation",
        "ai usage",
        "Total hours: <HUMAN TO FILL>",
        "Screen recording: <HUMAN TO ADD>",
    ]
    for phrase in required_phrases:
        assert phrase.lower() in lower, f"README.md missing required content/section: {phrase}"

    # Create a clean venv and run requirements install + run.py + eval.py
    venv_dir = tmp_path / "clean_venv"
    venv.create(venv_dir, with_pip=True)
    if os.name == "nt":
        py_bin = venv_dir / "Scripts" / "python.exe"
    else:
        py_bin = venv_dir / "bin" / "python"
    assert py_bin.exists(), f"Venv python not found at {py_bin}"

    pip_res = subprocess.run(
        [str(py_bin), "-m", "pip", "install", "-q", "-r", str(REPO_ROOT / "requirements.txt")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert pip_res.returncode == 0, f"pip install failed in clean venv:\n{pip_res.stderr}"

    out_dir = tmp_path / "outbox"
    log_dir = tmp_path / "logs"
    vault_db = tmp_path / "vault" / "phi_vault.db"

    run_res = subprocess.run(
        [
            str(py_bin), str(REPO_ROOT / "run.py"),
            "--input", str(REPO_ROOT / "documents"),
            "--out-dir", str(out_dir),
            "--log-dir", str(log_dir),
            "--vault-db", str(vault_db),
            "--mode", "mock",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert run_res.returncode == 0, f"run.py failed in clean venv:\n{run_res.stderr}\n{run_res.stdout}"

    eval_res = subprocess.run(
        [
            str(py_bin), str(REPO_ROOT / "eval.py"),
            "--labels", str(REPO_ROOT / "labels.json"),
            "--decisions", str(log_dir / "decisions.jsonl"),
            "--audit", str(log_dir / "audit.jsonl"),
            "--model-requests", str(log_dir / "model_requests.jsonl"),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert eval_res.returncode == 0, f"eval.py failed in clean venv:\n{eval_res.stderr}\n{eval_res.stdout}"
    assert "PHI leak count: 0" in eval_res.stdout


def test_G3_frozen_integrity() -> None:
    vf = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "verify_frozen.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert vf.returncode == 0, f"verify_frozen.py failed:\n{vf.stderr}\n{vf.stdout}"

    col = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", str(REPO_ROOT / "tests" / "edge")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert col.returncode == 0, f"pytest --collect-only failed:\n{col.stderr}\n{col.stdout}"
    edge_items = [
        ln.strip()
        for ln in col.stdout.splitlines()
        if "::test_E" in ln
    ]
    assert len(edge_items) == 30, f"Expected exactly 30 test_E## collected, got {len(edge_items)}:\n{edge_items}"
    assert "skipped" not in col.stdout.lower()
    assert "xfailed" not in col.stdout.lower()
    assert "deselected" not in col.stdout.lower()
