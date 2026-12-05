# Human-Authorized Test Amendments

Rule: frozen tests are never edited by an implementation loop. This file records the ONLY exceptions, each authorized by the repository owner in an explicit instruction. Any further amendment needs a new entry here and a new registry line in `docs/FREEZE_REGISTRY.txt`.

## Amendment 1: E28 fixture encoding bug (tag `edge-amended-1`)

- **Authorized by**: repository owner ("do these fixes in files, on behalf of the agent"), 2026-12-05.
- **File**: `tests/edge/test_E28_runner_robustness.py`, one line.
- **Before**: `... .write_bytes(latin1_doc.encode("latin-1"))`
- **After**: `... .write_bytes(latin1_doc.replace("\u2013", "-").encode("latin-1"))`
- **Reason**: `DOC-001.txt` contains U+2013 (en dash), which cannot be encoded as latin-1, so the fixture setup raised `UnicodeEncodeError` before `run.py` ever ran. This is a bug in the test, not in the product. Every other assertion of E28 (empty input dir, non-`.txt` files, BOM, CRLF, a genuine latin-1 byte, a pipeline crash isolated per letter, idempotent re-runs, exit codes) is unchanged and now actually executes.
- **Proof**: with only this line changed, `pytest tests/edge/test_E28_runner_robustness.py` passes; `git diff edge-frozen edge-amended-1 -- tests/edge` shows exactly this file plus the manifest.
- **Also amended in the same commit** (frozen tooling, hash-covered by the E manifest): `scripts/verify_frozen.py`. It previously printed "edge-frozen diff clean" even when the `edge-frozen` tag did not exist and the git check had been silently skipped. It is now registry-driven (`docs/FREEZE_REGISTRY.txt`), verifies against commit hashes (a missing tag cannot disable it), prints PASS/FAIL/SKIPPED per check, and exits 1 when a check is skipped unless `--allow-no-git` is given. Behaviour is pinned by test V13.
- **Baselines**: original freeze = tag `edge-frozen` (commit `4407272`); amended baseline = tag `edge-amended-1`. `verify_frozen.py` enforces that the only change between them is this file + the manifest.
