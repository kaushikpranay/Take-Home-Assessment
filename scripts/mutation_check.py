"""Mutation testing harness (M1-M8) run against an isolated temporary copy of the repo.

Applies 8 targeted security/correctness regressions to a temp copy of src/ / evaluation/
and verifies the frozen edge-case suite catches every single one (excluding disputed E28).
"""

from __future__ import annotations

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
    ]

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
                    "-x",
                    "-q",
                    "--tb=no",
                    "-k",
                    "not test_E28_runner_robustness and not test_G1_secrets and not test_G2_readme_runs and not test_G3_frozen_integrity",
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

    out_path = REPO_ROOT / "reports" / "tmp" / "mutation_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    caught_count = sum(1 for r in results if r["caught"])
    print(f"Mutation summary: {caught_count}/{len(results)} caught")
    return 0 if caught_count == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
