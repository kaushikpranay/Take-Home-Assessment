"""Verify integrity of frozen test suites, the data pack and verification scripts.

Registry-driven: ``docs/FREEZE_REGISTRY.txt`` (append-only) lists every frozen suite as

    suite_dir | manifest_path | original_commit | baseline_commit | allowed_changes

For every suite this script runs, and prints one PASS / FAIL / SKIPPED line per check:
  1. manifest hashes match and no extra or missing files exist in the suite directory;
  2. ``git diff`` of the suite directory against ``baseline_commit`` is empty and the working tree
     of that directory is clean (the commit HASH is used, so a missing tag cannot disable it);
  3. the only files that changed between ``original_commit`` and ``baseline_commit`` are the
     ``allowed_changes`` declared in the registry (human-authorized amendments, see
     docs/TEST_AMENDMENTS.md).
It also checks the data pack manifest and, against the first suite's baseline commit, that the data
pack and the verification scripts are unchanged.

"all frozen checks passed" is printed ONLY if every check ran and passed. If git or a baseline
commit is unavailable the git checks are reported as SKIPPED and the exit code is 1, unless
``--allow-no-git`` is given (then 0, with a loud SKIPPED line). Exit codes: 0 pass, 1 fail/skipped.
Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import shutil
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REGISTRY = REPO_ROOT / "docs" / "FREEZE_REGISTRY.txt"
DATA_MANIFEST = REPO_ROOT / "docs" / "DATA_MANIFEST.sha256"

PROTECTED_AGAINST_BASELINE = [
    "documents",
    "sops",
    "config/agents.yaml",
    "config/policies.yaml",
    "labels.json",
    "README_DATA.md",
    "docs/DATA_MANIFEST.sha256",
    "scripts/scan_hardcoding.py",
    "scripts/verify_frozen.py",
]

Result = tuple[str, str, str]  # (status, check name, detail)


def _sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True)


def _read_manifest(path: pathlib.Path) -> tuple[dict[str, str], list[str]]:
    recorded: dict[str, str] = {}
    problems: list[str] = []
    if not path.exists():
        return recorded, [f"missing manifest {path.relative_to(REPO_ROOT).as_posix()}"]
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            problems.append(f"malformed manifest line: {line}")
            continue
        recorded[parts[1].strip()] = parts[0]
    for rel, digest in recorded.items():
        target = REPO_ROOT / rel
        if not target.exists():
            problems.append(f"missing frozen file {rel}")
        elif _sha256(target) != digest:
            problems.append(f"hash mismatch {rel}")
    return recorded, problems


def _parse_registry() -> list[dict[str, object]]:
    suites: list[dict[str, object]] = []
    if not REGISTRY.exists():
        return suites
    for line in REGISTRY.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cells = [c.strip() for c in line.split("|")]
        if len(cells) != 5:
            suites.append({"error": f"malformed registry line: {line}"})
            continue
        suites.append({
            "dir": cells[0],
            "manifest": cells[1],
            "original": cells[2],
            "baseline": cells[3],
            "allowed": {a.strip() for a in cells[4].split(";") if a.strip()},
        })
    return suites


def _suite_files_check(suite_dir: str, manifest_rel: str) -> Result:
    recorded, problems = _read_manifest(REPO_ROOT / manifest_rel)
    base = REPO_ROOT / suite_dir
    actual = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in base.rglob("*")
        if p.is_file()
        and p.name != "MANIFEST.sha256"
        and "__pycache__" not in p.parts
        and p.suffix != ".pyc"
    } if base.exists() else set()
    expected = {k for k in recorded if k.startswith(suite_dir + "/")}
    if actual - expected:
        problems.append(f"unexpected extra files {sorted(actual - expected)}")
    if expected - actual:
        problems.append(f"missing files {sorted(expected - actual)}")
    name = f"{suite_dir}: manifest hashes + file set"
    return ("FAIL", name, "; ".join(problems)) if problems else ("PASS", name, f"{len(expected)} files")


def _commit_exists(commit: str) -> bool:
    return _git("cat-file", "-e", f"{commit}^{{commit}}").returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify frozen suites, data pack and scripts")
    parser.add_argument("--allow-no-git", action="store_true", help="exit 0 even if git checks are skipped")
    args = parser.parse_args()

    results: list[Result] = []

    recorded, problems = _read_manifest(DATA_MANIFEST)
    results.append(
        ("FAIL", "data pack manifest", "; ".join(problems))
        if problems
        else ("PASS", "data pack manifest", f"{len(recorded)} files")
    )

    suites = _parse_registry()
    if not suites:
        results.append(("FAIL", "freeze registry", "docs/FREEZE_REGISTRY.txt has no suites"))

    git_ok = shutil.which("git") is not None
    git_reason = "" if git_ok else "git executable not found"

    for entry in suites:
        if "error" in entry:
            results.append(("FAIL", "freeze registry", str(entry["error"])))
            continue
        sdir, manifest = str(entry["dir"]), str(entry["manifest"])
        original, baseline = str(entry["original"]), str(entry["baseline"])
        allowed: set[str] = entry["allowed"]  # type: ignore[assignment]
        results.append(_suite_files_check(sdir, manifest))

        if not git_ok:
            results.append(("SKIPPED", f"{sdir}: git diff vs baseline", git_reason))
            results.append(("SKIPPED", f"{sdir}: allowed amendments only", git_reason))
            continue
        missing = sorted(c[:12] for c in {original, baseline} if not _commit_exists(c))
        if missing:
            reason = f"commit(s) not available locally: {missing}"
            results.append(("SKIPPED", f"{sdir}: git diff vs baseline", reason))
            results.append(("SKIPPED", f"{sdir}: allowed amendments only", reason))
            continue

        diff = _git("diff", "--name-only", baseline, "--", sdir)
        status = _git("status", "--porcelain", "--", sdir)
        detail = " ".join(x for x in (diff.stdout.strip(), status.stdout.strip()) if x)
        label = f"{sdir}: git diff vs baseline {baseline[:7]}"
        results.append(
            ("FAIL", label, f"changed/uncommitted: {detail}") if detail else ("PASS", label, "clean")
        )
        changed = {
            f for f in _git("diff", "--name-only", original, baseline, "--", sdir).stdout.split() if f
        }
        illegal = sorted(changed - allowed)
        label = f"{sdir}: allowed amendments only"
        results.append(
            ("FAIL", label, f"unauthorized changes since original freeze: {illegal}")
            if illegal
            else (
                "PASS",
                label,
                f"{len(changed)} declared change(s)" if changed else "no changes since original freeze",
            )
        )

    first_baseline = next((str(s["baseline"]) for s in suites if "baseline" in s), None)
    if first_baseline and git_ok and _commit_exists(first_baseline):
        d = _git("diff", "--name-only", first_baseline, "--", *PROTECTED_AGAINST_BASELINE)
        st = _git("status", "--porcelain", "--", *PROTECTED_AGAINST_BASELINE)
        detail = " ".join(x for x in (d.stdout.strip(), st.stdout.strip()) if x)
        results.append(
            ("FAIL", "data pack + scripts vs baseline", f"changed/uncommitted: {detail}")
            if detail
            else ("PASS", "data pack + scripts vs baseline", "clean")
        )
    else:
        results.append(
            ("SKIPPED", "data pack + scripts vs baseline", git_reason or "baseline commit not available")
        )

    for status_name, name, detail in results:
        print(f"[{status_name}] {name}" + (f": {detail}" if detail else ""))

    if any(r[0] == "FAIL" for r in results):
        print("FROZEN VERIFICATION FAILED", file=sys.stderr)
        return 1
    skipped = [r for r in results if r[0] == "SKIPPED"]
    if skipped:
        print(f"GIT CHECK SKIPPED: {len(skipped)} check(s) not run; frozen state NOT fully verified")
        return 0 if args.allow_no_git else 1
    print("verify_frozen: all frozen checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
