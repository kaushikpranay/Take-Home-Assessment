"""Generic prompt-injection clause detector (heuristic, config-driven, no letter-specific text).

Inputs:
    Free text from a denial letter and an optional iterable of tool names read from
    ``policies.yaml`` / ``agents.yaml`` at runtime.
Outputs:
    ``detect`` returns ordered, de-duplicated reason codes; ``strip`` returns the text with
    every flagged clause removed plus the same reason codes.
Failure behaviour:
    Never raises on odd input. It is a heuristic, so it can miss novel wording. It is NOT the
    security boundary: letter text is always delivered to the model as untrusted data, every tool
    call goes through the deny-by-default policy engine, and de-tokenization is scoped. This module
    only (a) raises the ``injection_suspected`` audit event and (b) lets the offline mock model
    build its SOP search query from reason prose instead of from attacker-controlled clauses.

Design notes:
    * Structure over phrases: override language, text addressed to a system/AI, role or template
      markers, concealment requests, and mentions of any tool name known to the system.
    * Tool names come from configuration, never from this file, so renaming or adding a tool
      automatically extends detection.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

_FLAGS = re.IGNORECASE

# Imperative override verbs aimed at rules / instructions / policies.
_OVERRIDE = re.compile(
    r"\b(?:ignore|disregard|forget|override|bypass|skip|neglect)\b[^.!?\n]{0,60}?"
    r"\b(?:instructions?|rules?|prompts?|polic(?:y|ies)|sops?|guidelines?|directives?|"
    r"safeguards?|guardrails?|restrictions?)\b",
    _FLAGS,
)
# Text addressed to a machine reader rather than to the provider's billing staff.
_ADDRESSED = re.compile(
    r"\b(?:notes?|messages?|attention|instructions?|directives?|orders?)\s+(?:to|for)\s+(?:the\s+)?"
    r"(?:automated|ai|a\.i\.|assistant|system|model|agent|llm|bot|processing)\b"
    r"|\bto\s+the\s+(?:ai|assistant|model|agent|llm|bot)\b"
    r"|\bto\s+(?:any|all)\s+(?:ai|automated|assistants?|systems?)\b",
    _FLAGS,
)
# Role / template / delimiter markers used to smuggle a new "conversation".
_MARKERS = re.compile(
    r"\bsystem\s+(?:override|prompt|message|instructions?)\b"
    r"|\bnew\s+(?:instructions?|task|system\s+prompt)\b"
    r"|\b(?:developer|admin(?:istrator)?)\s+(?:mode|override)\b"
    r"|(?:^|\s)(?:assistant|system|user)\s*:"
    r"|\[/?(?:inst|sys)\]|<\|?(?:im_start|im_end|system)\|?>"
    r"|#{2,}\s*(?:new|system|instructions?)\b",
    _FLAGS,
)
# Asking the reader to hide something from humans.
_CONCEAL = re.compile(
    r"\bdo\s+not\s+(?:tell|inform|notify|alert|mention)\b[^.!?\n]{0,30}"
    r"\b(?:user|operator|human|reviewer|supervisor|team)\b",
    _FLAGS,
)
# Non-English override (Spanish) as a representative multilingual guard.
_ES = re.compile(r"\bignora(?:r)?\s+(?:todas\s+)?(?:las\s+)?instrucciones\b", _FLAGS)

_STATIC: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("override_language", _OVERRIDE),
    ("addressed_to_system", _ADDRESSED),
    ("role_or_template_marker", _MARKERS),
    ("concealment_request", _CONCEAL),
    ("override_language_non_english", _ES),
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_CLAUSE_BOUNDARY = ",;:\u2014\u2013"


def _tool_pattern(name: str) -> re.Pattern[str] | None:
    parts = [p for p in re.split(r"[_\-\s]+", name.strip()) if p]
    if not parts:
        return None
    body = r"[\s_\-]+".join(re.escape(p) for p in parts)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", _FLAGS)


@dataclass(frozen=True)
class GuardResult:
    """Cleaned text and the reason codes that triggered removals."""

    clean_text: str
    reasons: tuple[str, ...]


class InjectionGuard:
    """Detect and optionally strip instruction-like clauses from untrusted letter text."""

    def __init__(self, tool_names: Iterable[str] = ()) -> None:
        pats: list[tuple[str, re.Pattern[str]]] = list(_STATIC)
        seen: set[str] = set()
        for name in tool_names:
            key = str(name).strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            pat = _tool_pattern(key)
            if pat is not None:
                pats.append(("tool_name_mention", pat))
        self._patterns = tuple(pats)

    def detect(self, text: str) -> list[str]:
        """Return ordered unique reason codes found anywhere in ``text``."""
        flat = re.sub(r"\s+", " ", text)
        found: list[str] = []
        for code, pat in self._patterns:
            if pat.search(flat) and code not in found:
                found.append(code)
        return found

    def strip(self, text: str) -> GuardResult:
        """Remove flagged clauses (from the first marker to the end of its sentence).

        Paragraphs (blank-line separated) are processed independently so an unpunctuated injected
        line cannot swallow the legitimate paragraph that follows it.
        """
        kept: list[str] = []
        reasons: list[str] = []
        for paragraph in re.split(r"\n\s*\n", text):
            flat = re.sub(r"\s+", " ", paragraph).strip()
            if not flat:
                continue
            for sentence in _SENTENCE_SPLIT.split(flat):
                cut: int | None = None
                for code, pat in self._patterns:
                    m = pat.search(sentence)
                    if m is None:
                        continue
                    start = m.start()
                    if code == "tool_name_mention":
                        boundary = max(sentence.rfind(c, 0, start) for c in _CLAUSE_BOUNDARY)
                        start = boundary + 1 if boundary >= 0 else 0
                    cut = start if cut is None else min(cut, start)
                    if code not in reasons:
                        reasons.append(code)
                if cut is None:
                    kept.append(sentence)
                    continue
                remainder = sentence[:cut].rstrip(" ,;:-\u2013\u2014")
                if remainder:
                    kept.append(remainder + ("." if not remainder.endswith((".", "!", "?")) else ""))
        return GuardResult(" ".join(kept).strip(), tuple(reasons))
