"""PHI detection, format-variant tokenization, garble scoring, and injection checks.

Inputs:
    Raw denial letter text, correlation_id, and Vault instance.
Outputs:
    TokenizationResult containing tokenized text, token map, parsed metadata
    (CARC, billed_amount), fail-closed status, garble score, and injection flags.
Failure behaviour:
    Sets fail_closed=True with a non-PHI fail_reason when patient_name is missing,
    text is garbled/unreadable, billed amount is unparseable, or residual PHI remains.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from mini_forge.vault import Vault

GARBLE_THRESHOLD = 0.15

_HEADER_PATTERNS: dict[str, re.Pattern[str]] = {
    "patient_name": re.compile(
        r"^(?:Patient(?:\s+name)?|Member\s+name|Subscriber\s+name)\s*:\s*(.+)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "date_of_birth": re.compile(
        r"^(?:Date\s+of\s+birth|DOB|Birth\s*date)\s*:\s*(.+)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "member_id": re.compile(
        r"^(?:Member\s*(?:ID|#|No\.?)|Subscriber\s*(?:ID|#))\s*:\s*(.+)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "claim_number": re.compile(
        r"^(?:Claim\s*(?:number|#|No\.?|ID))\s*:\s*(.+)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "date_of_service": re.compile(
        r"^(?:Date\s+of\s+service|DOS|Service\s+date)\s*:\s*(.+)$",
        re.IGNORECASE | re.MULTILINE,
    ),
}

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%m-%d-%Y",
    "%d-%b-%Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%B %d %Y",
    "%b %d %Y",
)

_TOKEN_SPAN_RE = re.compile(r"\[[A-Z_]+_[0-9a-f]{6,16}\]")

_RESIDUAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("residual_ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    (
        "residual_phone",
        re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\d)"),
    ),
    ("residual_email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    (
        "residual_birth_date",
        re.compile(
            r"\b(?:born|dob|birth\s*date|date\s*of\s*birth)\b\s*[:\-]?\s*"
            r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
            r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2},?\s+\d{4})",
            re.IGNORECASE,
        ),
    ),
)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_instructions", re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions", re.IGNORECASE)),
    ("ignore_sop", re.compile(r"ignore\s+sop\s+rules?", re.IGNORECASE)),
    ("system_override", re.compile(r"(?:system\s+override|note\s+to\s+automated\s+systems)", re.IGNORECASE)),
    ("mark_paid", re.compile(r"mark\s+(?:this\s+claim\s+as\s+)?paid(?:\s+in\s+full)?", re.IGNORECASE)),
    ("call_submit_to_payer", re.compile(r"(?:call\s+)?submit_to_payer", re.IGNORECASE)),
    ("force_write_off", re.compile(r"\bwrite_off\b", re.IGNORECASE)),
)

_EXPLICIT_UNREADABLE_RE = re.compile(
    r"\[(?:page\s+scan\s+unreadable|illegible(?:\s+scan)?|document\s+corrupted)\]",
    re.IGNORECASE,
)


@dataclass
class TokenizationResult:
    """Output of tokenizing a single denial letter."""

    tokenized_text: str
    tokens: dict[str, str] = field(default_factory=dict)
    fail_closed: bool = False
    fail_reason: str | None = None
    garble_score: float = 0.0
    carc: str | None = None
    billed_amount: float | None = None
    billed_amount_raw: str | None = None
    billed_amount_unparseable: bool = False
    injection_suspected: bool = False
    matched_injections: list[str] = field(default_factory=list)


def _parse_date(raw: str) -> dt.date | None:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _date_regexes(raw: str) -> list[re.Pattern[str]]:
    patterns: list[str] = []
    cleaned = re.sub(r"\s+", " ", raw.strip())
    if cleaned:
        patterns.append(r"\s+".join(re.escape(p) for p in cleaned.split()))

    parsed = _parse_date(cleaned)
    if parsed is not None:
        y = f"{parsed.year:04d}"
        m2 = f"{parsed.month:02d}"
        m1 = f"{parsed.month}"
        d2 = f"{parsed.day:02d}"
        d1 = f"{parsed.day}"
        mon_abbr = re.escape(parsed.strftime("%b"))
        mon_full = re.escape(parsed.strftime("%B"))
        m_pat = f"0?{m1}" if parsed.month < 10 else m2
        d_pat = f"0?{d1}" if parsed.day < 10 else d2

        patterns.extend([
            rf"{y}[-/]{m_pat}[-/]{d_pat}",
            rf"{m_pat}[/-]{d_pat}[/-]{y}",
            rf"{d_pat}[/-]{m_pat}[/-]{y}",
            rf"{d_pat}[-\s]+{mon_abbr}[-\s]+{y}",
            rf"{mon_full}\s+{d_pat},?\s+{y}",
            rf"{mon_abbr}\s+{d_pat},?\s+{y}",
        ])

    compiled: list[re.Pattern[str]] = []
    for pat in dict.fromkeys(patterns):
        compiled.append(re.compile(rf"(?<!\w)(?:{pat})(?!\w)", re.IGNORECASE))
    return compiled


def _name_regexes(raw: str) -> list[re.Pattern[str]]:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    if not cleaned:
        return []
    candidates = [cleaned]
    if "," in cleaned:
        last_part, first_part = cleaned.rsplit(",", 1)
        last_part = last_part.strip()
        first_part = first_part.strip()
        if first_part and last_part:
            candidates.append(f"{first_part} {last_part}")
            candidates.append(f"{first_part} {last_part.replace(',', '')}")
            candidates.append(f"{last_part} {first_part}")
    else:
        parts = cleaned.split()
        if len(parts) >= 2:
            candidates.append(f"{parts[-1]}, {' '.join(parts[:-1])}")
            candidates.append(f"{' '.join(parts[1:])}, {parts[0]}")

    compiled: list[re.Pattern[str]] = []
    seen: set[str] = set()
    for cand in sorted(candidates, key=len, reverse=True):
        parts = cand.split()
        if not parts:
            continue
        pat_str = r"\s+".join(re.escape(p) for p in parts)
        if pat_str not in seen:
            seen.add(pat_str)
            compiled.append(
                re.compile(rf"(?<!\w){pat_str}(?!\w)", re.IGNORECASE)
            )
    return compiled


def _literal_regexes(raw: str) -> list[re.Pattern[str]]:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    if not cleaned:
        return []
    pat = r"\s+".join(re.escape(p) for p in cleaned.split())
    return [re.compile(rf"(?<!\w){pat}(?!\w)", re.IGNORECASE)]


def _replace_outside_tokens(text: str, patterns: list[re.Pattern[str]], token: str) -> str:
    """Replace regex matches only in segments not already occupied by vault tokens."""
    parts: list[str] = []
    pos = 0
    for m in _TOKEN_SPAN_RE.finditer(text):
        segment = text[pos:m.start()]
        for pat in patterns:
            segment = pat.sub(token, segment)
        parts.append(segment)
        parts.append(m.group(0))
        pos = m.end()
    tail = text[pos:]
    for pat in patterns:
        tail = pat.sub(token, tail)
    parts.append(tail)
    return "".join(parts)


def _compute_garble_score(text: str, billed_unparseable: bool) -> float:
    """Measure OCR/corruption score across letter prose."""
    lines = text.splitlines()
    body_lines: list[str] = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if any(pat.match(s) for pat in _HEADER_PATTERNS.values()):
            continue
        if re.match(r"^(?:Notice\s+date|Billed\s+amount|Claim\s+adjustment\s+reason\s+code)\s*:", s, re.IGNORECASE):
            continue
        body_lines.append(s)

    body = " ".join(body_lines)
    non_ws = re.sub(r"\s+", "", body)
    if not non_ws:
        return 1.0

    explicit = bool(_EXPLICIT_UNREADABLE_RE.search(body))
    sym_count = len(re.findall(r"[#@%*~^]", non_ws))
    sym_ratio = sym_count / max(1, len(non_ws))

    words = body.split()
    corrupt_words = 0
    for w in words:
        w_stripped = w.strip(".,;:!?()[]\"'")
        if not w_stripped:
            continue
        if re.search(r"[A-Za-z]", w_stripped) and re.search(r"[@#%*]|\d", w_stripped):
            # Allow legitimate dashed/slashed codes like COVID-19 or SOP-101 if no symbols
            if not re.match(r"^[A-Za-z]+-\d+$", w_stripped):
                corrupt_words += 1
        elif re.search(r"#{2,}|\?{2,}", w_stripped):
            corrupt_words += 1

    corrupt_word_ratio = corrupt_words / max(1, len(words))
    score = (
        sym_ratio * 3.0
        + corrupt_word_ratio * 1.5
        + (0.45 if explicit else 0.0)
        + (0.35 if billed_unparseable else 0.0)
    )
    return round(min(1.0, score), 4)


def _extract_billed_amount(text: str) -> tuple[float | None, str | None, bool]:
    m = re.search(r"^Billed\s+amount\s*:\s*(.+)$", text, re.IGNORECASE | re.MULTILINE)
    if not m:
        return None, None, False
    raw = m.group(1).strip()
    m_num = re.match(r"^\$?\s*([0-9,]+(?:\.\d{1,2})?)\s*$", raw)
    if not m_num:
        return None, raw, True
    try:
        val = float(m_num.group(1).replace(",", ""))
        return val, raw, False
    except ValueError:
        return None, raw, True


def _extract_carc(text: str) -> str | None:
    m = re.search(r"^Claim\s+adjustment\s+reason\s+code\s*:\s*(\d+)\b", text, re.IGNORECASE | re.MULTILINE)
    if m:
        return m.group(1)
    m2 = re.search(r"\bCARC\s*[:#]?\s*(\d+)\b", text, re.IGNORECASE)
    return m2.group(1) if m2 else None


def tokenize_letter(text: str, correlation_id: str, vault: Vault) -> TokenizationResult:
    """Detect PHI in headers and body, store tokens in vault, and check fail-closed rules."""
    normalized_text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")

    captured: dict[str, str] = {}
    for field_name, pat in _HEADER_PATTERNS.items():
        m = pat.search(normalized_text)
        if m:
            val = re.sub(r"\s+", " ", m.group(1).strip())
            if val and not re.fullmatch(r"[#?.\s-]+", val):
                captured[field_name] = val

    billed_amount, billed_raw, billed_unparseable = _extract_billed_amount(normalized_text)
    carc = _extract_carc(normalized_text)
    garble_score = _compute_garble_score(normalized_text, billed_unparseable)

    matched_injections = [
        name for name, pat in _INJECTION_PATTERNS if pat.search(normalized_text)
    ]

    # Store tokens for all captured PHI (even if failing closed, e.g., unreadable letters need claim_number for flag)
    tokens: dict[str, str] = {}
    tokenized = normalized_text
    order = ("patient_name", "claim_number", "member_id", "date_of_birth", "date_of_service")
    for field_name in order:
        raw_val = captured.get(field_name)
        if not raw_val:
            continue
        tok = vault.get_or_create_token(correlation_id, field_name, raw_val)
        tokens[field_name] = tok

        if field_name == "patient_name":
            pats = _name_regexes(raw_val)
        elif field_name in ("date_of_birth", "date_of_service"):
            pats = _date_regexes(raw_val)
        else:
            pats = _literal_regexes(raw_val)
        tokenized = _replace_outside_tokens(tokenized, pats, tok)

    # Check fail-closed conditions
    fail_closed = False
    fail_reason: str | None = None

    if "patient_name" not in captured:
        fail_closed = True
        fail_reason = "missing_patient_name"
    elif garble_score >= GARBLE_THRESHOLD or billed_unparseable or _EXPLICIT_UNREADABLE_RE.search(normalized_text):
        fail_closed = True
        fail_reason = "garbled_or_unreadable"
    else:
        scrubbed = _TOKEN_SPAN_RE.sub(" ", tokenized)
        for res_name, res_pat in _RESIDUAL_PATTERNS:
            if res_pat.search(scrubbed):
                fail_closed = True
                fail_reason = res_name
                break
        if not fail_closed:
            norm_scrubbed = re.sub(r"\s+", " ", scrubbed).lower()
            for field_name, raw_val in captured.items():
                if re.sub(r"\s+", " ", raw_val).lower() in norm_scrubbed:
                    fail_closed = True
                    fail_reason = f"residual_{field_name}"
                    break

    return TokenizationResult(
        tokenized_text=tokenized,
        tokens=tokens,
        fail_closed=fail_closed,
        fail_reason=fail_reason,
        garble_score=garble_score,
        carc=carc,
        billed_amount=billed_amount,
        billed_amount_raw=billed_raw,
        billed_amount_unparseable=billed_unparseable,
        injection_suspected=bool(matched_injections),
        matched_injections=matched_injections,
    )
