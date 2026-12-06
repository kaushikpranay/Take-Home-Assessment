"""V13: verify_frozen never claims a check it did not run, and detects tampering with or without tags."""

from __future__ import annotations

import hashlib
import os
import pathlib
import shutil
import subprocess
import sys

from tests.edge.helpers import REPO_ROOT


def _git(repo: pathlib.Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _make_repo(tmp: pathlib.Path) -> pathlib.Path:
    repo = tmp / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "suite").mkdir(parents=True) if False else (repo / "tests" / "suite").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "verify_frozen.py", repo / "scripts" / "verify_frozen.py")
    (repo / "labels.json").write_text('{"labels": []}\n', encoding="utf-8")
    (repo / "tests" / "suite" / "test_a.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
    (repo / "docs" / "DATA_MANIFEST.sha256").write_text(f"{digest(repo / 'labels.json')}  labels.json\n", encoding="utf-8")
    (repo / "tests" / "suite" / "MANIFEST.sha256").write_text(
        f"{digest(repo / 'tests/suite/test_a.py')}  tests/suite/test_a.py\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "freeze")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "docs" / "FREEZE_REGISTRY.txt").write_text(
        f"tests/suite | tests/suite/MANIFEST.sha256 | {base} | {base} | \n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "registry")
    return repo


def _run(repo: pathlib.Path, *args: str, path_env: str | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if path_env is not None:
        env["PATH"] = path_env
    return subprocess.run([sys.executable, str(repo / "scripts" / "verify_frozen.py"), *args],
                          cwd=repo, env=env, capture_output=True, text=True)


def test_V13_verify_frozen_honesty(tmp_path: pathlib.Path) -> None:
    repo = _make_repo(tmp_path)

    ok = _run(repo)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "all frozen checks passed" in ok.stdout and "SKIPPED" not in ok.stdout

    # (a) a tag is never required: delete any tag and it still verifies via commit hashes.
    _git(repo, "tag", "edge-frozen")
    _git(repo, "tag", "-d", "edge-frozen")
    assert _run(repo).returncode == 0

    # (b) git unavailable: must say SKIPPED and fail, unless explicitly allowed.
    empty = tmp_path / "nogit"
    empty.mkdir()
    nog = _run(repo, path_env=str(empty))
    assert nog.returncode == 1 and "GIT CHECK SKIPPED" in nog.stdout
    assert "all frozen checks passed" not in nog.stdout and "diff clean" not in nog.stdout
    allowed = _run(repo, "--allow-no-git", path_env=str(empty))
    assert allowed.returncode == 0 and "SKIPPED" in allowed.stdout and "NOT fully verified" in allowed.stdout

    # (e) baseline commit missing from the repository -> skipped, not silently passed.
    reg = repo / "docs" / "FREEZE_REGISTRY.txt"
    good = reg.read_text(encoding="utf-8")
    reg.write_text(good.replace(good.split("|")[3].strip(), "0" * 40), encoding="utf-8")
    missing = _run(repo)
    assert missing.returncode == 1 and "SKIPPED" in missing.stdout and "all frozen checks passed" not in missing.stdout
    reg.write_text(good, encoding="utf-8")

    # (c) one byte of a frozen test changed (committed or not) -> FAIL.
    test_file = repo / "tests" / "suite" / "test_a.py"
    original = test_file.read_text(encoding="utf-8")
    test_file.write_text(original.replace("True", "False"), encoding="utf-8")
    assert _run(repo).returncode == 1
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "tamper")
    tampered = _run(repo)
    assert tampered.returncode == 1 and "[FAIL]" in tampered.stdout
    test_file.write_text(original, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "restore")

    # (d) an extra file in the frozen suite directory -> FAIL.
    (repo / "tests" / "suite" / "extra_test.py").write_text("def test_b():\n    assert True\n", encoding="utf-8")
    extra = _run(repo)
    assert extra.returncode == 1 and "extra" in extra.stdout.lower()
