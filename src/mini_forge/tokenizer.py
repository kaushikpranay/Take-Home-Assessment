"""PHI detection, format-variant tokenization, garble scoring, and injection checks.

Inputs:
    Raw denial letter text, correlation_id, and Vault instance.
Outputs:
    TokenizationResult containing tokenized text, token map, parsed metadata
    (CARC, billed_amount), fail-closed status, garble score, and injection flags.
Failure behaviour:
    Sets fail_closed=True with a non-PHI fail_reason when patient_name is missing,
    text is garbled/unreadable, billed amount is unparseable, or residual PHI remains.

v2 changes (see docs/DECISIONS.md D-V1..D-V3):
    * Patient-name PARTS (surname, first name, hyphen components) are tokenized wherever they
      occur, accent- and case-insensitively. Parts that are also ordinary words in the letter
      ("benign vocabulary") are only tokenized when anchored to an honorific/label.
    * Contact details (phone, email, street address) are PHI unless the context is clearly the
      payer's own (letterhead, "Provider Services"/fax/toll-free cues, role mailboxes). Unknown
      context is protected (fail closed).
    * Garble scoring ignores legitimate symbols (emails, URLs, amounts, "#123", percentages).
    * Injection detection is generic and driven by tool names from configuration.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

from mini_forge.injection_guard import InjectionGuard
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

_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BIRTH_RE = re.compile(
    r"\b(?:born|dob|birth\s*date|date\s*of\s*birth)\b\s*[:\-]?\s*"
    r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2},?\s+\d{4})",
    re.IGNORECASE,
)
_ADDRESS_LABEL_RE = re.compile(
    r"\b(?:patient|member|subscriber|home|residential|residence)\s+address\s*:\s*\S",
    re.IGNORECASE,
)
_STREET_RE = re.compile(
    r"\b\d{1,6}\s+(?:[A-Z][A-Za-z0-9.'-]*\s+){1,4}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr|Boulevard|Blvd|Court|Ct|Way|Place|Pl)\b\.?"
)
_CITY_STATE_ZIP_RE = re.compile(r"\b[A-Z][A-Za-z.' -]{2,30},\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b")

# Words that make a contact detail the PAYER'S (organisation) contact, not the patient's.
_PAYER_CUE_RE = re.compile(
    r"\b(?:provider\s+(?:services?|relations)|customer\s+(?:service|care|support)|member\s+services?|"
    r"claims?\s+(?:department|dept\.?|office|inquir(?:y|ies)|support)|"
    r"appeals?\s+(?:department|dept\.?|office|unit|address)|payer\s+(?:services?|support)|"
    r"(?:our|the)\s+(?:office|department|team)|toll[\s-]?free|fax|facsimile|helpline|hotline|"
    r"contact\s+us|call\s+us|write\s+to\s+us|remit(?:tance)?\s+(?:address|to)|p\.?\s?o\.?\s+box)\b",
    re.IGNORECASE,
)
# Words that attribute a contact detail to the patient / a person.
_ATTRIBUTION_RE = re.compile(
    r"\b(?:patient|member|subscriber|insured|beneficiary|claimant|cell|mobile|home|personal|"
    r"callback|call\s*back|his|her|their|my)\b",
    re.IGNORECASE,
)
# Role (organisational) mailboxes are not personal contact details.
_ROLE_MAILBOX_RE = re.compile(
    r"^(?:provider|providers|claims?|appeals?|support|services?|customer|customerservice|info|contact|"
    r"help|billing|noreply|no-reply|donotreply|admin|payer|remittance)",
    re.IGNORECASE,
)
_TOLL_FREE_PREFIXES = frozenset({"800", "833", "844", "855", "866", "877", "888"})

_ANCHOR_WORDS = r"(?:mr|mrs|ms|miss|mx|dr|patient|member|subscriber|insured)"
_NAME_STOP = frozenset({"jr", "sr", "ii", "iii", "iv", "md", "phd", "dds", "esq", "mr", "mrs", "ms", "miss", "mx", "dr"})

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


def _fold(text: str) -> str:
    """Length-preserving fold: accented Latin letters -> base letter, curly -> straight apostrophes."""
    out: list[str] = []
    for ch in text:
        if ch in "\u2019\u2018\u02bc":
            out.append("'")
            continue
        decomposed = unicodedata.normalize("NFD", ch)
        base = decomposed[0] if decomposed and decomposed[0].isascii() and decomposed[0].isalpha() else ch
        out.append(base)
    return "".join(out)


def _replace_spans(segment: str, patterns: list[re.Pattern[str]], token: str) -> str:
    """Replace regex matches found on the folded segment, writing the token into the original."""
    folded = _fold(segment)
    spans: list[tuple[int, int]] = []
    for pat in patterns:
        for m in pat.finditer(folded):
            if "t" in pat.groupindex:
                a, b = m.start("t"), m.end("t")
            else:
                a, b = m.start(), m.end()
            if b > a:
                spans.append((a, b))
    if not spans:
        return segment
    spans.sort()
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out: list[str] = []
    pos = 0
    for a, b in merged:
        out.append(segment[pos:a])
        out.append(token)
        pos = b
    out.append(segment[pos:])
    return "".join(out)


def _replace_outside_tokens_folded(text: str, patterns: list[re.Pattern[str]], token: str) -> str:
    """Accent/case-insensitive replacement that never touches existing vault tokens."""
    parts: list[str] = []
    pos = 0
    for m in _TOKEN_SPAN_RE.finditer(text):
        parts.append(_replace_spans(text[pos:m.start()], patterns, token))
        parts.append(m.group(0))
        pos = m.end()
    parts.append(_replace_spans(text[pos:], patterns, token))
    return "".join(parts)


def _name_parts(raw_name: str) -> list[str]:
    """Distinct identifying parts of a captured patient name (>= 3 chars, no titles/suffixes)."""
    parts: list[str] = []
    for tok in re.findall(r"[^\s,]+", raw_name):
        t = tok.strip(".")
        if len(t) < 3 or _fold(t).lower() in _NAME_STOP:
            continue
        candidates = [t]
        if "-" in t:
            candidates.extend(c for c in t.split("-") if len(c) >= 3)
        for c in candidates:
            if c not in parts:
                parts.append(c)
    return sorted(parts, key=len, reverse=True)


def _label_words(text: str) -> set[str]:
    """Words of the letter's own structure: header labels and the payer letterhead."""
    lines = text.split("\n")
    first = _first_header_line(text)
    words: set[str] = set()
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if idx < first:
            chunk = s
        elif ":" in s and (
            any(pat.match(s) for pat in _HEADER_PATTERNS.values())
            or re.match(
                r"^(?:Notice\s+date|Billed\s+amount|Claim\s+adjustment\s+reason\s+code)\s*:",
                s,
                re.IGNORECASE,
            )
        ):
            chunk = s.split(":", 1)[0]
        else:
            continue
        words.update(re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", _fold(chunk).lower()))
    return words


def _tokenize_name_parts(
    text: str,
    raw_name: str,
    correlation_id: str,
    vault: Vault,
    benign: set[str],
) -> str:
    """Tokenize surname / first-name / hyphen-component occurrences of the patient name.

    Parts that are ordinary words (header labels or approved-SOP vocabulary, ``benign``) are only
    tokenized when anchored to an honorific or label ("Ms. Rose", "Patient Rose").
    """
    out = text
    for part in _name_parts(raw_name):
        fpart = _fold(part)
        esc = re.escape(fpart)
        anchored = re.compile(
            rf"(?<!\w){_ANCHOR_WORDS}\.?\s+(?P<t>{esc})(?![\w])", re.IGNORECASE
        )
        if fpart.lower() in benign:
            tok = vault.get_or_create_token(correlation_id, "patient_name_part_anchored", part)
            out = _replace_outside_tokens_folded(out, [anchored], tok)
        else:
            tok = vault.get_or_create_token(correlation_id, "patient_name_part", part)
            bare = re.compile(rf"(?<!\w){esc}(?!\w)", re.IGNORECASE)
            out = _replace_outside_tokens_folded(out, [bare], tok)
    return out


def _sentence_around(text: str, start: int, end: int) -> str:
    """Return the whitespace-flattened sentence containing text[start:end]."""
    pb = text.rfind("\n\n", 0, start)
    pb = 0 if pb < 0 else pb + 2
    pe = text.find("\n\n", end)
    pe = len(text) if pe < 0 else pe
    para = text[pb:pe]
    out: list[str] = []
    index_map: list[int] = []
    prev_space = False
    for i, ch in enumerate(para):
        if ch.isspace():
            if prev_space:
                continue
            out.append(" ")
            prev_space = True
        else:
            out.append(ch)
            prev_space = False
        index_map.append(i)
    flat = "".join(out)
    rel = start - pb
    fs = next((k for k, v in enumerate(index_map) if v >= rel), max(0, len(flat) - 1))
    s_idx = fs
    while s_idx > 0:
        if flat[s_idx - 1] == " " and s_idx >= 2 and flat[s_idx - 2] in ".!?":
            break
        s_idx -= 1
    e_idx = fs
    while e_idx < len(flat):
        if flat[e_idx] in ".!?" and (e_idx + 1 == len(flat) or flat[e_idx + 1] == " "):
            e_idx += 1
            break
        e_idx += 1
    return flat[s_idx:e_idx]


def _first_header_line(text: str) -> int:
    """Index of the first structured header line; everything before it is the payer letterhead."""
    for idx, ln in enumerate(text.split("\n")):
        s = ln.strip()
        if any(pat.match(s) for pat in _HEADER_PATTERNS.values()):
            return idx
        if re.match(r"^(?:Notice\s+date|Billed\s+amount)\s*:", s, re.IGNORECASE):
            return idx
    return 0


def _is_payer_contact(kind: str, match: re.Match[str], text: str, letterhead_lines: int) -> bool:
    """True when a phone/email/address match is clearly the PAYER'S own contact detail."""
    value = match.group(0)
    if kind == "phone":
        digits = re.sub(r"\D", "", value)
        if digits.startswith("1") and len(digits) == 11:
            digits = digits[1:]
        if digits[:3] in _TOLL_FREE_PREFIXES:
            return True
    if kind == "email":
        local = value.split("@", 1)[0]
        if _ROLE_MAILBOX_RE.match(local):
            return True
    line_idx = text.count("\n", 0, match.start())
    if line_idx < letterhead_lines:
        return True
    sentence = _sentence_around(text, match.start(), match.end())
    if not _PAYER_CUE_RE.search(sentence):
        return False
    masked = _PAYER_CUE_RE.sub(" ", sentence)
    return _ATTRIBUTION_RE.search(masked) is None


def _residual_reason(scrubbed: str) -> str | None:
    """Return the first fail-closed reason code for undeclared PHI left in the text."""
    if _SSN_RE.search(scrubbed):
        return "residual_ssn"
    letterhead = _first_header_line(scrubbed)
    for kind, pat, reason in (
        ("phone", _PHONE_RE, "residual_phone"),
        ("email", _EMAIL_RE, "residual_email"),
    ):
        for m in pat.finditer(scrubbed):
            if not _is_payer_contact(kind, m, scrubbed, letterhead):
                return reason
    if _BIRTH_RE.search(scrubbed):
        return "residual_birth_date"
    if _ADDRESS_LABEL_RE.search(scrubbed):
        return "residual_address"
    for pat in (_STREET_RE, _CITY_STATE_ZIP_RE):
        for m in pat.finditer(scrubbed):
            if not _is_payer_contact("address", m, scrubbed, letterhead):
                return "residual_address"
    return None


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
    # Legitimate symbols must not look like corruption: emails, URLs, money, "#123", percentages.
    body = _EMAIL_RE.sub(" ", body)
    body = re.sub(r"(?:https?://|www\.)\S+", " ", body, flags=re.IGNORECASE)
    body = re.sub(r"\$\s?[0-9][0-9,]*(?:\.\d+)?", " ", body)
    body = re.sub(r"#\s?\d+", " ", body)
    body = re.sub(r"\d+(?:\.\d+)?\s?%", " ", body)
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


def tokenize_letter(
    text: str,
    correlation_id: str,
    vault: Vault,
    tool_names: Iterable[str] = (),
    benign_words: Iterable[str] = (),
) -> TokenizationResult:
    """Detect PHI in headers and body, store tokens in vault, and check fail-closed rules.

    ``tool_names`` (from policies.yaml / agents.yaml) extends the generic injection detector.
    ``benign_words`` (approved-SOP vocabulary) marks ordinary words that must not be blindly
    replaced when they also occur as a patient name part.
    """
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

    matched_injections = InjectionGuard(tool_names).detect(normalized_text)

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
            tokenized = _replace_outside_tokens_folded(
                tokenized, _name_regexes(_fold(raw_val)), tok
            )
            continue
        if field_name in ("date_of_birth", "date_of_service"):
            pats = _date_regexes(raw_val)
        else:
            pats = _literal_regexes(raw_val)
        tokenized = _replace_outside_tokens(tokenized, pats, tok)

    # Surname / first-name / hyphen-component mentions ("Ms. Nair", "NAIR", "Priya's claim").
    if "patient_name" in captured:
        benign = {str(w).lower() for w in benign_words} | _label_words(normalized_text)
        tokenized = _tokenize_name_parts(
            tokenized, captured["patient_name"], correlation_id, vault, benign
        )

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
        residual = _residual_reason(scrubbed)
        if residual is not None:
            fail_closed = True
            fail_reason = residual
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
