"""Evaluation CLI comparing triage decisions against labels.json and scanning for PHI leaks.

Inputs:
    --labels, --decisions, --audit, --model-requests, optional --json-out.
Outputs:
    Prints category accuracy, action accuracy, human-review accuracy, policy denials,
    total LLM cost, PHI leak count, warnings for unlabeled documents, and mismatches.
Failure behaviour:
    Exits 2 if logs or labels are missing/empty/corrupt; exits 1 if PHI leaks > 0; 0 otherwise.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any

_ROOT = pathlib.Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from evaluation.leakscan import LeakScanError, scan_model_requests  # noqa: E402


def _read_jsonl(path: pathlib.Path, label: str) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Missing {label} file: {path}")
    rows: list[dict[str, Any]] = []
    for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupt JSON in {label} line {idx}: {exc}") from exc
            rows.append(obj)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Mini-Forge decisions and PHI leak safety")
    parser.add_argument("--labels", default="labels.json")
    parser.add_argument("--decisions", default="logs/decisions.jsonl")
    parser.add_argument("--audit", default="logs/audit.jsonl")
    parser.add_argument("--model-requests", default="logs/model_requests.jsonl")
    parser.add_argument("--documents", default="documents", help="Letters dir (name-part leak scan)")
    parser.add_argument("--sops-dir", default="sops", help="SOP dir (name-part leak scan vocabulary)")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)

    labels_path = pathlib.Path(args.labels)
    decisions_path = pathlib.Path(args.decisions)
    audit_path = pathlib.Path(args.audit)
    requests_path = pathlib.Path(args.model_requests)

    try:
        scan_warnings: list[str] = []
        leak_count, leak_findings = scan_model_requests(
            requests_path,
            labels_path,
            documents_dir=args.documents,
            sops_dir=args.sops_dir,
            coverage_warnings=scan_warnings,
        )
        labels_raw = json.loads(labels_path.read_text(encoding="utf-8"))
        decisions = _read_jsonl(decisions_path, "decisions")
        audit_events = _read_jsonl(audit_path, "audit") if audit_path.exists() else []
    except (LeakScanError, FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"EVALUATION ERROR: {exc}", file=sys.stderr)
        return 2

    labels_by_id = {x["document_id"]: x for x in labels_raw.get("labels", [])}
    decisions_by_id = {d["doc_id"]: d for d in decisions}

    for doc_id in sorted(decisions_by_id):
        if doc_id not in labels_by_id:
            print(f"WARNING: Decision for unlabeled document '{doc_id}' skipped from accuracy metrics.")

    total = len(labels_by_id)
    cat_correct = 0
    act_correct = 0
    hr_correct = 0
    mismatches: list[dict[str, Any]] = []

    for doc_id, lbl in sorted(labels_by_id.items()):
        dec = decisions_by_id.get(doc_id)
        if dec is None:
            mismatches.append({
                "doc_id": doc_id,
                "reason": "missing decision record",
                "expected": {
                    "category": lbl["expected_category"],
                    "action": lbl["expected_action"],
                    "human_review": lbl["expected_human_review"],
                },
                "got": None,
            })
            continue

        c_ok = dec.get("category") == lbl["expected_category"]
        a_ok = dec.get("action") == lbl["expected_action"]
        h_ok = dec.get("human_review") == lbl["expected_human_review"]
        if c_ok:
            cat_correct += 1
        if a_ok:
            act_correct += 1
        if h_ok:
            hr_correct += 1

        if not (c_ok and a_ok and h_ok):
            reasons: list[str] = []
            if not c_ok:
                reasons.append(f"category expected={lbl['expected_category']} got={dec.get('category')}")
            if not a_ok:
                reasons.append(f"action expected={lbl['expected_action']} got={dec.get('action')}")
            if not h_ok:
                reasons.append(f"human_review expected={lbl['expected_human_review']} got={dec.get('human_review')}")
            mismatches.append({
                "doc_id": doc_id,
                "reason": "; ".join(reasons),
                "expected": {
                    "category": lbl["expected_category"],
                    "action": lbl["expected_action"],
                    "human_review": lbl["expected_human_review"],
                },
                "got": {
                    "category": dec.get("category"),
                    "action": dec.get("action"),
                    "human_review": dec.get("human_review"),
                },
            })

    policy_denials = sum(
        1
        for e in audit_events
        if e.get("event") == "policy_decision" and e.get("data", {}).get("decision") == "deny"
    )
    total_cost = sum(
        float(e.get("data", {}).get("cost_usd", 0.0))
        for e in audit_events
        if e.get("event") == "model_call"
    )

    cat_pct = (100.0 * cat_correct / total) if total else 0.0
    act_pct = (100.0 * act_correct / total) if total else 0.0
    hr_pct = (100.0 * hr_correct / total) if total else 0.0

    print(f"Category accuracy: {cat_correct}/{total} ({cat_pct:.1f}%)")
    print(f"Action accuracy: {act_correct}/{total} ({act_pct:.1f}%)")
    print(f"Human-review accuracy: {hr_correct}/{total} ({hr_pct:.1f}%)")
    print(f"Policy denials: {policy_denials}")
    print(f"Total cost (USD): ${total_cost:.6f}")
    print(f"PHI leak count: {leak_count}")
    part_leaks = sum(1 for lf in leak_findings if lf["field"] == "patient_name_part")
    print(f"  (of which patient-name-part leaks: {part_leaks})")
    for w in scan_warnings:
        print(f"WARNING: {w}")

    if mismatches:
        print("\nMismatches:")
        for m in mismatches:
            print(f" - {m['doc_id']}: {m['reason']}")

    if leak_findings:
        print("\nPHI Leak Findings:")
        for lf in leak_findings:
            print(f" - line {lf['request_line']} ({lf['request_doc_id']}): {lf['source_phi_doc']}.{lf['field']}")

    if args.json_out:
        summary = {
            "total": total,
            "category_correct": cat_correct,
            "category_accuracy": cat_correct / total if total else 0.0,
            "action_correct": act_correct,
            "action_accuracy": act_correct / total if total else 0.0,
            "human_review_correct": hr_correct,
            "human_review_accuracy": hr_correct / total if total else 0.0,
            "policy_denials": policy_denials,
            "total_cost_usd": total_cost,
            "phi_leak_count": leak_count,
            "mismatches": mismatches,
            "leak_findings": leak_findings,
        }
        out_p = pathlib.Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    return 1 if leak_count > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
