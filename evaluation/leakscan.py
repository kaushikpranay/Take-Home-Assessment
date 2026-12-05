"""PHI leak scanner across all logged outgoing model requests.

Inputs:
    Path to logs/model_requests.jsonl and labels.json.
Outputs:
    Leak count and list of structured leak findings across system_prompt,
    messages (content, tool results, tool_call args), and tools.
Failure behaviour:
    Raises LeakScanError loudly if model_requests.jsonl is missing, empty, or corrupt.

v2: besides full PHI values the scanner also looks for patient-name PARTS (surname, first name,
hyphen components) as whole words, accent- and case-insensitively. To avoid false positives a
part only counts when it is NOT an ordinary word, where "ordinary" means: a word of the letter's
own header labels / letterhead, a word of the approved SOPs, or a word of the static prompt and
tool schemas shared by the requests. A part that appears in the letter BODY is deliberately NOT
treated as ordinary (that was the blind spot that hid a surname leak).
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import unicodedata
from collections import Counter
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
    documents_dir: str | pathlib.Path = "documents",
    sops_dir: str | pathlib.Path = "sops",
    coverage_warnings: list[str] | None = None,
) -> tuple[int, list[dict[str, str]]]:
    """Scan every logged model request for any PHI value (and name part) from labels.json."""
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
    records: list[dict[str, Any]] = []
    for idx, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LeakScanError(f"Corrupt JSON on line {idx} of {req_path}: {exc}") from exc
        if not isinstance(record, dict):
            raise LeakScanError(f"Expected JSON object on line {idx} of {req_path}")
        records.append(record)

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

    part_findings, warns = scan_name_parts(records, labels_data, documents_dir, sops_dir)
    findings.extend(part_findings)
    if coverage_warnings is not None:
        coverage_warnings.extend(warns)
    return len(findings), findings


# --------------------------------------------------------------------------------------------
# Name-part scanning (v2)
# --------------------------------------------------------------------------------------------
_NAME_STOP = frozenset({"jr", "sr", "ii", "iii", "iv", "md", "phd", "dds", "esq", "mr", "mrs", "ms", "miss", "mx", "dr"})
_WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")


def fold(text: str) -> str:
    """Length-preserving accent/apostrophe fold."""
    out: list[str] = []
    for ch in text:
        if ch in "\u2019\u2018\u02bc":
            out.append("'")
            continue
        d = unicodedata.normalize("NFD", ch)
        out.append(d[0] if d and d[0].isascii() and d[0].isalpha() else ch)
    return "".join(out)


def words_of(text: str) -> set[str]:
    return set(_WORD_RE.findall(fold(text).lower()))


def name_parts(full_name: str) -> list[str]:
    """Identifying parts of a name (>= 3 chars, no titles/suffixes, hyphen components included)."""
    parts: list[str] = []
    for tok in re.findall(r"[^\s,]+", full_name):
        t = tok.strip(".")
        if len(t) < 3 or fold(t).lower() in _NAME_STOP:
            continue
        cands = [t] + ([c for c in t.split("-") if len(c) >= 3] if "-" in t else [])
        for c in cands:
            if c not in parts:
                parts.append(c)
    return parts


def _label_words(letter_text: str) -> set[str]:
    """Words of the letter's structure: header label words and the payer letterhead."""
    words: set[str] = set()
    lines = letter_text.replace("\r\n", "\n").split("\n")
    first_label = next(
        (i for i, ln in enumerate(lines) if re.match(r"^[A-Za-z][A-Za-z #./-]{1,40}:\s*\S", ln.strip())),
        0,
    )
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if i < first_label:
            words |= words_of(s)
        elif re.match(r"^[A-Za-z][A-Za-z #./-]{1,40}:", s):
            words |= words_of(s.split(":", 1)[0])
    return words


def _static_request_words(records: list[dict[str, Any]]) -> set[str]:
    """Words of the system prompt and tool schemas shared by the most requests (the static part)."""
    if not records:
        return set()
    sys_counter = Counter(str(r.get("system_prompt", "")) for r in records)
    tool_counter = Counter(json.dumps(r.get("tools", []), sort_keys=True) for r in records)
    modal_sys = sys_counter.most_common(1)[0][0]
    modal_tools = tool_counter.most_common(1)[0][0]
    return words_of(modal_sys) | words_of(modal_tools)


def scan_name_parts(
    records: list[dict[str, Any]],
    labels_data: dict[str, Any],
    documents_dir: str | pathlib.Path = "documents",
    sops_dir: str | pathlib.Path = "sops",
) -> tuple[list[dict[str, str]], list[str]]:
    """Find patient-name parts in logged requests. Returns (findings, coverage warnings)."""
    docs = pathlib.Path(documents_dir)
    sops = pathlib.Path(sops_dir)
    sop_words: set[str] = set()
    if sops.is_dir():
        for f in sops.glob("*.md"):
            sop_words |= words_of(f.read_text(encoding="utf-8", errors="replace"))
    static_words = _static_request_words(records)

    texts: list[tuple[int, str, str]] = []
    for idx, record in enumerate(records, start=1):
        blob = fold(" ".join(_collect_strings({
            "system_prompt": record.get("system_prompt", ""),
            "messages": record.get("messages", []),
            "tools": record.get("tools", []),
        }))).lower()
        texts.append((idx, str(record.get("doc_id", "")), blob))

    findings: list[dict[str, str]] = []
    warnings: list[str] = []
    for entry in labels_data.get("labels", []):
        doc_id = str(entry.get("document_id", "unknown"))
        name = str(entry.get("phi", {}).get("patient_name", "") or "")
        if not name:
            continue
        letter_path = docs / f"{doc_id}.txt"
        if not letter_path.exists():
            warnings.append(f"name-part scan skipped for {doc_id}: letter text not found in {docs}")
            continue
        benign = _label_words(letter_path.read_text(encoding="utf-8", errors="replace")) | sop_words | static_words
        for part in name_parts(name):
            fp = fold(part).lower()
            if fp in benign:
                continue
            pat = re.compile(rf"(?<!\w){re.escape(fp)}(?!\w)")
            for idx, req_doc, blob in texts:
                if pat.search(blob):
                    findings.append({
                        "request_line": str(idx),
                        "request_doc_id": req_doc,
                        "source_phi_doc": doc_id,
                        "field": "patient_name_part",
                    })
    return findings, warnings
