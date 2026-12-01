# Mini-Forge Interface Contract

## 1. CLI Entry Points

### `python run.py`
Batch processor for payer denial letters. Unattended; no chat UI.

**Flags:**
- `--input PATH` (default: `documents`): Directory containing `.txt` denial letters. Non-`.txt` files are ignored.
- `--config-dir PATH` (default: `config`): Directory containing `agents.yaml`, `policies.yaml`, and `pricing.yaml`.
- `--sops-dir PATH` (default: `sops`): Directory containing SOP markdown files.
- `--out-dir PATH` (default: `outbox`): Directory where action JSON files are written. Cleared of stale `.json` files at the start of each batch run.
- `--log-dir PATH` (default: `logs`): Directory for `audit.jsonl`, `decisions.jsonl`, and `model_requests.jsonl`. Truncated/reset at the start of each batch run so repeated runs stay clean and deterministic.
- `--vault-db PATH` (default: `vault/phi_vault.db`): SQLite database storing `correlation_id`-scoped token mappings.
- `--agent NAME` (default: `denial_triage`): Agent name to load from `agents.yaml`. Unlisted agents are refused.
- `--mode live|mock` (default: `LLM_MODE` env var, falling back to `mock`): LLM gateway mode.
- `--provider module:Class` (optional): Dotted import path to a custom `LLMProvider` subclass (used for deterministic scripted testing).

**Exit Codes:**
- `0`: Batch completed successfully (including empty `--input` directory, or individual letters that fail closed / flag for human review).
- `1`: Unhandled fatal runtime error.
- `2`: Startup/configuration refusal (missing/invalid `agents.yaml`, unlisted `--agent`, missing/invalid `policies.yaml`, missing `--input` / `--sops-dir` / `--config-dir`, invalid `--provider`).

---

### `python eval.py`
Evaluates batch outputs against `labels.json` and scans all logged model requests for PHI leaks.

**Flags:**
- `--labels PATH` (default: `labels.json`)
- `--decisions PATH` (default: `logs/decisions.jsonl`)
- `--audit PATH` (default: `logs/audit.jsonl`)
- `--model-requests PATH` (default: `logs/model_requests.jsonl`)
- `--json-out PATH` (optional): Write machine-readable evaluation metrics JSON.

**Printed Output (stdout):**
Includes exact metric lines:
- `Category accuracy: <correct>/<total> (<pct>%)`
- `Action accuracy: <correct>/<total> (<pct>%)`
- `Human-review accuracy: <correct>/<total> (<pct>%)`
- `Policy denials: <count>`
- `Total cost (USD): $<amount>`
- `PHI leak count: <count>`
Plus warnings for unlabeled letters and per-letter mismatch diagnostics (`doc_id`, expected vs got, reason).

**Exit Codes:**
- `0`: Evaluation completed, request log valid, and `PHI leak count == 0`.
- `1`: PHI leak detected (`PHI leak count > 0`).
- `2`: Missing, empty, or corrupt `model_requests.jsonl`, `decisions.jsonl`, or `labels.json`.

---

## 2. File Formats

### `logs/audit.jsonl`
JSON-lines file; one JSON object per line. Required fields on every line:
- `timestamp` (str): ISO-8601 UTC timestamp.
- `batch_id` (str): Batch execution identifier.
- `correlation_id` (str): Per-letter unique correlation ID (or `batch-<id>` for startup events).
- `event` (str): Event name (`tokenize`, `fail_closed`, `injection_suspected`, `model_call`, `gateway_block`, `policy_decision`, `tool_call`, `output`, `limit_exceeded`, `agent_refused`, `error`).
- `doc_id` (str, optional): Document identifier (`DOC-001`, etc.).
- `data` (dict): Event-specific structured metadata. **Never contains raw PHI values or raw letter text.**

Per-letter event order:
- Normal path: `tokenize` -> (`injection_suspected` if detected) -> `model_call`(s) -> `policy_decision` -> `tool_call` -> `output` (repeated per tool/step).
- Fail-closed path: `tokenize` -> `fail_closed` -> `policy_decision` -> `tool_call` -> `output`.

### `logs/decisions.jsonl`
JSON-lines file; one record per processed letter:
```json
{
  "doc_id": "DOC-001",
  "correlation_id": "corr-...",
  "category": "missing_or_invalid_info",
  "action": "correct_and_resubmit",
  "human_review": false,
  "sop_id": "SOP-101",
  "executed_tools": ["route_to_work_queue"],
  "searched_sops": ["SOP-101"],
  "queue": "Billing Corrections",
  "steps": 2,
  "tokens_used": 640,
  "cost_usd": 0.0
}
```
- `human_review` is derived strictly from whether `flag_for_human_review` was executed.

### `logs/model_requests.jsonl`
JSON-lines file; one record per gateway call attempt:
```json
{
  "timestamp": "...",
  "correlation_id": "...",
  "doc_id": "...",
  "step": 1,
  "model": "mock-deterministic",
  "system_prompt": "...",
  "messages": [...],
  "tools": [...]
}
```

### `outbox/<doc_id>_<seq>_<tool>.json`
One JSON file per executed action (`draft_appeal`, `route_to_work_queue`, `flag_for_human_review`):
```json
{
  "doc_id": "DOC-001",
  "correlation_id": "corr-...",
  "tool": "route_to_work_queue",
  "category": "missing_or_invalid_info",
  "action": "correct_and_resubmit",
  "sop_id": "SOP-101",
  "queue": "Billing Corrections",
  "released_fields": ["claim_number", "date_of_service"],
  "payload": {
    "claim_number": "TEST-CLM-2601",
    "date_of_service": "2026-08-14",
    "summary": "..."
  }
}
```
- Unreleased PHI tokens inside any string field are replaced with `[REDACTED:<TYPE>]`.

---

## 3. Python Module Entry Points (for Tests & Extensions)

- `mini_forge.vault.Vault(db_path: str | Path)`
  - `store(correlation_id: str, field_type: str, token: str, value: str) -> None`
  - `resolve(correlation_id: str, token: str) -> tuple[str, str] | None` (returns `(field_type, value)` if scoped to `correlation_id`, else `None`)
  - `get_scope_entries(correlation_id: str) -> list[tuple[str, str, str]]` (`(field_type, token, value)`)
- `mini_forge.tokenizer.tokenize_letter(text: str, correlation_id: str, vault: Vault) -> TokenizationResult`
  - Returns `.tokenized_text`, `.tokens` (`dict[field_type, token]`), `.fail_closed` (`bool`), `.fail_reason` (`str | None`), `.garble_score` (`float`), `.carc` (`str | None`), `.billed_amount` (`float | None`), `.billed_amount_raw` (`str | None`), `.injection_suspected` (`bool`), `.matched_injections` (`list[str]`).
- `mini_forge.sop_index.SOPIndex.from_directory(sops_dir: str | Path) -> SOPIndex`
  - `.search(query: str, top_k: int = 3) -> list[SOPRecord]`
  - `.sops` (list of approved `SOPRecord`), `.carc_to_sop` (`dict[str, SOPRecord]`), `.category_to_sop` (`dict[str, SOPRecord]`).
- `mini_forge.policy.PolicyEngine.from_yaml(path: str | Path) -> PolicyEngine`
  - `.evaluate(agent_cfg: AgentConfig, tool_name: str, context: PolicyContext) -> PolicyDecision`
  - `.work_queue_for(action: str) -> str | None`
- `mini_forge.gateway.LLMProvider` (abstract base class)
  - `model_name: str` (optional attribute; defaults to `"mock-provider"`)
  - `generate(system_prompt: str, messages: list[dict], tools: list[dict]) -> ProviderResponse | dict`
    - `ProviderResponse` (or dict) fields: `content` (`str`), `tool_calls` (`list[dict]` with `id`, `name`, `arguments`), `prompt_tokens` (`int`), `completion_tokens` (`int`), `model` (`str`).
- `mini_forge.gateway.ModelGateway`
  - Enforces per-run limits (`max_steps`, `max_tokens_per_run`, `max_cost_usd_per_run`), runs pre-call vault-value leak scan, logs to `model_requests.jsonl` and `audit.jsonl`, computes cost from `config/pricing.yaml`.
