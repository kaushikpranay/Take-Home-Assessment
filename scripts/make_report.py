"""Render reports/FINAL_REPORT.md from a measured results bundle (never hand-written numbers).

Usage:
    python scripts/make_report.py [--results reports/results.json] [--out reports/FINAL_REPORT.md]
                                  [--repo .]

Input: the bundle written by ``scripts/run_all_checks.py`` (pytest outcomes, eval output, mutation
results, scan and verify_frozen output, and the git commit the checks ran on).

Honesty rules (frozen by the v2 tests, V14):
  * Refuses (exit 2, writes nothing) when the results were produced on a different commit than the
    repo's HEAD (unless HEAD only adds files under reports/) or when the working tree is dirty
    outside reports/.
  * The verdict is PASS only if every test passed with nothing skipped/failed/errored, re-runs were
    identical and every mutation was caught. A failure is PASS_WITH_DISPUTE only if EVERY failing
    test id has an UNRESOLVED entry in docs/TEST_DISPUTES.md; otherwise FAIL.
  * Cites a commit or tag only if it exists in the repo; otherwise prints MISSING.
  * Output uses LF line endings only.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

import yaml


def _git(repo: pathlib.Path, *args: str, strip: bool = True) -> tuple[int, str]:
    try:
        res = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    except FileNotFoundError:
        return 127, ""
    # Porcelain output must keep its leading status columns, so callers can opt out of stripping.
    return res.returncode, res.stdout.strip() if strip else res.stdout


def _clean(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "").strip()


def _ref_or_missing(repo: pathlib.Path, ref: str | None) -> str:
    if not ref:
        return "MISSING"
    rc, out = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return out[:10] if rc == 0 and out else "MISSING"


def _unresolved_disputes(repo: pathlib.Path) -> set[str]:
    path = repo / "docs" / "TEST_DISPUTES.md"
    if not path.exists():
        return set()
    ids: set[str] = set()
    text = path.read_text(encoding="utf-8")
    for block in re.split(r"(?m)^## ", text):
        head = block.splitlines()[0] if block.splitlines() else ""
        m = re.match(r"([EVG]\d+)\b", head.strip())
        if m and "UNRESOLVED" in block.upper() and "RESOLVED BY" not in block.upper():
            ids.add(m.group(1))
    return ids


def _group_tests(tests: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for t in tests:
        m = re.search(r"::test_([EVG]\d+)_?([A-Za-z0-9_]*)$", str(t.get("nodeid", "")))
        if not m:
            continue
        out[m.group(1)] = {
            "id": m.group(1),
            "name": m.group(2).replace("_", " "),
            "outcome": str(t.get("outcome", "unknown")),
            "duration": round(float(t.get("duration", 0.0) or 0.0), 3),
        }
    return out


def _stale_reason(repo: pathlib.Path, res_commit: str) -> str | None:
    rc, head = _git(repo, "rev-parse", "HEAD")
    if rc != 0:
        return "cannot read HEAD of the repo"
    if not res_commit:
        return "results bundle has no git_commit"
    if head != res_commit:
        rc2, changed = _git(repo, "diff", "--name-only", res_commit, "HEAD")
        files = [f for f in changed.splitlines() if f]
        if rc2 != 0 or any(not f.startswith("reports/") for f in files):
            return f"results are for commit {res_commit[:10]} but HEAD is {head[:10]} (stale)"
    _rc, status = _git(repo, "status", "--porcelain", strip=False)
    dirty = [ln for ln in status.splitlines() if ln and not ln[3:].startswith("reports/")]
    if dirty:
        return f"working tree is dirty outside reports/: {dirty[:3]}"
    return None


def build_report(results: dict[str, Any], repo: pathlib.Path) -> tuple[str, str]:
    """Return (verdict, markdown)."""
    groups = _group_tests(results.get("tests", []))
    disputes = _unresolved_disputes(repo)
    failing = sorted(i for i, t in groups.items() if t["outcome"] != "passed")
    bad_outcomes = sorted({t["outcome"] for t in groups.values() if t["outcome"] != "passed"})
    reruns = results.get("reruns", [])
    identical = bool(reruns) and all(r.get("outcomes") == reruns[0].get("outcomes") for r in reruns)
    muts = results.get("mutations", [])
    missed = [m["id"] for m in muts if not m.get("caught")]

    if failing and set(failing) <= disputes and all(o == "failed" for o in bad_outcomes) and identical and not missed:
        verdict = "PASS_WITH_DISPUTE"
    elif not failing and groups and identical and not missed and results.get("eval_exit", 0) == 0:
        verdict = "PASS"
    else:
        verdict = "FAIL"

    total = len(groups)
    passed = sum(1 for t in groups.values() if t["outcome"] == "passed")
    by_prefix: dict[str, list[dict[str, Any]]] = {"E": [], "V": [], "G": []}
    for tid in sorted(groups):
        by_prefix[tid[0]].append(groups[tid])

    def table(rows: list[dict[str, Any]]) -> str:
        if not rows:
            return "_none collected_"
        lines = ["| ID | Name | Status | Time (s) |", "|---|---|---|---|"]
        lines += [f"| {r['id']} | {r['name']} | {r['outcome'].upper()} | {r['duration']} |" for r in rows]
        return "\n".join(lines)

    commit = str(results.get("git_commit", ""))
    cfg_path = repo / "config" / "agents.yaml"
    limits = ""
    if cfg_path.exists():
        try:
            agents = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            first = (agents.get("agents") or agents)
            agent = first.get("denial_triage") if isinstance(first, dict) else None
            if isinstance(agent, dict):
                limits = (
                    f"max_steps={agent.get('max_steps')}, max_tokens_per_run={agent.get('max_tokens_per_run')}, "
                    f"max_cost_usd_per_run={agent.get('max_cost_usd_per_run')} (read from config/agents.yaml)"
                )
        except Exception:  # noqa: BLE001 - report stays honest even if config is odd
            limits = "unreadable"
    readme = repo / "README.md"
    live = "unknown"
    if readme.exists():
        txt = readme.read_text(encoding="utf-8")
        live = "NOT YET EXECUTED (per README)" if "Live run: NOT YET EXECUTED" in txt else "see README 'Live run' section"

    tags = results.get("tags", {})
    tag_lines = ", ".join(f"`{t}` -> `{_ref_or_missing(repo, t)}`" for t in sorted(tags))
    iter_titles = ""
    il = repo / "docs" / "ITERATION_LOG.md"
    if il.exists():
        heads = [ln.strip("# ").strip() for ln in il.read_text(encoding="utf-8").splitlines() if ln.startswith("## ")]
        iter_titles = "\n".join(f"- {h}" for h in heads) or "- (no iteration headings)"

    mut_lines = "\n".join(
        f"- {m['id']} {m.get('description', '')}: {'CAUGHT' if m.get('caught') else 'MISSED'}" for m in muts
    ) or "- (mutation check not included in results)"
    reruns_str = ", ".join(f"run{i + 1}={r.get('passed')}/{r.get('passed', 0) + r.get('failed', 0)}" for i, r in enumerate(reruns))

    md = f"""# Mini-Forge Verification Report

## 1. Metadata
- Tested commit: `{commit[:10] or 'MISSING'}` (exists in repo: `{_ref_or_missing(repo, commit)}`) on branch `{results.get('git_branch', 'unknown')}`
- Generated (UTC): `{results.get('generated_at_utc', 'unknown')}` | Python `{results.get('python_version', 'unknown')}` | Mode `{results.get('mode', 'mock')}`
- Tags: {tag_lines or 'none recorded'}

## 2. Verdict
- **{verdict}** - {passed}/{total} tests passed. Failing ids: {', '.join(failing) if failing else 'none'}.
- Unresolved disputes (docs/TEST_DISPUTES.md): {', '.join(sorted(disputes)) if disputes else 'none'}
- Re-runs identical: `{identical}` ({reruns_str or 'no re-runs recorded'})

## 3. Edge cases E01-E30
{table(by_prefix['E'])}

## 4. v2 edge cases V01-V16
{table(by_prefix['V'])}

## 5. Gates
{table(by_prefix['G'])}

## 6. Evaluation output (`eval.py`, real letters)
```text
{_clean(str(results.get('eval_stdout', '')))}
```

## 7. Hardening
- Mutation check: {len(muts) - len(missed)}/{len(muts)} caught
{mut_lines}
- Hard-coding scan: `{_clean(str(results.get('hardcoding', {}).get('output', '')))}`
- verify_frozen exit `{results.get('verify_frozen', {}).get('exit', 'n/a')}`:
```text
{_clean(str(results.get('verify_frozen', {}).get('output', '')))}
```

## 8. Iterations (docs/ITERATION_LOG.md headings)
{iter_titles or '- (no iteration log)'}

## 9. Assumptions
- Limits: {limits or 'unknown'}. A "run" is one agent run on one letter; a "step" is one gateway model call.
- Live run: {live}. Mock-mode results do not prove live-model behaviour.
- Design decisions: docs/DECISIONS.md. Human-authorized test amendments: docs/TEST_AMENDMENTS.md.

## 10. Reproduce
```bash
python scripts/verify_frozen.py
python -m pytest tests -q
python run.py --input documents/ && python eval.py
python scripts/run_all_checks.py && python scripts/make_report.py
```
"""
    return verdict, _clean(md) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--results", default="reports/results.json")
    ap.add_argument("--out", default="reports/FINAL_REPORT.md")
    ap.add_argument("--repo", default=".")
    args = ap.parse_args(argv)

    repo = pathlib.Path(args.repo).resolve()
    results_path = pathlib.Path(args.results)
    if not results_path.is_absolute():
        results_path = repo / results_path
    out_path = pathlib.Path(args.out)
    if not out_path.is_absolute():
        out_path = repo / out_path
    try:
        results = json.loads(results_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"make_report: cannot read results bundle: {exc}", file=sys.stderr)
        return 2

    reason = _stale_reason(repo, str(results.get("git_commit", "")))
    if reason:
        print(f"make_report: REFUSING to write a report: {reason}", file=sys.stderr)
        return 2

    verdict, md = build_report(results, repo)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(md)
    print(f"make_report: wrote {out_path} (verdict {verdict})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
