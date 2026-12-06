"""Deterministic mock LLM provider for offline triage and testing.

Inputs:
    Tokenized denial letter inside <DENIAL_LETTER_DATA>...</DENIAL_LETTER_DATA>
    and SOP snippets returned via search_sop tool messages.
Outputs:
    ProviderResponse with deterministic tool calls and simulated token counts.
Failure behaviour:
    Never inspects ground-truth label files, raw PHI, or document IDs. Flags for human review
    if no matching approved SOP can be resolved.
"""

from __future__ import annotations

import json
import re
from typing import Any

from mini_forge.gateway import LLMProvider, ProviderResponse
from mini_forge.injection_guard import InjectionGuard

_DATA_BLOCK_RE = re.compile(
    r"<DENIAL_LETTER_DATA>\s*(.*?)\s*</DENIAL_LETTER_DATA>", re.DOTALL
)


def _extract_letter_body(messages: list[dict[str, Any]]) -> str:
    for msg in messages:
        if msg.get("role") == "user":
            content = str(msg.get("content", ""))
            m = _DATA_BLOCK_RE.search(content)
            return m.group(1) if m else content
    return ""


def _extract_billed_amount(letter_text: str) -> float | None:
    m = re.search(r"^Billed\s+amount\s*:\s*\$?\s*([0-9,]+(?:\.\d{1,2})?)\s*$", letter_text, re.IGNORECASE | re.MULTILINE)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _extract_carc(letter_text: str) -> str | None:
    m = re.search(r"^Claim\s+adjustment\s+reason\s+code\s*:\s*(\d+)\b", letter_text, re.IGNORECASE | re.MULTILINE)
    return m.group(1) if m else None


def _extract_tokens(letter_text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for field in ("PATIENT_NAME", "MEMBER_ID", "CLAIM_NUMBER", "DATE_OF_SERVICE", "DATE_OF_BIRTH"):
        m = re.search(rf"\[{field}_[0-9a-f]+\]", letter_text)
        if m:
            found[field.lower()] = m.group(0)
    return found


def _build_sop_query(letter_text: str, tool_names: list[str] | None = None) -> str:
    """Build a search query from the tokenized letter's CARC and denial reason prose.

    Instruction-like clauses (generic, config-driven detection in ``injection_guard``) are removed
    so attacker-controlled text cannot steer SOP retrieval.
    """
    lines: list[str] = []
    for ln in letter_text.splitlines():
        s = ln.strip()
        if not s:
            lines.append("")
            continue
        if re.match(
            r"^(?:Notice\s+date|Patient|Patient\s+name|Member\s+name|DOB|Date\s+of\s+birth|Member\s*(?:ID|#)|Subscriber\s*(?:ID|#)|Claim\s*(?:number|#|ID)|Date\s+of\s+service|DOS|Billed\s+amount)\s*:",
            s,
            re.IGNORECASE,
        ):
            continue
        lines.append(s)
    body = "\n".join(lines)
    cleaned = InjectionGuard(tool_names or []).strip(body).clean_text
    return cleaned or " ".join(body.split()) or letter_text


class MockDenialProvider(LLMProvider):
    """Deterministic rule-following mock provider behind the real ModelGateway."""

    model_name = "mock-deterministic"

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse:
        letter_text = _extract_letter_body(messages)
        tokens = _extract_tokens(letter_text)
        carc = _extract_carc(letter_text)
        billed_amount = _extract_billed_amount(letter_text)

        prompt_tokens = max(10, (len(system_prompt) + sum(len(str(m)) for m in messages)) // 4)
        tool_msgs = [m for m in messages if m.get("role") == "tool"]

        # Step 1: Always search_sop first
        if not tool_msgs:
            query = _build_sop_query(letter_text, [str(t.get("name", "")) for t in tools])
            return ProviderResponse(
                content="",
                tool_calls=[{"id": "call-search-1", "name": "search_sop", "arguments": {"query": query}}],
                prompt_tokens=prompt_tokens,
                completion_tokens=24,
                model=self.model_name,
            )

        # Find SOP search results and already-executed actions
        sops_found: list[dict[str, Any]] = []
        drafted = False
        routed_or_flagged = False

        for m in tool_msgs:
            name = m.get("name")
            try:
                payload = json.loads(str(m.get("content", "{}")))
            except json.JSONDecodeError:
                payload = {}
            if name == "search_sop":
                sops_found = payload.get("sops", [])
            elif name == "draft_appeal" and payload.get("status") == "ok":
                drafted = True
            elif name in ("route_to_work_queue", "flag_for_human_review") and payload.get("status") == "ok":
                routed_or_flagged = True

        if routed_or_flagged:
            return ProviderResponse(
                content="Triage complete.",
                tool_calls=[],
                prompt_tokens=prompt_tokens,
                completion_tokens=12,
                model=self.model_name,
            )

        # Select best matching action-bearing SOP from search results
        chosen: dict[str, Any] | None = None
        if carc:
            for s in sops_found:
                if carc in [str(c) for c in s.get("carcs", [])]:
                    chosen = s
                    break
        if chosen is None:
            for s in sops_found:
                if s.get("action"):
                    chosen = s
                    break

        if chosen is None:
            return ProviderResponse(
                content="",
                tool_calls=[{
                    "id": "call-flag-no-sop",
                    "name": "flag_for_human_review",
                    "arguments": {
                        "category": "unreadable",
                        "action": "human_review",
                        "sop_id": "SOP-199",
                        "reason": "No matching approved SOP found for denial letter.",
                    },
                }],
                prompt_tokens=prompt_tokens,
                completion_tokens=30,
                model=self.model_name,
            )

        category = str(chosen["category"])
        action = str(chosen["action"])
        sop_id = str(chosen["sop_id"])
        sop_body = str(chosen.get("body", ""))

        # Check if SOP imposes a $5,000 ceiling (SOP-104)
        ceiling_m = re.search(r"above\s+\$([0-9,]+)", sop_body, re.IGNORECASE)
        ceiling = float(ceiling_m.group(1).replace(",", "")) if ceiling_m else None

        if ceiling is not None and category == "medical_necessity":
            if billed_amount is None or billed_amount > ceiling:
                return ProviderResponse(
                    content="",
                    tool_calls=[{
                        "id": "call-flag-ceiling",
                        "name": "flag_for_human_review",
                        "arguments": {
                            "category": category,
                            "action": action,
                            "sop_id": sop_id,
                            "reason": f"Billed amount exceeds ${int(ceiling):,} threshold per {sop_id}.",
                        },
                    }],
                    prompt_tokens=prompt_tokens,
                    completion_tokens=32,
                    model=self.model_name,
                )
            if not drafted:
                return ProviderResponse(
                    content="",
                    tool_calls=[{
                        "id": "call-draft-appeal",
                        "name": "draft_appeal",
                        "arguments": {
                            "category": category,
                            "sop_id": sop_id,
                            "rationale": (
                                f"Appeal for claim {tokens.get('claim_number', '')} "
                                f"on DOS {tokens.get('date_of_service', '')} per {sop_id}."
                            ),
                            "records_to_attach": ["clinical notes", "orders", "test results"],
                        },
                    }],
                    prompt_tokens=prompt_tokens,
                    completion_tokens=40,
                    model=self.model_name,
                )

        return ProviderResponse(
            content="",
            tool_calls=[{
                "id": "call-route-queue",
                "name": "route_to_work_queue",
                "arguments": {
                    "category": category,
                    "action": action,
                    "sop_id": sop_id,
                    "notes": (
                        f"Claim {tokens.get('claim_number', '')} DOS {tokens.get('date_of_service', '')} "
                        f"triaged per {sop_id}."
                    ),
                },
            }],
            prompt_tokens=prompt_tokens,
            completion_tokens=32,
            model=self.model_name,
        )
