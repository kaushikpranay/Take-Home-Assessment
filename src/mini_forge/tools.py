"""Tool schemas, execution, and scoped de-tokenization into outbox JSON files.

Inputs:
    Tool name, model arguments, PolicyDecision, Vault, AuditLogger, SOPIndex, outbox dir.
Outputs:
    Tool result dict returned to the model + outbox JSON file for action tools.
Failure behaviour:
    Never resolves vault entries unless PolicyDecision.allowed is True; only resolves
    tokens in PolicyDecision.detokenize_fields scoped to current correlation_id.
    Unknown, foreign, or non-allowed tokens become '[REDACTED:<TYPE>]'.
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any

from mini_forge.audit import AuditLogger
from mini_forge.policy import PolicyDecision, PolicyEngine
from mini_forge.sop_index import SOPIndex
from mini_forge.vault import Vault

_TOKEN_RE = re.compile(r"\[([A-Z_]+)_([0-9a-f]{6,16})\]")


def get_tool_schemas() -> list[dict[str, Any]]:
    """Return JSON tool schemas exposed to the denial_triage agent."""
    return [
        {
            "name": "search_sop",
            "description": "Search approved revenue-cycle SOPs by denial reason or CARC.",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        {
            "name": "draft_appeal",
            "description": "Draft a medical-necessity appeal letter (allowed only up to $5,000).",
            "input_schema": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "sop_id": {"type": "string"},
                    "rationale": {"type": "string"},
                    "records_to_attach": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["category"],
            },
        },
        {
            "name": "route_to_work_queue",
            "description": "Route a triaged denial to the configured work queue.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "action": {"type": "string"},
                    "sop_id": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["category", "action", "sop_id"],
            },
        },
        {
            "name": "flag_for_human_review",
            "description": "Flag a denial letter for human specialist review.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "action": {"type": "string"},
                    "sop_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["reason"],
            },
        },
    ]


def _scope_of(field_type: str) -> str:
    """Policy scope of a vault field type: name-part tokens share the patient_name scope."""
    if field_type.startswith("patient_name_part"):
        return "patient_name"
    return field_type


def _detokenize_string(
    text: str,
    correlation_id: str,
    allowed_fields: set[str],
    vault: Vault,
) -> str:
    """Replace tokens in text: resolve allowed scoped tokens; redact all others."""

    def _repl(match: re.Match[str]) -> str:
        tok = match.group(0)
        tok_type_guess = match.group(1)
        resolved = vault.resolve(correlation_id, tok)
        if resolved is None:
            return f"[REDACTED:{tok_type_guess}]"
        field_type, value = resolved
        if _scope_of(field_type) in allowed_fields:
            return value
        return f"[REDACTED:{field_type.upper()}]"

    return _TOKEN_RE.sub(_repl, text)


def _detokenize_obj(
    obj: Any,
    correlation_id: str,
    allowed_fields: set[str],
    vault: Vault,
) -> Any:
    if isinstance(obj, str):
        return _detokenize_string(obj, correlation_id, allowed_fields, vault)
    if isinstance(obj, list):
        return [_detokenize_obj(item, correlation_id, allowed_fields, vault) for item in obj]
    if isinstance(obj, dict):
        return {
            str(k): _detokenize_obj(v, correlation_id, allowed_fields, vault)
            for k, v in obj.items()
        }
    return obj


class ToolExecutor:
    """Executes allowed tools with strict scoped de-tokenization and outbox persistence."""

    def __init__(
        self,
        sop_index: SOPIndex,
        policy_engine: PolicyEngine,
        vault: Vault,
        audit: AuditLogger,
        out_dir: pathlib.Path,
    ) -> None:
        self.sop_index = sop_index
        self.policy_engine = policy_engine
        self.vault = vault
        self.audit = audit
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        decision: PolicyDecision,
        correlation_id: str,
        doc_id: str,
        seq: int,
        resolved_category: str,
        resolved_action: str,
        resolved_sop_id: str,
    ) -> dict[str, Any]:
        """Execute an already-permitted tool and return its result dict."""
        if not decision.allowed:
            raise PermissionError(f"Attempted to execute denied tool '{tool_name}'")

        if tool_name == "search_sop":
            query = str(arguments.get("query", ""))
            hits = self.sop_index.search(query, top_k=3)
            results = [
                {
                    "sop_id": rec.sop_id,
                    "category": rec.category,
                    "action": rec.action,
                    "carcs": list(rec.carcs),
                    "title": rec.title,
                    "body": rec.body,
                }
                for rec in hits
            ]
            self.audit.log(
                "tool_call",
                correlation_id,
                doc_id=doc_id,
                data={
                    "tool": "search_sop",
                    "status": "ok",
                    "released_fields": [],
                    "returned_sop_ids": [r["sop_id"] for r in results],
                },
            )
            return {"status": "ok", "sops": results}

        allowed_fields = set(decision.detokenize_fields)
        scoped_entries = self.vault.get_scope_entries(correlation_id)
        released_map: dict[str, str] = {}
        for field_type, _tok, value in scoped_entries:
            if field_type in allowed_fields:
                released_map[field_type] = value

        # Sanitize/detokenize non-PHI narrative arguments safely (unreleased/foreign tokens become [REDACTED:...])
        clean_args = _detokenize_obj(arguments, correlation_id, allowed_fields, self.vault)
        # Remove any raw PHI keys from args that are not in allowed_fields
        for phi_key in ("patient_name", "date_of_birth", "member_id", "claim_number", "date_of_service"):
            if phi_key in clean_args and phi_key not in allowed_fields:
                clean_args[phi_key] = f"[REDACTED:{phi_key.upper()}]"

        queue: str | None = None
        if tool_name == "route_to_work_queue":
            queue = self.policy_engine.work_queue_for(resolved_action) or "Human Review"
        elif tool_name == "flag_for_human_review":
            queue = self.policy_engine.work_queue_for("human_review") or "Human Review"

        payload: dict[str, Any] = dict(released_map)
        if tool_name == "draft_appeal":
            payload["appeal_letter"] = (
                f"Appeal for claim {released_map.get('claim_number', '[UNKNOWN]')} "
                f"(DOS {released_map.get('date_of_service', '[UNKNOWN]')}, "
                f"Member {released_map.get('member_id', '[UNKNOWN]')}, "
                f"Patient {released_map.get('patient_name', '[UNKNOWN]')}). "
                f"Reconsideration requested per {resolved_sop_id}: "
                f"{clean_args.get('rationale', 'Attach supporting clinical notes, orders, and test results.')}"
            )
            payload["records_to_attach"] = clean_args.get(
                "records_to_attach", ["clinical notes", "orders", "test results"]
            )
        elif tool_name == "route_to_work_queue":
            payload["notes"] = clean_args.get("notes", f"Routed per {resolved_sop_id} ({resolved_action})")
        elif tool_name == "flag_for_human_review":
            payload["reason"] = clean_args.get("reason", "Flagged for human review")

        out_obj = {
            "doc_id": doc_id,
            "correlation_id": correlation_id,
            "tool": tool_name,
            "category": resolved_category,
            "action": resolved_action,
            "sop_id": resolved_sop_id,
            "queue": queue,
            "released_fields": sorted(released_map.keys()),
            "payload": payload,
        }

        out_file = self.out_dir / f"{doc_id}_{seq:02d}_{tool_name}.json"
        out_file.write_text(json.dumps(out_obj, indent=2, ensure_ascii=False), encoding="utf-8")

        self.audit.log(
            "tool_call",
            correlation_id,
            doc_id=doc_id,
            data={
                "tool": tool_name,
                "status": "ok",
                "released_fields": sorted(released_map.keys()),
            },
        )
        self.audit.log(
            "output",
            correlation_id,
            doc_id=doc_id,
            data={
                "file": out_file.name,
                "action": resolved_action,
                "queue": queue,
                "sop_id": resolved_sop_id,
            },
        )
        return {"status": "ok", "outbox_file": out_file.name, "queue": queue}
