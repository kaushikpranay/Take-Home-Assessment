# Architectural & Design Decisions

Each non-obvious decision in Mini-Forge is recorded here with alternatives considered, rationale, and trade-offs.

---

## D1: Random, Scoped, Non-Derived PHI Tokens
- **Decision**: Generate opaque tokens formatted `[<FIELD_TYPE>_<8-hex-random>]` using `secrets.token_hex(4)`. Store mappings in SQLite (`phi_vault.db`) keyed by `(correlation_id, token)`. Within a single letter (`correlation_id`), identical `(field_type, canonical_value)` pairs reuse the same token; different letters and different runs always get distinct random tokens.
- **Alternatives**: Deterministic HMAC/SHA-256 hash of PHI value; sequential numbering (`[PATIENT_1]`).
- **Why**: Hashing low-entropy PHI (like dates of birth or 4-digit claim numbers) is vulnerable to dictionary/brute-force reversal if a token leaks. Random tokens carry zero mutual information with the PHI value, while per-letter reuse preserves coreference (e.g., DOC-012 in-sentence mentions match header tokens).
- **Trade-off**: Requires storing the token table in SQLite per run rather than computing tokens statelessly.

## D2: Multi-Layer PHI Detection & Normalization
- **Decision**: Four-layer detection before any model call:
  1. Tolerant header field extraction (`Patient`, `Patient name`, `Member name`, `DOB`, `Date of birth`, `Member ID`, `Member #`, `Subscriber ID`, `Claim number`, `Claim #`, `DOS`, `Date of service`, case-insensitive, whitespace/line-wrap tolerant).
  2. Body propagation of every captured value across variants: case-insensitive, collapsed whitespace/line-breaks, `Last, First` <-> `First Last` name inversions (including suffixes like `Jr.` and apostrophes/hyphens), and date format normalization (`YYYY-MM-DD`, `MM/DD/YYYY`, `DD/MM/YYYY`, `DD-Mon-YYYY`, `Month D, YYYY`).
  3. Undeclared residual PHI detectors (SSN `\d{3}-\d{2}-\d{4}`, phone numbers, email addresses, birth-context dates like `born <date>` or `DOB <date>`).
  4. Residual scan of tokenized text for any captured PHI token/substring or undeclared PHI pattern.
- **Alternatives**: Header-only regex replacement; NER-only model (e.g., Presidio/spaCy).
- **Why**: Header-only misses DOC-012's in-sentence name + DOB and body format variants; pure NER risks false positives on non-PHI dates (DOC-003 receipt date `2026-07-21`, DOC-007 coverage end date `2026-08-31`) or misses structured healthcare IDs. Combining tolerant header capture + variant propagation + targeted residual detectors gives high recall without over-redacting workflow dates.
- **Trade-off**: A completely unlabelled patient name in prose with no header and no birth context could trigger residual checks only if caught by context patterns; missing `patient_name` header fails closed by design.

## D3: Fail-Closed Garble & Residual PHI Policy
- **Decision**: Compute a deterministic `garble_score` on letter body/headers from: (a) ratio of non-alphanumeric/symbol characters (`#`, `@`, `%`, `*`, `~`, etc.) to text length, (b) placeholder runs (`###`, `...`, `[unreadable]`, `[illegible]`), (c) leetspeak/digit-inside-word substitutions (e.g., `r3as0n`, `c0d3`, `w%s`, `d3n`), and (d) unparseable billed amount (`$###` or missing when garble indicators exist). Fail closed whenever:
  - `patient_name` is missing/empty,
  - any residual PHI pattern (SSN, phone, email, unredacted birth-context date, or leftover captured value) remains after tokenization, or
  - `garble_score >= 0.15` or explicit unreadable marker (`[page scan unreadable]` / placeholder `###` in billed amount).
- **Alternatives**: Send garbled letters to the LLM and rely on prompt instructions (SOP-199) to flag them.
- **Why**: Corrupted OCR/scan text can break PHI boundaries (e.g., partially mangled name or DOB), so "PHI may remain" -> must fail closed with 0 model calls and route to `flag_for_human_review`.
- **Trade-off**: Threshold (`0.15`) is tuned so normal punctuation/dollar signs/dates in clean letters score `< 0.03`, while corrupted OCR/leetspeak like DOC-011 scores well above `0.15`.

## D4: Run and Step Definitions & Budget Enforcement
- **Decision**: One "run" = processing one denial letter; one "step" = one model call through `ModelGateway`. Before every provider call, `ModelGateway` checks `steps < max_steps`, pre-call estimated tokens + `tokens_used <= max_tokens_per_run`, and pre-call estimated cost + `cost_usd <= max_cost_usd_per_run`. Post-call, actual usage is added and re-checked.
- **Alternatives**: Batch-level token/cost budget across all 12 letters.
- **Why**: `agents.yaml` specifies `max_steps: 8`, `max_tokens_per_run: 20000`, `max_cost_usd_per_run: 0.05` for `denial_triage`, whose description says "Reads one payer denial letter...". Per-letter scoping prevents earlier letters from starving later letters in a batch.
- **Trade-off**: Batch total cost is the sum across letters rather than capped at `$0.05` for the entire batch.

## D5: Trusted Policy Context Built in Code
- **Decision**: `billed_amount` and CARC code are parsed deterministically from the raw letter in code and stored in `PolicyContext`. The policy engine ignores any `billed_amount` argument passed by the model and cross-checks model-supplied `category` against the letter's CARC (mapped dynamically from `(CARC n)` in approved SOP titles). Unknown `when` keys or missing required context fields cause immediate `deny`.
- **Alternatives**: Trust tool arguments emitted by the LLM.
- **Why**: A prompt injection or hallucinating model could pass `billed_amount: 100` on a `$12,800` claim or misstate the category to bypass `draft_appeal`'s `$5,000` ceiling.
- **Trade-off**: Requires the policy evaluator to recognize supported `when` keys explicitly (fail-closed on unknown keys).

## D6: Approved-Only SOP Index with Slug/Action Metadata
- **Decision**: Parse YAML front matter strictly (`--- ... ---` at start of file). Index an SOP iff `status` (case-insensitive, stripped) equals `"approved"`. Derive `category` from the SOP filename slug (`SOP-103_timely_filing.md` -> `timely_filing`), `action` from the `Action:` line, and CARC codes from `(CARC <num>)` in the H1 title. Use pure-Python BM25 + bigram overlap for retrieval (zero external vector DB dependencies).
- **Alternatives**: Embedding model API calls; hardcoded category/action dict.
- **Why**: Pure-Python BM25 runs offline, deterministically, and has zero external API/PHI surface. Deriving category/action/CARC from the SOP files themselves ensures config/SOP edits dynamically change behavior without code edits.
- **Trade-off**: Synonym phrasing completely absent from SOP text may score lower than dense embeddings, mitigated by indexing SOP titles, descriptions, and action lines with BM25 + token normalization.

## D7: Two-Layer Policy & Scoped De-Tokenization
- **Decision**: Every tool call must pass both: (1) membership in `agent_cfg.allowed_tools`, and (2) an `allow` rule in `policies.yaml` (`default: deny`). De-tokenization happens exclusively inside `ToolExecutor` after an `allow` verdict, resolving only tokens belonging to the current `correlation_id` whose `field_type` is in the rule's `detokenize` list. Non-allowed tokens or foreign/unknown tokens render as `[REDACTED:<TYPE>]`.
- **Alternatives**: Post-process LLM output text or allow tools to query the vault directly.
- **Why**: Centralizing vault access inside `ToolExecutor` guarantees a denied tool never touches the vault, and spoofed tokens from other letters never resolve.
- **Trade-off**: Tools cannot inspect `date_of_birth` or other redacted fields even for logging.

## D8: Mock Provider Parity & Choke-Point Gateway
- **Decision**: Only `src/mini_forge/gateway.py` (and its live Bedrock adapter inside it) imports provider SDKs (`boto3`). Both `live` and `mock` modes execute through `ModelGateway` and the exact same agent tool-calling loop. `MockDenialProvider` inspects only the tokenized letter text (from the user prompt) and `search_sop` tool results returned during the loop—never raw PHI, labels, or doc IDs.
- **Alternatives**: Bypassing the gateway or tool loop in mock mode.
- **Why**: Ensures mock tests exercise the full tokenization, gateway scan, tool calling, policy checking, and audit pipeline identically to live mode.
- **Trade-off**: Mock provider uses deterministic keyword/CARC-to-SOP reasoning over `search_sop` results rather than neural weights.

## D9: Clean Output/Log Reset per Batch Run
- **Decision**: At the start of a batch run (`run.py`), stale `.json` files in `outbox/` and previous `logs/audit.jsonl`, `logs/decisions.jsonl`, `logs/model_requests.jsonl` are cleared before writing new entries. The SQLite vault keeps historical `correlation_id`-scoped rows (each run generates fresh random `correlation_id`s).
- **Alternatives**: Append across runs.
- **Why**: Prevents duplicate/stale outbox files and ensures repeated runs of `run.py` + `eval.py` reflect the exact latest run cleanly.
- **Trade-off**: Previous run's logs must be archived externally if historical comparison is needed.
