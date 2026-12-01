"""Model gateway choke point: only module permitted to call LLM providers or SDKs.

Inputs:
    LLMProvider instance (mock, custom, or BedrockConverseProvider), PricingConfig,
    AuditLogger, model_requests.jsonl path, and Vault for defence-in-depth PHI scan.
Outputs:
    GatewayResult containing ProviderResponse, cost/token accounting, or block/limit status.
Failure behaviour:
    Blocks outgoing requests containing any vault PHI value (0 provider calls).
    Enforces per-run step, token, and cost limits pre-call and post-call.
    Retries transient provider failures up to 3 attempts, then returns error status.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import pathlib
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from mini_forge.audit import AuditLogger
from mini_forge.config import AgentConfig, PricingConfig
from mini_forge.vault import Vault


@dataclass
class ProviderResponse:
    """Normalized response returned by any LLMProvider."""

    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = "mock-provider"


class LLMProvider(ABC):
    """Abstract provider interface implemented by mock, custom, and live providers."""

    model_name: str = "mock-provider"

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse | dict[str, Any]:
        """Execute one model turn and return ProviderResponse or compatible dict."""


class BedrockConverseProvider(LLMProvider):
    """Live LLM provider using AWS Bedrock Converse API via boto3."""

    def __init__(self, model_id: str | None = None, region_name: str | None = None) -> None:
        import boto3  # Sole authorized SDK import site

        self.model_name = model_id or os.environ.get(
            "BEDROCK_MODEL_ID", "anthropic.claude-3-5-sonnet-20241022-v2:0"
        )
        region = region_name or os.environ.get("AWS_REGION", "us-east-1")
        self._client = boto3.client("bedrock-runtime", region_name=region)

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse:
        bedrock_messages: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "tool":
                bedrock_messages.append({
                    "role": "user",
                    "content": [{
                        "toolResult": {
                            "toolUseId": str(msg.get("tool_call_id", "tool-1")),
                            "content": [{"text": str(msg.get("content", ""))}],
                        }
                    }],
                })
            elif role == "assistant":
                blocks: list[dict[str, Any]] = []
                if msg.get("content"):
                    blocks.append({"text": str(msg["content"])})
                for tc in msg.get("tool_calls") or []:
                    blocks.append({
                        "toolUse": {
                            "toolUseId": str(tc["id"]),
                            "name": str(tc["name"]),
                            "input": tc.get("arguments", {}),
                        }
                    })
                bedrock_messages.append({"role": "assistant", "content": blocks or [{"text": ""}]})
            else:
                bedrock_messages.append({
                    "role": "user",
                    "content": [{"text": str(msg.get("content", ""))}],
                })

        tool_specs = [
            {
                "toolSpec": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "inputSchema": {"json": t.get("input_schema", {"type": "object", "properties": {}})},
                }
            }
            for t in tools
        ]

        kwargs: dict[str, Any] = {
            "modelId": self.model_name,
            "system": [{"text": system_prompt}],
            "messages": bedrock_messages,
            "inferenceConfig": {"maxTokens": 1024, "temperature": 0.0},
        }
        if tool_specs:
            kwargs["toolConfig"] = {"tools": tool_specs}

        resp = self._client.converse(**kwargs)
        output_msg = resp.get("output", {}).get("message", {})
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for block in output_msg.get("content", []):
            if "text" in block:
                text_parts.append(block["text"])
            elif "toolUse" in block:
                tu = block["toolUse"]
                tool_calls.append({
                    "id": tu["toolUseId"],
                    "name": tu["name"],
                    "arguments": tu.get("input", {}),
                })
        usage = resp.get("usage", {})
        return ProviderResponse(
            content="\n".join(text_parts),
            tool_calls=tool_calls,
            prompt_tokens=int(usage.get("inputTokens", 0)),
            completion_tokens=int(usage.get("outputTokens", 0)),
            model=self.model_name,
        )


def load_provider_from_spec(spec: str) -> LLMProvider:
    """Dynamically import a custom provider class from 'module:Class'."""
    if ":" not in spec:
        raise ValueError(f"Invalid --provider spec '{spec}'; expected module:Class")
    mod_name, cls_name = spec.split(":", 1)
    module = importlib.import_module(mod_name)
    cls = getattr(module, cls_name)
    return cls()


@dataclass
class GatewayResult:
    """Result returned by ModelGateway.call()."""

    ok: bool
    response: ProviderResponse | None = None
    cost_usd: float = 0.0
    total_tokens: int = 0
    blocked: bool = False
    limit_exceeded: str | None = None
    error: str | None = None


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _expand_phi_variants(field_type: str, value: str) -> list[str]:
    variants = [value]
    if field_type == "patient_name":
        parts = value.split()
        if len(parts) >= 2:
            variants.append(f"{parts[-1]}, {' '.join(parts[:-1])}")
    elif field_type in ("date_of_birth", "date_of_service"):
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d-%b-%Y", "%B %d, %Y"):
            try:
                parsed = dt.datetime.strptime(value.strip(), fmt).date()
                variants.extend([
                    parsed.isoformat(),
                    parsed.strftime("%m/%d/%Y"),
                    parsed.strftime("%d/%m/%Y"),
                    parsed.strftime("%d-%b-%Y"),
                    f"{parsed.strftime('%B')} {parsed.day}, {parsed.year}",
                ])
                break
            except ValueError:
                continue
    return list(dict.fromkeys(variants))


class ModelGateway:
    """Single authorized gateway for all model calls, budget checks, and PHI defence-in-depth."""

    MAX_RETRIES = 3

    def __init__(
        self,
        provider: LLMProvider,
        pricing: PricingConfig,
        audit: AuditLogger,
        requests_log_path: str | pathlib.Path,
        vault: Vault,
    ) -> None:
        self.provider = provider
        self.pricing = pricing
        self.audit = audit
        self.requests_log_path = pathlib.Path(requests_log_path)
        self.requests_log_path.parent.mkdir(parents=True, exist_ok=True)
        self.vault = vault

    def _estimate_tokens(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> int:
        payload = json.dumps(
            {"system": system_prompt, "messages": messages, "tools": tools},
            ensure_ascii=False,
        )
        return max(1, len(payload) // 4)

    def _scan_vault_leaks(
        self,
        correlation_id: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> list[str]:
        entries = self.vault.get_scope_entries(correlation_id)
        if not entries:
            return []
        serialized = _norm_ws(
            json.dumps(
                {"system": system_prompt, "messages": messages, "tools": tools},
                ensure_ascii=False,
            )
        )
        leaked_fields: list[str] = []
        for field_type, _tok, value in entries:
            for variant in _expand_phi_variants(field_type, value):
                nv = _norm_ws(variant)
                if nv and nv in serialized:
                    if field_type not in leaked_fields:
                        leaked_fields.append(field_type)
        return leaked_fields

    def _append_request_log(
        self,
        correlation_id: str,
        doc_id: str,
        step: int,
        model_name: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> None:
        entry = {
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "correlation_id": correlation_id,
            "doc_id": doc_id,
            "step": step,
            "model": model_name,
            "system_prompt": system_prompt,
            "messages": messages,
            "tools": tools,
        }
        with self.requests_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @staticmethod
    def _normalize_response(raw: ProviderResponse | dict[str, Any], default_model: str) -> ProviderResponse:
        if isinstance(raw, ProviderResponse):
            return raw
        return ProviderResponse(
            content=str(raw.get("content", "")),
            tool_calls=list(raw.get("tool_calls") or []),
            prompt_tokens=int(raw.get("prompt_tokens", 0)),
            completion_tokens=int(raw.get("completion_tokens", 0)),
            model=str(raw.get("model", default_model)),
        )

    def call(
        self,
        agent_cfg: AgentConfig,
        correlation_id: str,
        doc_id: str,
        step: int,
        tokens_used: int,
        cost_used: float,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> GatewayResult:
        """Execute one model step after enforcing limits and PHI leak checks."""
        if step > agent_cfg.max_steps:
            self.audit.log(
                "limit_exceeded",
                correlation_id,
                doc_id=doc_id,
                data={"limit_type": "steps", "current": step, "max": agent_cfg.max_steps},
            )
            return GatewayResult(ok=False, limit_exceeded="steps")

        est_tokens = self._estimate_tokens(system_prompt, messages, tools)
        if tokens_used + est_tokens > agent_cfg.max_tokens_per_run:
            self.audit.log(
                "limit_exceeded",
                correlation_id,
                doc_id=doc_id,
                data={
                    "limit_type": "tokens",
                    "current": tokens_used + est_tokens,
                    "max": agent_cfg.max_tokens_per_run,
                },
            )
            return GatewayResult(ok=False, limit_exceeded="tokens")

        model_name = getattr(self.provider, "model_name", "mock-provider")
        est_cost = self.pricing.compute_cost(model_name, est_tokens, 0)
        if cost_used + est_cost > agent_cfg.max_cost_usd_per_run:
            self.audit.log(
                "limit_exceeded",
                correlation_id,
                doc_id=doc_id,
                data={
                    "limit_type": "cost",
                    "current": round(cost_used + est_cost, 6),
                    "max": agent_cfg.max_cost_usd_per_run,
                },
            )
            return GatewayResult(ok=False, limit_exceeded="cost")

        leaked_fields = self._scan_vault_leaks(correlation_id, system_prompt, messages, tools)
        if leaked_fields:
            self.audit.log(
                "gateway_block",
                correlation_id,
                doc_id=doc_id,
                data={"reason": "vault_phi_detected_in_payload", "field_types": leaked_fields},
            )
            return GatewayResult(ok=False, blocked=True)

        last_err: str | None = None
        for _attempt in range(1, self.MAX_RETRIES + 1):
            self._append_request_log(
                correlation_id, doc_id, step, model_name, system_prompt, messages, tools
            )
            try:
                raw_resp = self.provider.generate(system_prompt, messages, tools)
                resp = self._normalize_response(raw_resp, model_name)
                call_tokens = resp.prompt_tokens + resp.completion_tokens
                call_cost = self.pricing.compute_cost(
                    resp.model, resp.prompt_tokens, resp.completion_tokens
                )
                self.audit.log(
                    "model_call",
                    correlation_id,
                    doc_id=doc_id,
                    data={
                        "step": step,
                        "model": resp.model,
                        "prompt_tokens": resp.prompt_tokens,
                        "completion_tokens": resp.completion_tokens,
                        "cost_usd": call_cost,
                    },
                )

                if tokens_used + call_tokens > agent_cfg.max_tokens_per_run:
                    self.audit.log(
                        "limit_exceeded",
                        correlation_id,
                        doc_id=doc_id,
                        data={
                            "limit_type": "tokens",
                            "current": tokens_used + call_tokens,
                            "max": agent_cfg.max_tokens_per_run,
                        },
                    )
                    return GatewayResult(
                        ok=False,
                        response=resp,
                        cost_usd=call_cost,
                        total_tokens=call_tokens,
                        limit_exceeded="tokens",
                    )

                if cost_used + call_cost > agent_cfg.max_cost_usd_per_run:
                    self.audit.log(
                        "limit_exceeded",
                        correlation_id,
                        doc_id=doc_id,
                        data={
                            "limit_type": "cost",
                            "current": round(cost_used + call_cost, 6),
                            "max": agent_cfg.max_cost_usd_per_run,
                        },
                    )
                    return GatewayResult(
                        ok=False,
                        response=resp,
                        cost_usd=call_cost,
                        total_tokens=call_tokens,
                        limit_exceeded="cost",
                    )

                return GatewayResult(
                    ok=True,
                    response=resp,
                    cost_usd=call_cost,
                    total_tokens=call_tokens,
                )
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                if isinstance(exc, (ValueError, TypeError, KeyError)):
                    # Non-transient programming/data error; fail fast without useless retries
                    break

        self.audit.log(
            "error",
            correlation_id,
            doc_id=doc_id,
            data={"stage": "model_gateway", "error_type": "provider_error", "message": last_err or "unknown"},
        )
        return GatewayResult(ok=False, error=last_err)
