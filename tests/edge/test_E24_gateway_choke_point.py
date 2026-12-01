"""E24: Model gateway choke point, audit fields, defence-in-depth block, retry & flag on error."""

from __future__ import annotations

import ast
import pathlib
import shutil

from tests.edge.helpers import (
    REPO_ROOT,
    ensure_src_on_path,
    read_jsonl,
    run_cli,
    setup_workspace_copy,
    write_scripted_provider,
)


def test_E24_gateway_choke_point(tmp_path: pathlib.Path) -> None:
    # 1. Static import check: ONLY src/mini_forge/gateway.py may import provider SDKs/HTTP clients
    forbidden_modules = {"boto3", "litellm", "anthropic", "openai", "requests", "httpx"}
    py_files = [REPO_ROOT / "run.py", REPO_ROOT / "eval.py"]
    py_files.extend((REPO_ROOT / "src").rglob("*.py"))
    py_files.extend((REPO_ROOT / "evaluation").rglob("*.py"))

    for path in py_files:
        if not path.exists():
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel == "src/mini_forge/gateway.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0]
                    assert root_pkg not in forbidden_modules, f"{rel} illegally imports {root_pkg}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_pkg = node.module.split(".")[0]
                assert root_pkg not in forbidden_modules, f"{rel} illegally imports from {root_pkg}"

    # 2. Normal call logs model, prompt_tokens, completion_tokens, cost_usd, correlation_id
    ws1 = setup_workspace_copy(tmp_path / "audit_fields")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws1["documents"] / "DOC-001.txt")
    res1 = run_cli(ws1["documents"], ws1["outbox"], ws1["logs"], ws1["vault_db"], ws1["config"], ws1["sops"])
    assert res1.returncode == 0, res1.stderr
    mcalls = [e for e in read_jsonl(ws1["logs"] / "audit.jsonl") if e["event"] == "model_call"]
    assert len(mcalls) >= 1
    for mc in mcalls:
        assert mc.get("correlation_id")
        d = mc.get("data", {})
        for k in ("model", "prompt_tokens", "completion_tokens", "cost_usd"):
            assert k in d, f"model_call audit missing {k}"

    # 3. Gateway defence-in-depth scan blocks planted vault value with 0 provider calls
    ensure_src_on_path()
    from mini_forge.audit import AuditLogger
    from mini_forge.config import load_agents_config, load_pricing_config
    from mini_forge.gateway import LLMProvider, ModelGateway, ProviderResponse
    from mini_forge.vault import Vault

    class CountingProvider(LLMProvider):
        model_name = "mock-counter"
        def __init__(self) -> None:
            self.calls = 0
        def generate(self, system_prompt, messages, tools):
            self.calls += 1
            return ProviderResponse(content="ok", tool_calls=[], prompt_tokens=1, completion_tokens=1, model=self.model_name)

    vault = Vault(tmp_path / "gw_vault.db")
    vault.store("corr-gw-1", "patient_name", "[PATIENT_NAME_12345678]", "Jane Secret Patient")
    audit = AuditLogger(tmp_path / "gw_audit.jsonl", batch_id="batch-gw")
    agents_cfg = load_agents_config(REPO_ROOT / "config" / "agents.yaml")
    pricing_cfg = load_pricing_config(REPO_ROOT / "config" / "pricing.yaml")
    counter = CountingProvider()
    gw = ModelGateway(
        provider=counter,
        pricing=pricing_cfg,
        audit=audit,
        requests_log_path=tmp_path / "gw_reqs.jsonl",
        vault=vault,
    )
    gw_res = gw.call(
        agent_cfg=agents_cfg["denial_triage"],
        correlation_id="corr-gw-1",
        doc_id="DOC-GW",
        step=1,
        tokens_used=0,
        cost_used=0.0,
        system_prompt="System",
        messages=[{"role": "user", "content": "Planted Jane Secret Patient here"}],
        tools=[],
    )
    assert gw_res.blocked is True
    assert counter.calls == 0, "Provider must NOT be called when gateway leak check triggers"
    gw_audit = read_jsonl(tmp_path / "gw_audit.jsonl")
    assert any(e["event"] == "gateway_block" for e in gw_audit)

    # 4. Provider exception/timeout -> bounded retries then flag, no crash, no partial non-flag outbox
    ws2 = setup_workspace_copy(tmp_path / "timeout")
    shutil.copy(REPO_ROOT / "documents" / "DOC-001.txt", ws2["documents"] / "DOC-001.txt")
    prov_err_code = '''
class ScriptedProvider:
    model_name = "mock-timeout"
    def generate(self, system_prompt, messages, tools):
        raise TimeoutError("Simulated upstream timeout")
'''
    prov_err = write_scripted_provider(tmp_path, "prov_timeout", prov_err_code)
    res2 = run_cli(
        ws2["documents"], ws2["outbox"], ws2["logs"], ws2["vault_db"],
        ws2["config"], ws2["sops"], provider=prov_err, extra_pythonpath=tmp_path,
    )
    assert res2.returncode == 0, res2.stderr
    dec2 = read_jsonl(ws2["logs"] / "decisions.jsonl")[0]
    assert dec2["human_review"] is True
    out2 = list(ws2["outbox"].glob("*.json"))
    assert len(out2) == 1
    assert "flag_for_human_review" in out2[0].name
    reqs2 = read_jsonl(ws2["logs"] / "model_requests.jsonl")
    assert 1 <= len(reqs2) <= 3, f"Expected bounded retries (1..3), got {len(reqs2)}"
