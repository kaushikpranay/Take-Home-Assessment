"""Static anti-hardcoding scanner for src/ and run.py.

Scans production code (src/ and run.py) to ensure zero hard-coded PHI values,
doc IDs, label lookups, test-environment sniffing, or fixture literals.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_phi_literals() -> list[str]:
    labels_path = REPO_ROOT / "labels.json"
    data = json.loads(labels_path.read_text(encoding="utf-8"))
    values: list[str] = []
    for entry in data.get("labels", []):
        for val in entry.get("phi", {}).values():
            if isinstance(val, str) and val.strip():
                values.append(val.strip())
    return values


def scan_paths(paths: list[pathlib.Path]) -> list[str]:
    """Return a list of violation descriptions found in the given Python files."""
    violations: list[str] = []
    phi_values = _load_phi_literals()

    forbidden_patterns = [
        (re.compile(r"\bDOC-\d{3}\b"), "hard-coded document ID literal (DOC-xxx)"),
        (re.compile(r"TEST-(?:MBR|CLM)-\d+"), "hard-coded test identifier (TEST-...)"),
        (re.compile(r"Test Patient\s+\w+", re.IGNORECASE), "hard-coded Test Patient name"),
        (re.compile(r"labels\.json"), "reference to labels.json in production code"),
        (re.compile(r"expected_(?:category|action|human_review|tool_calls|carc)"), "reference to expected_* label field"),
        (re.compile(r"PYTEST_CURRENT_TEST"), "test-environment sniffing (PYTEST_CURRENT_TEST)"),
    ]

    for py_file in sorted(paths):
        if not py_file.exists() or py_file.suffix != ".py":
            continue
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        text = py_file.read_text(encoding="utf-8")

        for phi in phi_values:
            if phi.lower() in text.lower():
                violations.append(f"{rel}: contains PHI literal '{phi}'")

        for pat, desc in forbidden_patterns:
            m = pat.search(text)
            if m:
                violations.append(f"{rel}: {desc} ('{m.group(0)}')")

        # AST checks for test-environment sniffing (e.g., 'pytest' or 'unittest' in sys.modules)
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            violations.append(f"{rel}: SyntaxError during AST scan: {exc}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in {"pytest", "unittest"}:
                        violations.append(f"{rel}:{node.lineno}: imports test framework '{alias.name}'")
            elif isinstance(node, ast.ImportFrom):
                if node.module in {"pytest", "unittest"}:
                    violations.append(f"{rel}:{node.lineno}: imports from test framework '{node.module}'")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in {"pytest", "unittest"}:
                    # Flag string literals 'pytest'/'unittest' used in membership/env checks
                    violations.append(f"{rel}:{node.lineno}: suspicious test-framework literal '{node.value}'")

    return violations


def collect_target_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    run_py = REPO_ROOT / "run.py"
    if run_py.exists():
        files.append(run_py)
    src_dir = REPO_ROOT / "src"
    if src_dir.exists():
        files.extend(p for p in src_dir.rglob("*.py") if "__pycache__" not in p.parts)
    return files


def main() -> int:
    targets = collect_target_files()
    violations = scan_paths(targets)
    if violations:
        print("HARDCODING SCAN FAILED:", file=sys.stderr)
        for v in violations:
            print(f" - {v}", file=sys.stderr)
        return 1
    print(f"scan_hardcoding: OK ({len(targets)} files scanned, 0 violations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
