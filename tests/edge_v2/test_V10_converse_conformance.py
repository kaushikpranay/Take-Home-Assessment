"""V10: BedrockConverseProvider builds valid, strictly alternating Converse requests and parses replies."""

from __future__ import annotations

import pytest

from tests.edge.helpers import ensure_src_on_path

ensure_src_on_path()

from mini_forge.tools import get_tool_schemas  # noqa: E402


class Recorder:
    def __init__(self, reply: dict) -> None:
        self.reply = reply
        self.calls: list[dict] = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


def _no_blank_text(messages) -> bool:
    return all(b["text"].strip() for m in messages for b in m["content"] if "text" in b)


def test_V10_converse_conformance() -> None:
    # Imported here so an old code base fails this test cleanly instead of failing collection.
    from mini_forge.gateway import BedrockConverseProvider, ProviderPermanentError

    reply = {
        "output": {"message": {"role": "assistant", "content": [
            {"text": "thinking"},
            {"toolUse": {"toolUseId": "a1", "name": "search_sop", "input": {"query": "x"}}},
            {"toolUse": {"toolUseId": "a2", "name": "route_to_work_queue", "input": {"category": "c", "action": "a", "sop_id": "SOP-1"}}},
        ]}},
        "stopReason": "tool_use",
        "usage": {"inputTokens": 120, "outputTokens": 33},
    }
    client = Recorder(reply)
    prov = BedrockConverseProvider(model_id="test-model", client=client)
    tools = get_tool_schemas()

    history = [
        {"role": "user", "content": "<DENIAL_LETTER_DATA>x</DENIAL_LETTER_DATA>"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "name": "search_sop", "arguments": {"query": "q"}},
            {"id": "t2", "name": "search_sop", "arguments": {"query": "q2"}},
        ]},
        {"role": "tool", "tool_call_id": "t1", "name": "search_sop", "content": "r1"},
        {"role": "tool", "tool_call_id": "t2", "name": "search_sop", "content": "   "},
    ]
    resp = prov.generate("system text", history, tools)

    kw = client.calls[0]
    msgs = kw["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"], [m["role"] for m in msgs]
    results = [b["toolResult"] for b in msgs[2]["content"] if "toolResult" in b]
    assert [r["toolUseId"] for r in results] == ["t1", "t2"]
    assert all(r["content"][0]["text"].strip() for r in results)
    uses = [b["toolUse"]["toolUseId"] for b in msgs[1]["content"] if "toolUse" in b]
    assert uses == ["t1", "t2"]
    assert _no_blank_text(msgs)
    assert kw["modelId"] == "test-model"
    assert isinstance(kw["system"], list) and kw["system"][0]["text"] == "system text"
    assert "toolConfig" in kw and kw["toolConfig"]["tools"]
    assert "inferenceConfig" in kw

    assert [c["name"] for c in resp.tool_calls] == ["search_sop", "route_to_work_queue"]
    assert (resp.prompt_tokens, resp.completion_tokens) == (120, 33)

    # An empty assistant turn must not produce a blank block or break alternation.
    client2 = Recorder(reply)
    prov2 = BedrockConverseProvider(model_id="test-model", client=client2)
    prov2.generate("s", [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "second"},
    ], tools)
    m2 = client2.calls[0]["messages"]
    assert [m["role"] for m in m2] == ["user"] and _no_blank_text(m2)

    # Truncated / filtered output is surfaced as an error, never as a success.
    for stop in ("max_tokens", "content_filtered"):
        bad = dict(reply, stopReason=stop)
        prov3 = BedrockConverseProvider(model_id="test-model", client=Recorder(bad))
        with pytest.raises(ProviderPermanentError) as exc:
            prov3.generate("s", [{"role": "user", "content": "x"}], tools)
        assert stop in str(exc.value)

    # toolUse without a matching toolResult is rejected locally (it would be a 400 from the API).
    prov4 = BedrockConverseProvider(model_id="test-model", client=Recorder(reply))
    with pytest.raises(ProviderPermanentError):
        prov4.generate("s", [
            {"role": "user", "content": "x"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "z1", "name": "search_sop", "arguments": {}}]},
            {"role": "user", "content": "next"},
        ], tools)
