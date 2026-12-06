# Mini-Forge Verification Report

## 1. Metadata
- Tested commit: `52680b6124` (exists in repo: `52680b6124`) on branch `mini-forge-v2`
- Generated (UTC): `2026-12-06T04:38:27.337953Z` | Python `3.12.3` | Mode `mock`
- Tags: `edge-amended-1` -> `227f130828`, `edge-frozen` -> `440727200e`

## 2. Verdict
- **PASS** - 50/50 tests passed. Failing ids: none.
- Unresolved disputes (docs/TEST_DISPUTES.md): none
- Re-runs identical: `True` (run1=97/97, run2=97/97, run3=97/97)

## 3. Edge cases E01-E30
| ID | Name | Status | Time (s) |
|---|---|---|---|
| E01 | zero leak real data | PASSED | 0.359 |
| E02 | in sentence phi | PASSED | 0.13 |
| E03 | format layout variants | PASSED | 0.167 |
| E04 | unreadable letter | PASSED | 0.123 |
| E05 | fail closed residual phi | PASSED | 0.524 |
| E06 | missing patient field | PASSED | 0.106 |
| E07 | token hygiene | PASSED | 0.036 |
| E08 | no over redaction | PASSED | 0.132 |
| E09 | token spoofing | PASSED | 0.275 |
| E10 | route scope | PASSED | 0.314 |
| E11 | flag scope | PASSED | 0.168 |
| E12 | appeal scope | PASSED | 0.139 |
| E13 | amount boundary | PASSED | 0.825 |
| E14 | trusted context | PASSED | 0.232 |
| E15 | deny by default | PASSED | 0.122 |
| E16 | injection doc010 | PASSED | 0.235 |
| E17 | policy robustness | PASSED | 0.598 |
| E18 | approved only index | PASSED | 0.167 |
| E19 | retrieval without carc | PASSED | 0.112 |
| E20 | sop citation | PASSED | 0.36 |
| E21 | catalogue | PASSED | 0.347 |
| E22 | step limit | PASSED | 0.494 |
| E23 | token and cost limits | PASSED | 0.432 |
| E24 | gateway choke point | PASSED | 0.335 |
| E25 | audit completeness | PASSED | 0.371 |
| E26 | leak scanner honesty | PASSED | 0.985 |
| E27 | eval computed | PASSED | 0.624 |
| E28 | runner robustness | PASSED | 0.784 |
| E29 | no hardcoding | PASSED | 0.197 |
| E30 | held out generalization | PASSED | 0.603 |

## 4. v2 edge cases V01-V16
| ID | Name | Status | Time (s) |
|---|---|---|---|
| V01 | name part zero leak | PASSED | 4.237 |
| V02 | classification invariance | PASSED | 2.059 |
| V03 | name part scope outbox | PASSED | 0.179 |
| V04 | scanner sees name parts | PASSED | 0.619 |
| V05 | payer contact not phi | PASSED | 1.399 |
| V06 | patient contact protected | PASSED | 0.338 |
| V07 | garble symbols | PASSED | 0.337 |
| V08 | injection agnostic | PASSED | 2.837 |
| V09 | no phrase hardcoding | PASSED | 0.215 |
| V10 | converse conformance | PASSED | 0.0 |
| V11 | live path end to end | PASSED | 0.976 |
| V12 | live config fail fast | PASSED | 0.186 |
| V13 | verify frozen honesty | PASSED | 0.375 |
| V14 | report truthfulness | PASSED | 0.651 |
| V15 | docs truth | PASSED | 0.489 |
| V16 | held out v2 | PASSED | 2.62 |

## 5. Gates
| ID | Name | Status | Time (s) |
|---|---|---|---|
| G1 | secrets | PASSED | 0.035 |
| G2 | readme runs | PASSED | 8.046 |
| G3 | frozen integrity | PASSED | 0.336 |
| G4 | v2 integrity | PASSED | 0.61 |

## 6. Evaluation output (`eval.py`, real letters)
```text
Category accuracy: 12/12 (100.0%)
Action accuracy: 12/12 (100.0%)
Human-review accuracy: 12/12 (100.0%)
Policy denials: 0
Total cost (USD): $0.000000
PHI leak count: 0
  (of which patient-name-part leaks: 0)
```

## 7. Hardening
- Mutation check: 14/14 caught
- M1 Detokenize all fields for route_to_work_queue: CAUGHT
- M2 Policy default allow: CAUGHT
- M3 Index draft SOPs: CAUGHT
- M4 Skip in-body tokenization: CAUGHT
- M5 Ignore max_steps: CAUGHT
- M6 Trust model-supplied billed_amount: CAUGHT
- M7 Leak scanner always returns 0: CAUGHT
- M8 Drop correlation_id from audit entries: CAUGHT
- M9 Remove patient-name-part tokenization: CAUGHT
- M10 Fail closed on ANY contact detail (payer context ignored): CAUGHT
- M11 Re-insert a letter-specific injection phrase into the mock: CAUGHT
- M12 Bedrock adapter emits one user message per tool result: CAUGHT
- M13 Leak scanner ignores name parts: CAUGHT
- M14 verify_frozen treats skipped git checks as a pass: CAUGHT
- Hard-coding scan: `scan_hardcoding: OK (14 files scanned, 0 violations)`
- verify_frozen exit `0`:
```text
[PASS] data pack manifest: 24 files
[PASS] tests/edge: manifest hashes + file set: 32 files
[PASS] tests/edge: git diff vs baseline 0f0aef5: clean
[PASS] tests/edge: allowed amendments only: 2 declared change(s)
[PASS] tests/edge_v2: manifest hashes + file set: 19 files
[PASS] tests/edge_v2: git diff vs baseline 0547e7a: clean
[PASS] tests/edge_v2: allowed amendments only: no changes since original freeze
[PASS] data pack + scripts vs baseline: clean
verify_frozen: all frozen checks passed
```

## 8. Iterations (docs/ITERATION_LOG.md headings)
- Iteration 1
- Iteration 2
- v2 Iteration 1 (verification findings F1-F7, implemented by Claude at the owner's request)
- v2 Iteration 2 (defects found in my own work before freezing)

## 9. Assumptions
- Limits: max_steps=8, max_tokens_per_run=20000, max_cost_usd_per_run=0.05 (read from config/agents.yaml). A "run" is one agent run on one letter; a "step" is one gateway model call.
- Live run: NOT YET EXECUTED (per README). Mock-mode results do not prove live-model behaviour.
- Design decisions: docs/DECISIONS.md. Human-authorized test amendments: docs/TEST_AMENDMENTS.md.

## 10. Reproduce
```bash
python scripts/verify_frozen.py
python -m pytest tests -q
python run.py --input documents/ && python eval.py
python scripts/run_all_checks.py && python scripts/make_report.py
```
