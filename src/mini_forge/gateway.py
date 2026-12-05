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
import time
import unicodedata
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


class ProviderConfigError(Exception):
    """Raised when a live provider is misconfigured (missing model id or region)."""


class ProviderPermanentError(Exception):
    """Non-retriable provider outcome (truncated output, content filtered, invalid history)."""


def _nonblank(text: Any) -> bool:
    return bool(str(text).strip())


class BedrockConverseProvider(LLMProvider):
    """Live LLM provider using the AWS Bedrock Converse API (boto3).

    Inputs: optional ``model_id`` / ``region_name`` (else ``BEDROCK_MODEL_ID`` / ``AWS_REGION``),
    and an optional pre-built ``client`` (tests inject a fake; production builds a boto3 client).
    Failure behaviour: raises ``ProviderConfigError`` immediately when the model id or region is
    missing (no hard-coded default model, which could be retired); raises
    ``ProviderPermanentError`` for truncated/filtered output or an invalid tool-call history.
    """

    def __init__(
        self,
        model_id: str | None = None,
        region_name: str | None = None,
        client: Any = None,
    ) -> None:
        model = (model_id or os.environ.get("BEDROCK_MODEL_ID") or "").strip()
        if not model:
            raise ProviderConfigError(
                "BEDROCK_MODEL_ID is not set. Set it in .env to a model id or inference profile "
                "you have access to (live mode requires an explicit model)."
            )
        self.model_name = model
        if client is not None:
            self._client = client
            return
        region = (
            region_name or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""
        ).strip()
        if not region:
            raise ProviderConfigError("AWS_REGION is not set. Set it in .env for live mode.")
        import boto3  # Sole authorized SDK import site

        self._client = boto3.client("bedrock-runtime", region_name=region)

    @staticmethod
    def build_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert gateway messages to strictly alternating Converse messages.

        Consecutive tool results of one assistant turn are merged into ONE user message; blank
        text blocks are never emitted; toolUse/toolResult ids must pair up.
        """
        out: list[dict[str, Any]] = []

        def push(role: str, blocks: list[dict[str, Any]]) -> None:
            if not blocks:
                return
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": list(blocks)})

        for msg in messages:
            role = msg.get("role", "user")
            if role == "tool":
                text = str(msg.get("content", ""))
                push("user", [{
                    "toolResult": {
                        "toolUseId": str(msg.get("tool_call_id", "")),
                        "content": [{"text": text if _nonblank(text) else "(empty result)"}],
                    }
                }])
            elif role == "assistant":
                blocks: list[dict[str, Any]] = []
                if _nonblank(msg.get("content") or ""):
                    blocks.append({"text": str(msg["content"])})
                for tc in msg.get("tool_calls") or []:
                    blocks.append({
                        "toolUse": {
                            "toolUseId": str(tc["id"]),
                            "name": str(tc["name"]),
                            "input": tc.get("arguments", {}) or {},
                        }
                    })
                push("assistant", blocks)
            else:
                text = str(msg.get("content", ""))
                push("user", [{"text": text}] if _nonblank(text) else [])

        if out and out[0]["role"] != "user":
            raise ProviderPermanentError("Converse history must start with a user message")

        # Pairing: every toolUse id needs a toolResult id in the next user message.
        for i, m in enumerate(out):
            used = [b["toolUse"]["toolUseId"] for b in m["content"] if "toolUse" in b]
            if not used:
                continue
            nxt = out[i + 1] if i + 1 < len(out) else None
            got = (
                {b["toolResult"]["toolUseId"] for b in nxt["content"] if "toolResult" in b}
                if nxt and nxt["role"] == "user"
                else set()
            )
            if i + 1 < len(out) and not set(used) <= got:
                raise ProviderPermanentError("toolUse ids without matching toolResult ids")
        return out

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse:
        bedrock_messages = self.build_messages(messages)
        has_tool_blocks = any(
            "toolUse" in b or "toolResult" in b for m in bedrock_messages for b in m["content"]
        )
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
        if has_tool_blocks and not tool_specs:
            raise ProviderPermanentError("toolConfig is required when the history contains tool blocks")

        kwargs: dict[str, Any] = {
            "modelId": self.model_name,
            "system": [{"text": system_prompt}] if _nonblank(system_prompt) else [],
            "messages": bedrock_messages,
            "inferenceConfig": {"maxTokens": 1024, "temperature": 0.0},
        }
        if tool_specs:
            kwargs["toolConfig"] = {"tools": tool_specs}

        resp = self._client.converse(**kwargs)
        stop = str(resp.get("stopReason", ""))
        if stop in ("max_tokens", "content_filtered", "guardrail_intervened"):
            raise ProviderPermanentError(f"Model stopped without a usable answer (stopReason={stop})")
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


_LETTER_BLOCK_RE = re.compile(r"<DENIAL_LETTER_DATA>(.*?)</DENIAL_LETTER_DATA>", re.DOTALL)


def _fold_text(text: str) -> str:
    """Length-preserving accent/apostrophe fold used for whole-word name-part matching."""
    out: list[str] = []
    for ch in text:
        if ch in "\u2019\u2018\u02bc":
            out.append("'")
            continue
        d = unicodedata.normalize("NFD", ch)
        out.append(d[0] if d and d[0].isascii() and d[0].isalpha() else ch)
    return "".join(out)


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
    # Seconds * attempt to wait after a throttling error (override via env for tests).
    backoff_seconds = float(os.environ.get("MINI_FORGE_RETRY_BACKOFF_SECONDS", "0.5"))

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
        # Name parts are matched as whole words, only inside the letter data block of user
        # messages (the only channel real PHI could travel on). SOP text returned by tools, the
        # instruction wrapper and the model's own words cannot trigger a false block.
        letter_chunks: list[str] = []
        for m in messages:
            if m.get("role") != "user":
                continue
            content = str(m.get("content", ""))
            blocks = _LETTER_BLOCK_RE.findall(content)
            letter_chunks.extend(blocks if blocks else [content])
        letter_side = _fold_text("\n".join(letter_chunks)).lower()
        leaked_fields: list[str] = []
        for field_type, _tok, value in entries:
            if field_type.startswith("patient_name_part"):
                fpart = re.escape(_fold_text(value).lower())
                if field_type.endswith("_anchored"):
                    pat = rf"(?<!\w)(?:mr|mrs|ms|miss|mx|dr|patient|member|subscriber|insured)\.?\s+{fpart}(?!\w)"
                else:
                    pat = rf"(?<!\w){fpart}(?!\w)"
                if re.search(pat, letter_side) and "patient_name" not in leaked_fields:
                    leaked_fields.append("patient_name")
                continue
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
                if isinstance(exc, (ValueError, TypeError, KeyError, ProviderPermanentError)):
                    # Non-transient programming/data/model error; fail fast without useless retries
                    break
                if "throttl" in f"{type(exc).__name__} {exc}".lower():
                    time.sleep(self.backoff_seconds * _attempt)

        self.audit.log(
            "error",
            correlation_id,
            doc_id=doc_id,
            data={"stage": "model_gateway", "error_type": "provider_error", "message": last_err or "unknown"},
        )
        return GatewayResult(ok=False, error=last_err)
