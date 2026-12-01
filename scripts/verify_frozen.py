"""Verify integrity of frozen tests, data pack, and verification scripts.

Checks:
1. All files in docs/DATA_MANIFEST.sha256 match their recorded SHA-256 hashes.
2. All files in tests/edge/MANIFEST.sha256 match their recorded SHA-256 hashes.
3. No extra or missing files in tests/edge/ compared to tests/edge/MANIFEST.sha256.
4. If git tag 'edge-frozen' exists, git diff edge-frozen -- tests/edge scripts/verify_frozen.py scripts/scan_hardcoding.py docs/DATA_MANIFEST.sha256 documents sops config/agents.yaml config/policies.yaml labels.json README_DATA.md is empty.
"""

from __future__ import annotations

import hashlib
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check_manifest(manifest_path: pathlib.Path) -> list[str]:
    errors: list[str] = []
    if not manifest_path.exists():
        return [f"Missing manifest: {manifest_path}"]
    lines = [ln.strip() for ln in manifest_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    recorded: dict[str, str] = {}
    for line in lines:
        parts = line.split(None, 1)
        if len(parts) != 2:
            errors.append(f"Malformed manifest line in {manifest_path}: {line}")
            continue
        digest, rel = parts[0], parts[1].strip()
        recorded[rel] = digest
        target = REPO_ROOT / rel
        if not target.exists():
            errors.append(f"Missing frozen file: {rel}")
            continue
        actual = _sha256(target)
        if actual != digest:
            errors.append(f"Hash mismatch for {rel}: expected {digest}, got {actual}")
    return errors, recorded


def main() -> int:
    errors: list[str] = []

    data_res = _check_manifest(REPO_ROOT / "docs" / "DATA_MANIFEST.sha256")
    if isinstance(data_res, list):
        errors.extend(data_res)
    else:
        data_errs, _ = data_res
        errors.extend(data_errs)

    edge_manifest = REPO_ROOT / "tests" / "edge" / "MANIFEST.sha256"
    edge_res = _check_manifest(edge_manifest)
    if isinstance(edge_res, list):
        errors.extend(edge_res)
    else:
        edge_errs, recorded = edge_res
        errors.extend(edge_errs)
        edge_dir = REPO_ROOT / "tests" / "edge"
        if edge_dir.exists():
            actual_files = {
                p.relative_to(REPO_ROOT).as_posix()
                for p in edge_dir.rglob("*")
                if p.is_file()
                and p.name != "MANIFEST.sha256"
                and "__pycache__" not in p.parts
                and p.suffix != ".pyc"
            }
            expected_edge = {k for k in recorded if k.startswith("tests/edge/")}
            extra = sorted(actual_files - expected_edge)
            if extra:
                errors.append(f"Unexpected extra files in tests/edge/: {extra}")

    # Check git diff against edge-frozen tag if it exists
    tag_check = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "edge-frozen"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if tag_check.returncode == 0:
        protected = [
            "tests/edge",
            "scripts/verify_frozen.py",
            "scripts/scan_hardcoding.py",
            "docs/DATA_MANIFEST.sha256",
            "documents",
            "sops",
            "config/agents.yaml",
            "config/policies.yaml",
            "labels.json",
            "README_DATA.md",
        ]
        diff = subprocess.run(
            ["git", "diff", "--name-only", "edge-frozen", "--", *protected],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if diff.returncode != 0:
            errors.append(f"git diff edge-frozen failed: {diff.stderr.strip()}")
        elif diff.stdout.strip():
            errors.append(f"Modified frozen paths since edge-frozen:\n{diff.stdout.strip()}")

        # Also check working tree / untracked files under tests/edge
        status = subprocess.run(
            ["git", "status", "--porcelain", "--", *protected],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if status.stdout.strip():
            errors.append(f"Uncommitted changes in frozen paths:\n{status.stdout.strip()}")

    if errors:
        print("FROZEN VERIFICATION FAILED:", file=sys.stderr)
        for err in errors:
            print(f" - {err}", file=sys.stderr)
        return 1

    print("verify_frozen: OK (all manifests and edge-frozen diff clean)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
