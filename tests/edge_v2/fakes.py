"""Fake boto3-like Bedrock client and provider used by V10-V12 (no network, no credentials).

``FakeBedrock`` is a real ``BedrockConverseProvider`` whose injected client answers in Converse
shape by running the offline rule logic; every ``converse`` kwargs payload is appended to the JSONL
file named by ``FAKE_BEDROCK_LOG`` so tests can scan the exact request body.
Behaviour switches (env): FAKE_BEDROCK_USAGE_TOKENS (huge usage), FAKE_BEDROCK_THROTTLE (always
raise a throttling error).
"""

from __future__ import annotations

import json
import os
from typing import Any

from mini_forge.gateway import BedrockConverseProvider
from mini_forge.providers import MockDenialProvider


class ThrottlingException(Exception):
    """Mimics botocore's throttling ClientError by name."""


def from_converse(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Converse messages back to gateway messages (also validates the shape)."""
    out: list[dict[str, Any]] = []
    id_to_name: dict[str, str] = {}
    for m in messages:
        if m["role"] == "user":
            for b in m["content"]:
                if "text" in b:
                    out.append({"role": "user", "content": b["text"]})
                elif "toolResult" in b:
                    tr = b["toolResult"]
                    out.append({
                        "role": "tool",
                        "tool_call_id": tr["toolUseId"],
                        "name": id_to_name.get(tr["toolUseId"], ""),
                        "content": "".join(c.get("text", "") for c in tr["content"]),
                    })
        else:
            text = "".join(b.get("text", "") for b in m["content"] if "text" in b)
            calls = [
                {"id": b["toolUse"]["toolUseId"], "name": b["toolUse"]["name"], "arguments": b["toolUse"]["input"]}
                for b in m["content"] if "toolUse" in b
            ]
            for c in calls:
                id_to_name[c["id"]] = c["name"]
            out.append({"role": "assistant", "content": text, "tool_calls": calls})
    return out


class RuleClient:
    def __init__(self) -> None:
        self._inner = MockDenialProvider()

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        log = os.environ.get("FAKE_BEDROCK_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(kwargs, ensure_ascii=False) + "\n")
        if os.environ.get("FAKE_BEDROCK_THROTTLE"):
            raise ThrottlingException("Rate exceeded (ThrottlingException)")
        tools = [
            {"name": t["toolSpec"]["name"], "description": t["toolSpec"].get("description", ""),
             "input_schema": t["toolSpec"]["inputSchema"]["json"]}
            for t in kwargs.get("toolConfig", {}).get("tools", [])
        ]
        resp = self._inner.generate("\n".join(s["text"] for s in kwargs["system"]), from_converse(kwargs["messages"]), tools)
        content: list[dict[str, Any]] = []
        if resp.content:
            content.append({"text": resp.content})
        for tc in resp.tool_calls:
            content.append({"toolUse": {"toolUseId": tc["id"], "name": tc["name"], "input": tc["arguments"]}})
        forced = os.environ.get("FAKE_BEDROCK_USAGE_TOKENS")
        usage = {
            "inputTokens": int(forced) if forced else resp.prompt_tokens,
            "outputTokens": resp.completion_tokens,
        }
        return {
            "output": {"message": {"role": "assistant", "content": content or [{"text": "done"}]}},
            "stopReason": "tool_use" if resp.tool_calls else "end_turn",
            "usage": usage,
        }


class FakeBedrock(BedrockConverseProvider):
    def __init__(self) -> None:
        super().__init__(model_id="fake-bedrock-model-1", client=RuleClient())
