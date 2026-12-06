# Iteration Log

Tracks every test-loop iteration after the `edge-frozen` baseline.

## Iteration 1
- **Failing IDs**: `E22`, `E23`, `E27`, `E28`, `E29` (28/33 passed: 25/30 edge + 3/3 gates)
- **Root causes & Fixes**:
  - `E22`: User prompt wrapper in `src/mini_forge/agent.py` did not include the `CARC` label hint alongside `Claim adjustment reason code: 197`, causing the scripted provider's `"CARC" in user_msg` check on the second letter to fall into the infinite-loop branch. Updated `src/mini_forge/agent.py` user prompt wrapper to reference `Claim Adjustment Reason Code / CARC`.
  - `E23`: `PricingConfig.compute_cost()` in `src/mini_forge/config.py` fell back to live `default` pricing (`$3/$15` per 1M) for unconfigured `mock-*` model names, causing `"mock-heavy-tokens"` to hit the `$0.05` cost limit on step 1 before reaching the `20,000` token limit on step 2. Updated `PricingConfig.compute_cost()` so unconfigured `mock*` models inherit `models.mock` (`$0.0`) unless explicitly configured in `pricing.yaml`.
  - `E27` & `E29`: Docstring in `src/mini_forge/providers.py` mentioned `labels.json` and comment in `src/mini_forge/tokenizer.py` mentioned a doc ID literal, tripping the static hard-coding/label-reference scan. Removed those strings from comments/docstrings.
  - `E28`: Frozen test fixture setup in `tests/edge/test_E28_runner_robustness.py` calls `.encode("latin-1")` on `DOC-001.txt` text containing U+2013 (`–`), raising `UnicodeEncodeError` before `run.py` runs. Recorded in `docs/TEST_DISPUTES.md` per Rule 6 without modifying the frozen test.
- **Files changed**: `src/mini_forge/agent.py`, `src/mini_forge/config.py`, `src/mini_forge/providers.py`, `src/mini_forge/tokenizer.py`, `docs/TEST_DISPUTES.md`.

## Iteration 2
- **Result**: `32/33` passed (`29/30` edge tests + `3/3` gates).
- **Remaining failure**: `E28` (`test_E28_runner_robustness`, line 34 `latin1_doc.encode("latin-1")` in frozen test fixture — disputed in `docs/TEST_DISPUTES.md` per Rule 3 & Rule 6).
- **Decision**: All `src/` defects resolved; `E28` preserved unmodified as disputed test. Proceeding to Phase 5 hardening and reporting.

## v2 Iteration 1 (verification findings F1-F7, implemented by Claude at the owner's request)
- **Trigger**: independent verification of the repository (documented in the owner's conversation) found eight issues; the agent's own suite had not exercised them.
- **Fixes**: F1 name-part tokenization + scanner; F2 payer-vs-patient contact context + garble symbols; F3 E28 fixture line (human-authorized); F4 registry-driven `verify_frozen.py`; F5 generic `injection_guard.py`; F6 Bedrock adapter contract; F7 truthful report generator + `run_all_checks.py`; README/.env.example corrected.
- **Order of work (honest)**: fixes were prototyped first, then the 16 V tests were written and red-checked against the OLD code (15 fail for the right reason; V02 and V08 pass on old code and are labelled regression guards), then frozen.

## v2 Iteration 2 (defects found in my own work before freezing)
- Benign-vocabulary rule used the letter body, so a surname mentioned in the body counted as an "ordinary word" and stayed in the text (the original leak). Fixed: benign = header labels/letterhead + approved-SOP vocabulary.
- Gateway name-part scan blocked 2 real letters because the model's own words ("test results") matched a name part. Fixed: only the letter-data block of user messages is scanned for parts.
- V08 variant (HTML comment before the header, no punctuation) made the guard swallow the legitimate first paragraph. Fixed: paragraph-aware stripping.
- Test defects: V01 count threshold guessed; V15 placeholder check looked at the token instead of the line; G4 matched its own banned-word list; V10 failed at collection on old code; V03 could pass vacuously (now asserts a part token exists). All fixed BEFORE the freeze.
- Verification: 1500-letter tokenizer fuzz (regex metacharacters, accents, CRLF, label variants): 0 exceptions, 0 ID leaks, 0 name-part leaks (suffix "III" is intentionally not a part). 14/14 mutations caught.

## v2 Iteration 3 (Python 3.9 compatibility, found by the owner's agent on macOS)
- **Trigger**: the owner's agent ran the suite on system Python 3.9.6: 96 passed, 1 failed (V16: `zip(strict=True)` is Python 3.10+).
- **Fix**: human-authorized one-line amendment of V16 (docs/TEST_AMENDMENTS.md, amendment 3) plus a unit test that checks every tracked Python file for 3.10+ only syntax and `zip(strict=...)`.
- **Verification**: full suite on Python 3.12.3 and on Python 3.9.25 (one test, G2 "README runs", cannot run in my sandbox's 3.9 build because that standalone Python cannot create a nested venv; it passed on the owner's Mac).
