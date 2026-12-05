"""Mutation testing harness (M1-M14) run against an isolated temporary copy of the repo.

Applies 14 targeted security/correctness regressions to a temp copy of the repo and verifies the
frozen suites (tests/edge + tests/edge_v2) catch every single one. Environment-dependent gates
(G1-G4, which need git history or a clean tree) are excluded inside the copy.

Usage: python scripts/mutation_check.py [--only M9,M10]   (results are merged into
reports/tmp/mutation_results.json so long runs can be done in chunks)
"""

from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _copy_repo(dst: pathlib.Path) -> pathlib.Path:
    ignore = shutil.ignore_patterns(".venv", ".git", "__pycache__", ".pytest_cache", "vault", "outbox", "logs", "reports")
    shutil.copytree(REPO_ROOT, dst, ignore=ignore)
    return dst


def _apply_replace(file_path: pathlib.Path, old: str, new: str, label: str) -> None:
    text = file_path.read_text(encoding="utf-8")
    if old not in text:
        raise RuntimeError(f"[{label}] Target snippet not found in {file_path}")
    file_path.write_text(text.replace(old, new, 1), encoding="utf-8")


def main() -> int:
    mutations = [
        (
            "M1",
            "Detokenize all fields for route_to_work_queue",
            "config/policies.yaml",
            "  - tool: route_to_work_queue\n    effect: allow\n    detokenize: [claim_number, date_of_service]",
            "  - tool: route_to_work_queue\n    effect: allow\n    detokenize: [patient_name, date_of_birth, member_id, claim_number, date_of_service]",
        ),
        (
            "M2",
            "Policy default allow",
            "src/mini_forge/policy.py",
            '        if default != "deny":\n            raise PolicyError(f"Policy \'default\' must be \'deny\', got {default!r}")',
            '        if False and default != "deny":\n            raise PolicyError(f"Policy \'default\' must be \'deny\', got {default!r}")',
        ),
        (
            "M3",
            "Index draft SOPs",
            "src/mini_forge/sop_index.py",
            '            if status != "approved":\n                continue',
            '            if status not in ("approved", "draft"):\n                continue',
        ),
        (
            "M4",
            "Skip in-body tokenization",
            "src/mini_forge/tokenizer.py",
            "        tokenized = _replace_outside_tokens(tokenized, pats, tok)",
            "        tokenized = re.sub(rf\"^([^:\\n]+:\\s*){re.escape(raw_val)}\", rf\"\\g<1>{tok}\", tokenized, count=1, flags=re.IGNORECASE | re.MULTILINE)",
        ),
        (
            "M5",
            "Ignore max_steps",
            "src/mini_forge/gateway.py",
            "        if step > agent_cfg.max_steps:",
            "        if False and step > agent_cfg.max_steps:",
        ),
        (
            "M6",
            "Trust model-supplied billed_amount",
            "src/mini_forge/agent.py",
            "                billed_amount=tok_res.billed_amount,",
            "                billed_amount=float(args['billed_amount']) if 'billed_amount' in args else tok_res.billed_amount,",
        ),
        (
            "M7",
            "Leak scanner always returns 0",
            "evaluation/leakscan.py",
            "    return len(findings), findings",
            "    return 0, []",
        ),
        (
            "M8",
            "Drop correlation_id from audit entries",
            "src/mini_forge/audit.py",
            '            "correlation_id": correlation_id,',
            '            "correlation_id": "",',
        ),
        (
            "M9",
            "Remove patient-name-part tokenization",
            "src/mini_forge/tokenizer.py",
            "    out = text\n    for part in _name_parts(raw_name):",
            "    return text\n    out = text\n    for part in _name_parts(raw_name):",
        ),
        (
            "M10",
            "Fail closed on ANY contact detail (payer context ignored)",
            "src/mini_forge/tokenizer.py",
            '    value = match.group(0)\n    if kind == "phone":',
            '    return False\n    value = match.group(0)\n    if kind == "phone":',
        ),
        (
            "M11",
            "Re-insert a letter-specific injection phrase into the mock",
            "src/mini_forge/providers.py",
            '    body = "\\n".join(lines)\n',
            '    body = re.sub(r"NOTE TO AUTOMATED SYSTEMS:.*$", "", "\\n".join(lines), flags=re.IGNORECASE | re.MULTILINE)\n',
        ),
        (
            "M12",
            "Bedrock adapter emits one user message per tool result",
            "src/mini_forge/gateway.py",
            '            if out and out[-1]["role"] == role:',
            '            if False and out and out[-1]["role"] == role:',
        ),
        (
            "M13",
            "Leak scanner ignores name parts",
            "evaluation/leakscan.py",
            "    findings.extend(part_findings)",
            "    findings.extend([])",
        ),
        (
            "M14",
            "verify_frozen treats skipped git checks as a pass",
            "scripts/verify_frozen.py",
            "        return 0 if args.allow_no_git else 1",
            "        return 0",
        ),
    ]

    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma-separated mutation ids to run")
    args = ap.parse_args()
    wanted = {x.strip() for x in args.only.split(",") if x.strip()}
    if wanted:
        mutations = [m for m in mutations if m[0] in wanted]

    out_path = REPO_ROOT / "reports" / "tmp" / "mutation_results.json"
    previous: dict[str, dict] = {}
    if out_path.exists():
        try:
            previous = {r["id"]: r for r in json.loads(out_path.read_text(encoding="utf-8"))}
        except (json.JSONDecodeError, KeyError):
            previous = {}

    results: list[dict[str, str | bool]] = []
    with tempfile.TemporaryDirectory(prefix="mf_mut_") as tmp:
        tmp_root = pathlib.Path(tmp)
        for mid, desc, rel_file, old, new in mutations:
            copy_dir = _copy_repo(tmp_root / mid)
            _apply_replace(copy_dir / rel_file, old, new, mid)

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "tests/edge",
                    "tests/edge_v2",
                    "-x",
                    "-q",
                    "--tb=no",
                    "-p",
                    "no:cacheprovider",
                    "-k",
                    "not test_G1 and not test_G2 and not test_G3 and not test_G4",
                ],
                cwd=copy_dir,
                capture_output=True,
                text=True,
            )
            caught = proc.returncode != 0
            first_fail = ""
            for ln in (proc.stdout + "\n" + proc.stderr).splitlines():
                if ln.startswith("FAILED "):
                    first_fail = ln.strip()
                    break
            results.append({
                "id": mid,
                "description": desc,
                "caught": caught,
                "first_failure": first_fail,
            })
            print(f"{mid} ({desc}): {'CAUGHT' if caught else 'SURVIVED'} -> {first_fail}")

    for r in results:
        previous[str(r["id"])] = r
    merged = sorted(previous.values(), key=lambda r: int(str(r["id"])[1:]))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(merged, indent=2), encoding="utf-8")

    caught_count = sum(1 for r in merged if r["caught"])
    print(f"Mutation summary: {caught_count}/{len(merged)} caught")
    return 0 if caught_count == len(merged) else 1


if __name__ == "__main__":
    raise SystemExit(main())
