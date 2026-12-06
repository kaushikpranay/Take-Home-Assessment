"""Preflight for the live (AWS Bedrock) mode: proves config, credentials and one tiny model call.

Usage:
    python scripts/check_live.py [--with-tools] [--pricing config/pricing.yaml]

What it does (no letter text, no PHI is ever sent):
  1. loads ``.env`` (like run.py), requires ``BEDROCK_MODEL_ID`` and ``AWS_REGION``;
  2. checks that boto3 can find AWS credentials;
  3. sends ONE tiny prompt ("Reply with the single word OK.") through the same
     ``BedrockConverseProvider`` the batch runner uses and prints model, region, latency, tokens and
     the estimated cost using config/pricing.yaml;
  4. with ``--with-tools`` sends a second tiny request that includes the real tool schemas, which
     proves the model/profile accepts Converse tool use.

Exit codes: 0 ok, 1 the call failed (hint printed), 2 configuration or credentials missing.
Failure hints cover the usual first-run problems: model access not enabled, on-demand throughput
needing an inference profile id, wrong region, throttling.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys
import time
from collections.abc import Callable
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from mini_forge.config import load_pricing_config  # noqa: E402
from mini_forge.gateway import BedrockConverseProvider, ProviderConfigError  # noqa: E402
from mini_forge.tools import get_tool_schemas  # noqa: E402


def explain_failure(exc: Exception) -> str:
    """Map a Bedrock/boto3 failure to the most likely fix."""
    text = f"{type(exc).__name__} {exc}".lower()
    if "accessdenied" in text or "not authorized" in text:
        return "Access denied: enable model access for this model in the Bedrock console and check the IAM policy (bedrock:InvokeModel)."
    if "on-demand throughput" in text or "inference profile" in text:
        return "This model needs an inference profile: set BEDROCK_MODEL_ID to the inference profile id shown in the Bedrock console."
    if "resourcenotfound" in text or "could not resolve the foundation model" in text or "model identifier is invalid" in text:
        return "Model id not found in this region: check BEDROCK_MODEL_ID spelling and that AWS_REGION is the region where you enabled it."
    if "throttl" in text:
        return "Throttled: wait a minute and retry, or request a quota increase."
    if "expiredtoken" in text or "unrecognizedclient" in text or "invalidsignature" in text or "security token" in text:
        return "Credentials rejected or expired: refresh them (aws configure, aws sso login, or new AWS_* variables)."
    if "endpointconnection" in text or "connecttimeout" in text:
        return "Cannot reach AWS: check network/proxy and AWS_REGION."
    return "Unexpected error: see the message above."


def run_check(
    argv: list[str] | None = None,
    *,
    provider_factory: Callable[[], BedrockConverseProvider] | None = None,
    credentials_ok: Callable[[], bool] | None = None,
    out: Callable[[str], None] = print,
) -> int:
    ap = argparse.ArgumentParser(description="Live-mode preflight (one tiny Bedrock call, no PHI)")
    ap.add_argument("--with-tools", action="store_true", help="also verify Converse tool use")
    ap.add_argument("--pricing", default=str(ROOT / "config" / "pricing.yaml"))
    args = ap.parse_args(argv)

    if provider_factory is None:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
        provider_factory = BedrockConverseProvider
        if credentials_ok is None:
            def credentials_ok() -> bool:
                import boto3

                return boto3.Session().get_credentials() is not None

    try:
        provider = provider_factory()
    except ProviderConfigError as exc:
        out(f"CONFIG ERROR: {exc}")
        return 2
    if credentials_ok is not None and not credentials_ok():
        out("CREDENTIALS ERROR: boto3 found no AWS credentials (run `aws configure`, `aws sso login`, or set AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY).")
        return 2

    pricing = load_pricing_config(pathlib.Path(args.pricing))
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "(injected client)"
    out(f"model={provider.model_name} region={region}")

    def call(label: str, tools: list[dict[str, Any]]) -> bool:
        started = time.monotonic()
        try:
            resp = provider.generate(
                "You are a connectivity test. Answer briefly.",
                [{"role": "user", "content": "Reply with the single word OK."}],
                tools,
            )
        except Exception as exc:  # noqa: BLE001 - preflight must report every failure mode
            out(f"{label}: FAILED {type(exc).__name__}: {exc}")
            out(f"HINT: {explain_failure(exc)}")
            return False
        cost = pricing.compute_cost(provider.model_name, resp.prompt_tokens, resp.completion_tokens)
        out(
            f"{label}: OK in {time.monotonic() - started:.2f}s, tokens in/out="
            f"{resp.prompt_tokens}/{resp.completion_tokens}, est. cost=${cost:.6f}, "
            f"reply={(resp.content or '(tool call)')[:40]!r}"
        )
        return True

    ok = call("basic call", [])
    if ok and args.with_tools:
        ok = call("tool-use call", get_tool_schemas())
    out("pricing note: config/pricing.yaml must contain this model's real price; unknown models use a conservative default.")
    out("PREFLIGHT PASSED: you can run `python run.py --input documents/ --mode live`." if ok else "PREFLIGHT FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(run_check())
