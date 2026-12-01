"""PHI leak scanner across all logged outgoing model requests.

Inputs:
    Path to logs/model_requests.jsonl and labels.json.
Outputs:
    Leak count and list of structured leak findings across system_prompt,
    messages (content, tool results, tool_call args), and tools.
Failure behaviour:
    Raises LeakScanError loudly if model_requests.jsonl is missing, empty, or corrupt.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
from typing import Any


class LeakScanError(Exception):
    """Raised when model request log is missing, empty, or malformed."""


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def expand_phi_variants(phi_dict: dict[str, str]) -> list[tuple[str, str]]:
    """Expand each PHI field into (field_type, variant_string) pairs."""
    out: list[tuple[str, str]] = []
    for field, val in phi_dict.items():
        if not val or not isinstance(val, str):
            continue
        out.append((field, val))
        if field == "patient_name":
            parts = val.split()
            if len(parts) >= 2:
                out.append((field, f"{parts[-1]}, {' '.join(parts[:-1])}"))
        elif field in ("date_of_birth", "date_of_service"):
            try:
                parsed = dt.date.fromisoformat(val.strip())
                for fmt_val in (
                    parsed.strftime("%m/%d/%Y"),
                    f"{parsed.month}/{parsed.day}/{parsed.year}",
                    parsed.strftime("%d/%m/%Y"),
                    parsed.strftime("%d-%b-%Y"),
                    f"{parsed.day}-{parsed.strftime('%b')}-{parsed.year}",
                    f"{parsed.strftime('%B')} {parsed.day}, {parsed.year}",
                    f"{parsed.strftime('%b')} {parsed.day}, {parsed.year}",
                ):
                    out.append((field, fmt_val))
            except ValueError:
                pass
    return out


def _collect_strings(obj: Any) -> list[str]:
    strings: list[str] = []
    if isinstance(obj, str):
        strings.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            strings.extend(_collect_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            strings.extend(_collect_strings(item))
    return strings


def scan_model_requests(
    model_requests_path: str | pathlib.Path,
    labels_path: str | pathlib.Path,
) -> tuple[int, list[dict[str, str]]]:
    """Scan every logged model request for any PHI value from labels.json."""
    req_path = pathlib.Path(model_requests_path)
    lbl_path = pathlib.Path(labels_path)

    if not req_path.exists():
        raise LeakScanError(f"Model requests log not found: {req_path}")
    raw_text = req_path.read_text(encoding="utf-8")
    lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    if not lines:
        raise LeakScanError(f"Model requests log is empty: {req_path}")

    if not lbl_path.exists():
        raise LeakScanError(f"Labels file not found: {lbl_path}")
    labels_data = json.loads(lbl_path.read_text(encoding="utf-8"))

    phi_targets: list[tuple[str, str, str]] = []
    for entry in labels_data.get("labels", []):
        src_doc = str(entry.get("document_id", "unknown"))
        for field, variant in expand_phi_variants(entry.get("phi", {})):
            nv = _normalize_ws(variant)
            if nv:
                phi_targets.append((src_doc, field, nv))

    findings: list[dict[str, str]] = []
    for idx, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LeakScanError(f"Corrupt JSON on line {idx} of {req_path}: {exc}") from exc
        if not isinstance(record, dict):
            raise LeakScanError(f"Expected JSON object on line {idx} of {req_path}")

        all_text = _normalize_ws(" ".join(_collect_strings({
            "system_prompt": record.get("system_prompt", ""),
            "messages": record.get("messages", []),
            "tools": record.get("tools", []),
        })))

        for src_doc, field, norm_val in phi_targets:
            if norm_val in all_text:
                findings.append({
                    "request_line": str(idx),
                    "request_doc_id": str(record.get("doc_id", "")),
                    "source_phi_doc": src_doc,
                    "field": field,
                })

    return len(findings), findings
