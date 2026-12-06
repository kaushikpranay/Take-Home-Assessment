"""Fail early if any tracked Python file needs Python 3.10+ (the project must run on 3.9)."""

from __future__ import annotations

import ast
import pathlib
import re
import subprocess

from tests.edge.helpers import REPO_ROOT


def _tracked_python_files() -> list[pathlib.Path]:
    out = subprocess.run(["git", "ls-files", "*.py"], cwd=REPO_ROOT, capture_output=True, text=True)
    if out.returncode == 0 and out.stdout.strip():
        return [REPO_ROOT / f for f in out.stdout.splitlines()]
    return [p for p in REPO_ROOT.rglob("*.py") if ".venv" not in p.parts and "__pycache__" not in p.parts]


def test_python_files_parse_as_python_39_and_avoid_310_only_calls() -> None:
    files = _tracked_python_files()
    assert len(files) > 50
    problems: list[str] = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT).as_posix()
        try:
            tree = ast.parse(source, filename=rel, feature_version=(3, 9))
        except SyntaxError as exc:
            problems.append(f"{rel}: syntax needs Python 3.10+ ({exc.msg})")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "zip":
                if any(k.arg == "strict" for k in node.keywords):
                    problems.append(f"{rel}:{node.lineno}: zip(strict=...) needs Python 3.10+")
        if re.search(r"^\s*match\s+\S.*:\s*$", source, re.MULTILINE) and "case " in source:
            problems.append(f"{rel}: looks like a match statement (Python 3.10+)")
    assert not problems, problems
