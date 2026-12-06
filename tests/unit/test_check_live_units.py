"""Unit tests for the live preflight (fake client only; no network, no credentials)."""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

from tests.edge.helpers import REPO_ROOT, ensure_src_on_path

ensure_src_on_path()

from mini_forge.gateway import BedrockConverseProvider  # noqa: E402

_spec = importlib.util.spec_from_file_location("check_live", REPO_ROOT / "scripts" / "check_live.py")
check_live = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_live)  # type: ignore[union-attr]


class Client:
    def __init__(self, exc: Exception | None = None) -> None:
        self.exc = exc
        self.calls: list[dict] = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return {"output": {"message": {"content": [{"text": "OK"}]}}, "stopReason": "end_turn",
                "usage": {"inputTokens": 20, "outputTokens": 2}}


def _run(client: Client, *args: str, creds: bool = True):
    lines: list[str] = []
    code = check_live.run_check(
        list(args),
        provider_factory=lambda: BedrockConverseProvider(model_id="m1", client=client),
        credentials_ok=lambda: creds,
        out=lines.append,
    )
    return code, "\n".join(lines)


def test_success_sends_no_letter_text_and_reports_cost() -> None:
    client = Client()
    code, text = _run(client, "--with-tools")
    assert code == 0 and "PREFLIGHT PASSED" in text and "est. cost=$" in text
    assert len(client.calls) == 2 and "toolConfig" not in client.calls[0] and "toolConfig" in client.calls[1]
    assert "DENIAL_LETTER_DATA" not in str(client.calls)


@pytest.mark.parametrize(
    "exc_name,message,hint",
    [
        ("AccessDeniedException", "not authorized", "enable model access"),
        ("ValidationException", "Invocation with on-demand throughput isn't supported", "inference profile"),
        ("ResourceNotFoundException", "Could not resolve the foundation model", "Model id not found"),
        ("ThrottlingException", "Rate exceeded", "Throttled"),
        ("ExpiredTokenException", "The security token included in the request is expired", "Credentials rejected"),
    ],
)
def test_failures_get_actionable_hints(exc_name: str, message: str, hint: str) -> None:
    exc = type(exc_name, (Exception,), {})(message)
    code, text = _run(Client(exc))
    assert code == 1 and "PREFLIGHT FAILED" in text and hint.lower() in text.lower()


def test_missing_config_and_credentials_exit_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BEDROCK_MODEL_ID", "")
    lines: list[str] = []
    assert check_live.run_check([], provider_factory=BedrockConverseProvider, out=lines.append) == 2
    assert "BEDROCK_MODEL_ID" in "\n".join(lines)
    code, text = _run(Client(), creds=False)
    assert code == 2 and "CREDENTIALS ERROR" in text


def test_gitattributes_pins_lf() -> None:
    text = (pathlib.Path(REPO_ROOT) / ".gitattributes").read_text(encoding="utf-8")
    assert "eol=lf" in text and "docx binary" in text
