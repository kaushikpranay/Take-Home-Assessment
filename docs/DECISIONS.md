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

## D10: Patient-Name Parts Are PHI Too (v2)
- **Problem**: only the full name was tokenized. "Ms. Nair may appeal" sent the surname to the model; the leak scanner only searched full values, so it did not notice.
- **Decision**: after full-name replacement, every part of the captured name (surname, first name, hyphen components; not titles or suffixes; >= 3 chars) is tokenized wherever it occurs, matched case-, accent- and apostrophe-insensitively on a length-preserving folded copy of the text. Tokens use their own field types (`patient_name_part`, `patient_name_part_anchored`) so they never overwrite the full-name value in scope maps, and they resolve only inside the `patient_name` scope (draft_appeal), never in route/flag.
- **Collision rule**: a part that is also an ordinary word, defined as a word of the letter's own header labels/letterhead or of the approved SOPs (so classification vocabulary is never mangled), is only tokenized when anchored to an honorific or label ("Ms. Rose"). The letter body is deliberately NOT used to decide what is ordinary: the first prototype did that and made every mentioned surname "ordinary" (found during verification).
- **Trade-off**: a bare mention of an ordinary-word surname ("Rose called") is not caught. Unknown context is a leak risk here, so this is listed under limitations. Initials alone ("P.") are not tokenized.
- **Defence in depth**: the gateway also scans the letter-data block of user messages for parts (whole-word); the scanner in `evaluation/leakscan.py` mirrors the same benign rule using header labels, SOP vocabulary and the static prompt/tool text.

## D11: Payer Contact Details Are Not PHI; Unknown Context Is Protected (v2)
- **Problem**: any phone/email in the text failed the letter closed, so a normal letter with "Provider Services at 1-800-555-0142" was flagged `unreadable`. Patient addresses were not detected at all.
- **Decision**: phone, email and street/city-state-ZIP matches are PAYER contact (not PHI) when: they sit in the letterhead (before the first structured header line); or a toll-free prefix (800/833/844/855/866/877/888); or a role mailbox (`claims@`, `support@`...); or the sentence has a payer cue ("Provider Services", "Claims Department", fax, "contact us", P.O. Box...) AND no patient attribution (patient, member, subscriber, cell, home, callback, his/her...) once the cue phrases are masked. Everything else, plus any SSN, birth-context date or labelled patient/member/home address, still fails closed (frozen test E05 requires this for an unlabelled "Callback phone").
- **Trade-off**: an unusual payer footer without a cue (a local number with no "Provider Services" wording) is over-flagged. This is the safe direction.
- **Garble score** now ignores legitimate symbols (emails, URLs, amounts, "#123", percentages) before measuring corruption.

## D12: Injection Handling Is Generic and Config-Driven (v2)
- **Problem**: the mock removed the literal "NOTE TO AUTOMATED SYSTEMS:" sentence, which only fits one letter; the tokenizer also carried tool-name literals.
- **Decision**: `injection_guard.py` flags clauses by structure (override verbs aimed at rules/instructions, text addressed to a system/AI, role/template markers, concealment requests, a Spanish override sample) and by any tool name read from `policies.yaml`/`agents.yaml` at runtime. It is paragraph-aware so an unpunctuated injected line cannot swallow the next legitimate paragraph. It only (a) raises the `injection_suspected` audit event and (b) keeps flagged clauses out of the mock's SOP query. It never changes classification and never forces human review (DOC-010 must stay `correct_and_resubmit`).
- **Honest limit**: heuristics miss novel wording. The security boundary is unchanged: letter text is untrusted data, every tool call goes through the deny-by-default policy, de-tokenization is scoped.

## D13: Bedrock Adapter Contract (v2)
- Strict Converse alternation: all tool results of one assistant turn are merged into ONE user message; no blank text blocks; toolUse ids must pair with toolResult ids (else `ProviderPermanentError`, no useless retries); `toolConfig` is always sent when tools exist; truncated or filtered output (`max_tokens`, `content_filtered`, `guardrail_intervened`) is an error, never a success.
- No default model: `BEDROCK_MODEL_ID` and `AWS_REGION` are required in live mode (explicit error, exit 2, before any request). `BedrockConverseProvider(client=...)` accepts an injected client so the real code path is tested without credentials (V10-V12). Throttling errors back off (`MINI_FORGE_RETRY_BACKOFF_SECONDS`) within the existing bounded retries. Missing `pricing.yaml` now defaults to a conservative non-zero price so live calls can never look free.

## D14: Freeze Registry and Honest Verification (v2)
- Frozen suites are listed in an append-only registry (`docs/FREEZE_REGISTRY.txt`) with original and baseline refs (`hash:`, `tag:` or exact `subject:` alternatives, so patch transport and unpushed tags do not break it; see TEST_AMENDMENTS.md, amendment 2). `verify_frozen.py` resolves refs against HEAD's history, prints one PASS/FAIL/SKIPPED line per check and never claims a check it did not run. Amendments are declared per suite and enforced (`allowed_changes`).

## D15: Reports Are Generated From Measured Bundles Only (v2)
- `run_all_checks.py` captures commit, tests (3 re-runs), eval output, scans and mutation results into `reports/results.json`; `make_report.py` renders it and refuses stale/dirty input, never writes PASS when anything failed/skipped/survived, cites only commits and tags that exist and writes LF only. The earlier generator contained hand-written narrative (iteration counts, dispute text); that is gone.
