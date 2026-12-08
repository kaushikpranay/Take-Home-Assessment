# Mini-Forge — PHI-Safe Payer Denial Triage

Mini-Forge is an unattended batch payer-denial triage system that processes healthcare denial letters against an approved SOP library while keeping raw PHI isolated from LLM calls.

## Setup on Localhost

1. **Create and activate a virtual environment (Python 3.9 or newer; developed on 3.12, test suite also run on 3.9):**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # Linux/macOS:
   # source .venv/bin/activate
   ```
2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
3. **Configure environment:**
   ```bash
   cp .env.example .env
   ```
   Keep `LLM_MODE=mock` for deterministic offline execution. For live mode set `LLM_MODE=live` plus `AWS_REGION`, `BEDROCK_MODEL_ID` (a model id or inference profile you have access to; there is no default) and AWS credentials in `.env`. Live mode exits with an explicit error if the model id or region is missing.
4. **Run the batch triage pipeline:**
   ```bash
   python run.py --input documents/
   ```
5. **Run evaluation and PHI leak scan:**
   ```bash
   python eval.py
   ```

## Architecture

```mermaid
flowchart LR
    A[documents/*.txt] --> B[Tokenizer + Garble Check]
    B -->|fail closed| H[flag_for_human_review]
    B -->|tokenized text| C[Agent Loop]
    B <--> V[(SQLite PHI Vault)]
    C <--> G[Model Gateway]
    G <--> P[Mock or Bedrock Provider]
    C --> PE{Policy Engine\ndefault: deny}
    PE -->|allow| TE[Tool Executor\nScoped De-tokenization]
    TE --> S[SOP Index\nstatus: approved only]
    TE --> O[outbox/*.json]
    PE -->|deny| AL[logs/audit.jsonl]
    G --> MR[logs/model_requests.jsonl]
    C --> DL[logs/decisions.jsonl]
```

- **Batch runner (`run.py` / `src/mini_forge/runner.py`)**: Unattended `.txt` processor; isolates per-letter failures and resets run outputs idempotently.
- **Tokenizer & Vault (`tokenizer.py`, `vault.py`)**: Replaces PHI (`patient_name`, `date_of_birth`, `member_id`, `claim_number`, `date_of_service`) across headers, in-sentence mentions, and format variants before any model call.
- **Injection guard (`injection_guard.py`)**: Generic, config-driven detector (override language, text addressed to a machine, role/template markers, mentions of any tool name from `policies.yaml`/`agents.yaml`). It raises the `injection_suspected` audit event and keeps instruction-like clauses out of the offline mock's SOP query. It is not the security boundary: letter text is always untrusted data, and every tool call still passes the deny-by-default policy.
- **SOP Index (`sop_index.py`)**: BM25 + bigram retriever indexing **only** SOPs with front-matter `status: approved`.
- **Model Gateway (`gateway.py`, `providers.py`)**: Sole choke point for LLM calls; enforces per-run limits (`max_steps`, `max_tokens_per_run`, `max_cost_usd_per_run`) and pre-call vault leak scans.
- **Policy & Scoped Tools (`policy.py`, `tools.py`)**: Two-layer deny-by-default check (`agents.yaml` + `policies.yaml`) using code-parsed context (`billed_amount`, CARC cross-check) and field-scoped de-tokenization.

## How PHI Stays Away from the Model

1. **Pre-model tokenization**: All 5 PHI fields and their layout/date/name variants are swapped for random, non-derived `[FIELD_TYPE_hex]` tokens stored per `correlation_id` in SQLite (`vault/phi_vault.db`).
2. **Fail-closed gating**: Missing `patient_name`, garbled/unreadable text, unparseable billed amounts, or residual PHI (`SSN`, birth-context dates, patient or unattributed phone/email/street address) abort before any model call and flag the letter for human review. The payer's own contact details (letterhead, toll-free numbers, "Provider Services"/fax lines, role mailboxes such as `claims@...`) are not PHI and do not trigger this.
   Patient-name **parts** (surname, first name, hyphen components) are tokenized wherever they occur, accent- and case-insensitively; a part that is also an ordinary word (header label or approved-SOP vocabulary) is only tokenized when anchored to an honorific or label ("Ms. Rose").
3. **Gateway defence-in-depth scan**: Immediately before every provider call, `ModelGateway` checks the serialized payload against all vault values (and variants) for that `correlation_id`; any match triggers `gateway_block` with 0 provider calls.
4. **Scoped de-tokenization**: Only `ToolExecutor`, after an `allow` policy decision, resolves the exact fields permitted by `policies.yaml` (`date_of_birth` is never released by any tool; foreign/spoofed tokens never resolve).
5. **Log hygiene**: `logs/audit.jsonl` records only event metadata and released field names—never raw PHI values or letter text.

## Policy and Audit Design

- **Catalogue enforcement**: `run.py` refuses any agent not listed in `config/agents.yaml`.
- **Deny-by-default**: `config/policies.yaml` enforces `default: deny`, explicit denies on `submit_to_payer` and `write_off`, and `draft_appeal` gated on `category: medical_necessity` and `billed_amount_max: 5000` (using code-parsed billed amount and CARC cross-check).
- **Audit trail**: Every step emits a JSON-line in `logs/audit.jsonl` tied together by `correlation_id` (`tokenize`, `injection_suspected`/`fail_closed`, `model_call`, `policy_decision`, `tool_call`, `output`, `limit_exceeded`).

## Evaluation Results

Measured by `python eval.py` on the 12 letters in `documents/` (`LLM_MODE=mock`), output verbatim:

```text
Category accuracy: 12/12 (100.0%)
Action accuracy: 12/12 (100.0%)
Human-review accuracy: 12/12 (100.0%)
Policy denials: 0
Total cost (USD): $0.000000
PHI leak count: 0
```

The leak scan now also searches for patient-name parts (not only full values) and prints `(of which patient-name-part leaks: N)`.

## Tests

- `tests/edge/`: 30 frozen edge cases (E01-E30) + gates G1-G3. One fixture line in E28 was fixed by the repository owner (see `docs/TEST_AMENDMENTS.md`).
- `tests/edge_v2/`: 16 frozen edge cases (V01-V16) + gate G4 covering name-part leaks, payer-vs-patient contact details, injection wording independence, the Bedrock request format (fake client), live-config fail-fast, verifier and report honesty, and a 60-letter generated held-out set (plus the 11 originals as baselines).
- `python scripts/verify_frozen.py` checks hashes, file sets and git baselines for every frozen suite (registry: `docs/FREEZE_REGISTRY.txt`); it reports SKIPPED checks instead of claiming a pass.
- `python scripts/run_all_checks.py` then `python scripts/make_report.py` produce `reports/FINAL_REPORT.md` from measured outputs only; the report generator refuses stale or dirty input.

## Live run

Live run: NOT YET EXECUTED

To run it for real (PowerShell, after `pip install -r requirements.txt`):

```powershell
Copy-Item .env.example .env        # then set LLM_MODE=live, AWS_REGION, BEDROCK_MODEL_ID and AWS credentials
python scripts/check_live.py --with-tools   # one tiny call, no PHI; prints model, region, tokens, est. cost, and a fix hint on failure
python run.py --input documents/ --mode live
python eval.py
```

Put the model's real per-token price in `config/pricing.yaml` first (unknown models use a conservative default). Repeat `run.py` + `eval.py` three times and record the numbers, the model id and the date here; live results can differ from the mock results.

No AWS credentials were available when this was built. Live mode (`BedrockConverseProvider`) is covered by tests that drive it with a fake client (request format, alternation, PHI-free payloads, limits, retries) but has not run against the real service. Replace this section with the model id, date and measured `eval.py` output after a real run.

## Mock-Mode Statement

All reported accuracy, policy, and leak-scan numbers in this repository were produced in **mock mode** (`LLM_MODE=mock`) using `MockDenialProvider` routed through the exact same `ModelGateway`, `PolicyEngine`, `ToolExecutor`, and `AuditLogger` pipeline as live mode (no AWS Bedrock credentials were configured in this environment).

## Decisions and Trade-Offs

See [docs/DECISIONS.md](docs/DECISIONS.md) for the full record of architectural decisions, alternatives considered, and trade-offs.

## Known Limitations

- Pure-Python BM25 SOP retrieval relies on lexical/bigram overlap rather than dense semantic embeddings.
- Live AWS Bedrock mode (`BedrockConverseProvider`) is implemented via the `boto3` Converse API and tested with a fake client only (see "Live run").
- The injection guard and the payer-vs-patient contact rules are heuristics; unknown context is protected (fail closed), which can over-flag a letter that has an unusual contact line.
- The vault is a plain SQLite file; encryption at rest is not implemented.
- Unlabelled free-text patient names occurring solely in prose without headers or birth-context indicators are not guaranteed to be captured unless matched by residual detectors.

## AI Usage

- **Tools used**: Antigravity AI coding assistant for architecture design, frozen edge-test suite authoring, Mini-Forge module implementation, evaluation/leak-scan tooling, and documentation.
- **Key prompts (condensed)**:
  1. Design a PHI-safe payer denial triage pipeline per brief & data pack with SQLite token vault, fail-closed checks, deny-by-default policy engine, and approved-only SOP search.
  2. Build and freeze 30 edge-case tests + 3 gates derived programmatically from real data, then loop on `src/` until all 30/30 + 3/3 pass with 8/8 mutation checks caught.
  3. Generate script-verified evaluation and final report from `reports/results.json`.
- **What the AI got wrong & how it was fixed**: See [docs/AI_USAGE_LOG.md](docs/AI_USAGE_LOG.md) and [docs/ITERATION_LOG.md](docs/ITERATION_LOG.md).
- `Total hours: <HUMAN TO FILL>`
- `Screen recording: <HUMAN TO ADD>`
