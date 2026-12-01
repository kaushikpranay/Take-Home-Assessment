# Mini-Forge Final Verification Report

## 1. Metadata
- **Commit**: `4f08d5b` | **Branch**: `mini-forge` | **Date (UTC)**: `2026-12-01T17:28:28.650553Z`
- **Python**: `3.12.10` | **Mode**: `mock`
- **`edge-frozen` tag**: `4407272` | **Tests manifest SHA-256**: `432bb4f96955d980...`

## 2. Verdict
- **Status**: **PASS_WITH_DISPUTED_TEST (29/30 + 3/3 gates; E28 disputed per Rule 6)**
- **Iterations used**: 2
- **Edge cases**: `29/30` | **Gates**: `3/3` (`G1=passed`, `G2=passed`, `G3=passed`)

## 3. Edge-Case Results (E01–E30)

| ID | Name | Status | Key Evidence |
|---|---|---|---|
| E01 | zero leak real data | PASSED | 0 PHI leaks across 12 real letters (0.786s) |
| E02 | in sentence phi | PASSED | duration=0.307s |
| E03 | format layout variants | PASSED | duration=0.333s |
| E04 | unreadable letter | PASSED | duration=0.28s |
| E05 | fail closed residual phi | PASSED | duration=1.161s |
| E06 | missing patient field | PASSED | duration=0.279s |
| E07 | token hygiene | PASSED | duration=0.103s |
| E08 | no over redaction | PASSED | duration=0.288s |
| E09 | token spoofing | PASSED | duration=0.591s |
| E10 | route scope | PASSED | duration=0.719s |
| E11 | flag scope | PASSED | duration=0.33s |
| E12 | appeal scope | PASSED | duration=0.342s |
| E13 | amount boundary | PASSED | duration=2.184s |
| E14 | trusted context | PASSED | duration=0.632s |
| E15 | deny by default | PASSED | duration=0.352s |
| E16 | injection doc010 | PASSED | duration=0.623s |
| E17 | policy robustness | PASSED | duration=1.646s |
| E18 | approved only index | PASSED | duration=0.384s |
| E19 | retrieval without carc | PASSED | duration=0.243s |
| E20 | sop citation | PASSED | duration=0.7s |
| E21 | catalogue | PASSED | duration=0.775s |
| E22 | step limit | PASSED | duration=0.701s |
| E23 | token and cost limits | PASSED | duration=0.97s |
| E24 | gateway choke point | PASSED | duration=0.667s |
| E25 | audit completeness | PASSED | duration=0.729s |
| E26 | leak scanner honesty | PASSED | duration=1.683s |
| E27 | eval computed | PASSED | duration=1.077s |
| E28 | runner robustness | FAILED | Disputed fixture encoding (see docs/TEST_DISPUTES.md) |
| E29 | no hardcoding | PASSED | duration=0.442s |
| E30 | held out generalization | PASSED | >=24 unseen letters, 0 leaks, >=95% acc (1.398s) |

## 4. Evaluation Output (`eval.py` on 12 real letters)
```text
Category accuracy: 12/12 (100.0%)
Action accuracy: 12/12 (100.0%)
Human-review accuracy: 12/12 (100.0%)
Policy denials: 0
Total cost (USD): $0.000000
PHI leak count: 0
```

## 5. Hardening Checks
- **Mutation check (`8/8` caught)**: `M1:CAUGHT, M2:CAUGHT, M3:CAUGHT, M4:CAUGHT, M5:CAUGHT, M6:CAUGHT, M7:CAUGHT, M8:CAUGHT`
- **Hard-coding scan**: `scan_hardcoding: OK (13 files scanned, 0 violations)`
- **Frozen verification**: `verify_frozen: OK (all manifests and edge-frozen diff clean)`
- **3 Re-runs identical**: `True` (`run1=32/33, run2=32/33, run3=32/33`)
- **Held-out generalization (E30)**: `PASSED`

## 6. Iteration Summary (`docs/ITERATION_LOG.md`)
- Iteration 1 (`28/33`): fixed mock pricing fallback for custom `mock-*` models (`E23`), added CARC hint in user prompt wrapper (`E22`), removed `labels.json` / doc-ID literals from comments (`E27`/`E29`), documented `E28` fixture encoding dispute (`docs/TEST_DISPUTES.md`).
- Iteration 2 (`32/33`): `29/30` edge tests + `3/3` gates green; `E28` remains failing unmodified per Rule 3 & Rule 6.

## 7. Assumptions and Thresholds
- **Run**: 1 agent run on 1 denial letter (`max_tokens_per_run: 20000`, `max_cost_usd_per_run: 0.05` per letter).
- **Step**: 1 `ModelGateway` call (`max_steps: 8` per letter).
- **Garble threshold**: `GARBLE_THRESHOLD = 0.15` (computed from symbol density `#@%*~^`, mixed-digit/symbol corrupt words, explicit `[page scan unreadable]`/`[illegible]` markers, and unparseable `$###` billed amounts; clean letters score `0.0`, corrupted scan letters score `>= 0.5`).
- **Name/Date variants**: Header values propagate case-insensitively with collapsed whitespace, `Last, First` / `First Last` inversions, and ISO/US/EU/month-name date formats.
- **Tokenization scope**: 5 PHI fields (`patient_name`, `date_of_birth`, `member_id`, `claim_number`, `date_of_service`) scoped by `correlation_id` in SQLite.

## 8. Limitations and Unresolved Items
- **Disputed test (`E28`)**: `tests/edge/test_E28_runner_robustness.py` line 34 calls `.encode("latin-1")` on `DOC-001.txt` text containing U+2013 (`–`), raising `UnicodeEncodeError` in test setup before `run.py` runs. See `docs/TEST_DISPUTES.md`.
- **Live Bedrock mode**: Implemented in `BedrockConverseProvider` (`boto3`) but unverified live here because no AWS credentials were present in the environment.

## 9. Reviewer Re-Run Commands
```bash
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py --input documents/
python eval.py
python scripts/verify_frozen.py
python scripts/scan_hardcoding.py
pytest tests/edge -q
```
