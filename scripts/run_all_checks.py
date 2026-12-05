"""Run every check once and write reports/results.json (the only input of make_report.py).

Runs, on the CURRENT commit: the full pytest suite three times (JSON outcomes), the mock batch run
plus eval.py, the hard-coding scan, verify_frozen, and (unless --skip-mutation) the mutation check.
Records the git commit, branch, dirty flag and tags so make_report.py can refuse stale results.
Nothing is hard-coded or estimated: every field is a captured tool output.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import platform
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)


def _git(*args: str, strip: bool = True) -> str:
    res = _run(["git", *args])
    if res.returncode != 0:
        return ""
    return res.stdout.strip() if strip else res.stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-mutation", action="store_true")
    ap.add_argument("--reruns", type=int, default=3)
    args = ap.parse_args()

    tmp = ROOT / "reports" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    reruns = []
    tests: list[dict] = []
    for i in range(1, args.reruns + 1):
        jpath = tmp / f"rerun{i}.json"
        _run([sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider",
              "--json-report", f"--json-report-file={jpath}"])
        data = json.loads(jpath.read_text(encoding="utf-8"))
        outcomes = {t["nodeid"]: t["outcome"] for t in data.get("tests", [])}
        reruns.append({
            "run": i,
            "passed": sum(v == "passed" for v in outcomes.values()),
            "failed": sum(v != "passed" for v in outcomes.values()),
            "outcomes": outcomes,
        })
        tests = [
            {"nodeid": t["nodeid"], "outcome": t["outcome"], "duration": t.get("call", {}).get("duration", 0.0)}
            for t in data.get("tests", [])
        ]

    run_out = tmp / "batch"
    batch = _run([sys.executable, "run.py", "--input", "documents",
                  "--out-dir", str(run_out / "outbox"), "--log-dir", str(run_out / "logs"),
                  "--vault-db", str(run_out / "vault.db")])
    ev = _run([sys.executable, "eval.py",
               "--decisions", str(run_out / "logs" / "decisions.jsonl"),
               "--audit", str(run_out / "logs" / "audit.jsonl"),
               "--model-requests", str(run_out / "logs" / "model_requests.jsonl")])
    hard = _run([sys.executable, "scripts/scan_hardcoding.py"])
    frozen = _run([sys.executable, "scripts/verify_frozen.py"])

    mutations: list[dict] = []
    if not args.skip_mutation:
        _run([sys.executable, "scripts/mutation_check.py"])
    mpath = tmp / "mutation_results.json"
    if mpath.exists():
        mutations = json.loads(mpath.read_text(encoding="utf-8"))

    status = _git("status", "--porcelain", strip=False)
    bundle = {
        "schema": 2,
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "git_commit": _git("rev-parse", "HEAD"),
        "git_branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "git_dirty_outside_reports": [ln for ln in status.splitlines() if ln and not ln[3:].startswith("reports/")],
        "tags": {t: _git("rev-parse", "--verify", "--quiet", f"{t}^{{commit}}") or None
                 for t in _git("tag", "-l").splitlines()},
        "python_version": platform.python_version(),
        "mode": "mock",
        "tests": tests,
        "reruns": reruns,
        "batch_exit": batch.returncode,
        "eval_stdout": ev.stdout,
        "eval_exit": ev.returncode,
        "mutations": mutations,
        "hardcoding": {"exit": hard.returncode, "output": (hard.stdout + hard.stderr).strip()},
        "verify_frozen": {"exit": frozen.returncode, "output": (frozen.stdout + frozen.stderr).strip()},
    }
    out = ROOT / "reports" / "results.json"
    out.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    print(f"wrote {out} for commit {bundle['git_commit'][:10]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
