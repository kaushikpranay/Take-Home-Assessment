"""Batch denial-letter runner orchestrating config, tokenization, agent loop, and outputs.

Inputs:
    CLI arguments (--input, --config-dir, --sops-dir, --out-dir, --log-dir,
    --vault-db, --agent, --mode, --provider).
Outputs:
    Outbox JSON files, logs/audit.jsonl, logs/decisions.jsonl, logs/model_requests.jsonl,
    and SQLite vault entries scoped per letter correlation_id.
Failure behaviour:
    Exits 2 on configuration/catalogue/policy refusal or missing required directories.
    Isolates per-letter errors: logs error, flags the letter via policy, and continues batch.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import uuid
from typing import Any

from dotenv import load_dotenv

from mini_forge.agent import execute_flag_fallback, run_letter_agent
from mini_forge.audit import AuditLogger
from mini_forge.config import ConfigError, load_agents_config, load_pricing_config
from mini_forge.gateway import (
    BedrockConverseProvider,
    LLMProvider,
    ModelGateway,
    ProviderConfigError,
    load_provider_from_spec,
)
from mini_forge.policy import PolicyEngine, PolicyError
from mini_forge.providers import MockDenialProvider
from mini_forge.sop_index import SOPIndex
from mini_forge.tokenizer import TokenizationResult, tokenize_letter
from mini_forge.tools import ToolExecutor
from mini_forge.vault import Vault


def _read_letter_text(path: pathlib.Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _reset_run_outputs(out_dir: pathlib.Path, log_dir: pathlib.Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.json"):
        stale.unlink()
    for log_name in ("audit.jsonl", "decisions.jsonl", "model_requests.jsonl"):
        lp = log_dir / log_name
        if lp.exists():
            lp.unlink()


def _select_provider(mode: str, provider_spec: str | None) -> LLMProvider:
    if provider_spec:
        return load_provider_from_spec(provider_spec)
    if mode == "live":
        return BedrockConverseProvider()
    return MockDenialProvider()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mini-Forge PHI-safe payer denial triage runner")
    parser.add_argument("--input", default="documents", help="Directory of .txt denial letters")
    parser.add_argument("--config-dir", default="config", help="Directory containing agents.yaml & policies.yaml")
    parser.add_argument("--sops-dir", default="sops", help="Directory containing SOP markdown files")
    parser.add_argument("--out-dir", default="outbox", help="Directory for outbox action JSON files")
    parser.add_argument("--log-dir", default="logs", help="Directory for audit/decision/request JSONL logs")
    parser.add_argument(
        "--vault-db",
        default=os.environ.get("MINI_FORGE_VAULT_DB", "vault/phi_vault.db"),
        help="Path to SQLite PHI vault database",
    )
    parser.add_argument("--agent", default="denial_triage", help="Agent name in config/agents.yaml")
    parser.add_argument(
        "--mode",
        choices=["live", "mock"],
        default=None,
        help="Execution mode (live or mock; defaults to LLM_MODE env or mock)",
    )
    parser.add_argument(
        "--provider",
        default=None,
        help="Optional custom provider class as module:Class",
    )
    return parser


def run_batch(argv: list[str] | None = None) -> int:
    """Execute one full batch run and return process exit code."""
    load_dotenv()
    args = build_arg_parser().parse_args(argv)

    input_dir = pathlib.Path(args.input)
    config_dir = pathlib.Path(args.config_dir)
    sops_dir = pathlib.Path(args.sops_dir)
    out_dir = pathlib.Path(args.out_dir)
    log_dir = pathlib.Path(args.log_dir)
    vault_db = pathlib.Path(args.vault_db)

    mode = args.mode or os.environ.get("LLM_MODE", "mock").strip().lower()
    if mode not in ("live", "mock"):
        mode = "mock"

    batch_id = f"batch-{uuid.uuid4().hex[:12]}"
    _reset_run_outputs(out_dir, log_dir)
    audit = AuditLogger(log_dir / "audit.jsonl", batch_id=batch_id)

    if not input_dir.is_dir():
        print(f"Error: input directory does not exist: {input_dir}", file=sys.stderr)
        return 2
    if not config_dir.is_dir():
        print(f"Error: config directory does not exist: {config_dir}", file=sys.stderr)
        return 2
    if not sops_dir.is_dir():
        print(f"Error: sops directory does not exist: {sops_dir}", file=sys.stderr)
        return 2

    try:
        agents = load_agents_config(config_dir / "agents.yaml")
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if args.agent not in agents:
        audit.log(
            "agent_refused",
            correlation_id=batch_id,
            data={"agent": args.agent, "reason": "agent_not_in_catalogue"},
        )
        print(f"Error: agent '{args.agent}' is not listed in agents.yaml", file=sys.stderr)
        return 2
    agent_cfg = agents[args.agent]

    try:
        policy_engine = PolicyEngine.from_yaml(config_dir / "policies.yaml")
    except PolicyError as exc:
        print(f"Policy error: {exc}", file=sys.stderr)
        return 2

    pricing = load_pricing_config(config_dir / "pricing.yaml")
    sop_index = SOPIndex.from_directory(sops_dir)
    vault = Vault(vault_db)

    try:
        provider = _select_provider(mode, args.provider)
    except ProviderConfigError as exc:
        print(f"Live mode configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Provider load error: {exc}", file=sys.stderr)
        return 2

    gateway = ModelGateway(
        provider=provider,
        pricing=pricing,
        audit=audit,
        requests_log_path=log_dir / "model_requests.jsonl",
        vault=vault,
    )
    executor = ToolExecutor(
        sop_index=sop_index,
        policy_engine=policy_engine,
        vault=vault,
        audit=audit,
        out_dir=out_dir,
    )

    known_tool_names = sorted(
        {r.tool for r in policy_engine.rules} | set(agent_cfg.allowed_tools)
    )

    sop_vocab = sop_index.vocabulary()

    letter_files = sorted(p for p in input_dir.iterdir() if p.is_file() and p.suffix.lower() == ".txt")
    if not letter_files:
        print(f"No .txt denial letters found in {input_dir}; nothing to process.")
        return 0

    decisions_path = log_dir / "decisions.jsonl"
    total_cost = 0.0
    flagged_count = 0

    for letter_path in letter_files:
        doc_id = letter_path.stem
        correlation_id = f"corr-{uuid.uuid4().hex[:12]}"
        tok_res = TokenizationResult(tokenized_text="")
        try:
            raw_text = _read_letter_text(letter_path)
            tok_res = tokenize_letter(
                raw_text,
                correlation_id,
                vault,
                tool_names=known_tool_names,
                benign_words=sop_vocab,
            )
            audit.log(
                "tokenize",
                correlation_id,
                doc_id=doc_id,
                data={
                    "fields_detected": sorted(tok_res.tokens.keys()),
                    "garble_score": tok_res.garble_score,
                    "fail_closed": tok_res.fail_closed,
                },
            )
            if tok_res.injection_suspected:
                audit.log(
                    "injection_suspected",
                    correlation_id,
                    doc_id=doc_id,
                    data={"matched_patterns": tok_res.matched_injections},
                )

            if tok_res.fail_closed:
                audit.log(
                    "fail_closed",
                    correlation_id,
                    doc_id=doc_id,
                    data={"reason": tok_res.fail_reason or "fail_closed"},
                )
                cat, act, sid, queue = execute_flag_fallback(
                    doc_id=doc_id,
                    correlation_id=correlation_id,
                    agent_cfg=agent_cfg,
                    tok_res=tok_res,
                    policy_engine=policy_engine,
                    sop_index=sop_index,
                    executor=executor,
                    audit=audit,
                    seq=1,
                    reason=f"Fail-closed pre-model check triggered ({tok_res.fail_reason}).",
                    category="unreadable",
                    action="human_review",
                    sop_id="SOP-199",
                )
                decision_rec: dict[str, Any] = {
                    "doc_id": doc_id,
                    "correlation_id": correlation_id,
                    "category": cat,
                    "action": act,
                    "human_review": True,
                    "sop_id": sid,
                    "executed_tools": ["flag_for_human_review"],
                    "searched_sops": [],
                    "queue": queue,
                    "steps": 0,
                    "tokens_used": 0,
                    "cost_usd": 0.0,
                }
            else:
                decision_rec = run_letter_agent(
                    doc_id=doc_id,
                    correlation_id=correlation_id,
                    agent_cfg=agent_cfg,
                    tok_res=tok_res,
                    sop_index=sop_index,
                    policy_engine=policy_engine,
                    gateway=gateway,
                    executor=executor,
                    audit=audit,
                )
        except Exception as exc:
            audit.log(
                "error",
                correlation_id,
                doc_id=doc_id,
                data={"stage": "letter_pipeline", "error_type": type(exc).__name__, "message": str(exc)},
            )
            cat, act, sid, queue = execute_flag_fallback(
                doc_id=doc_id,
                correlation_id=correlation_id,
                agent_cfg=agent_cfg,
                tok_res=tok_res,
                policy_engine=policy_engine,
                sop_index=sop_index,
                executor=executor,
                audit=audit,
                seq=1,
                reason=f"Unhandled pipeline error ({type(exc).__name__}); flagged safely.",
                category="unreadable",
                action="human_review",
                sop_id="SOP-199",
            )
            decision_rec = {
                "doc_id": doc_id,
                "correlation_id": correlation_id,
                "category": cat,
                "action": act,
                "human_review": True,
                "sop_id": sid,
                "executed_tools": ["flag_for_human_review"],
                "searched_sops": [],
                "queue": queue,
                "steps": 0,
                "tokens_used": 0,
                "cost_usd": 0.0,
            }

        total_cost = round(total_cost + float(decision_rec.get("cost_usd", 0.0)), 8)
        if decision_rec.get("human_review"):
            flagged_count += 1
        with decisions_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(decision_rec, ensure_ascii=False) + "\n")

    print(
        f"Processed {len(letter_files)} letter(s) [mode={mode}, agent={agent_cfg.name}, "
        f"flagged={flagged_count}, total_cost_usd=${total_cost:.6f}]"
    )
    return 0
