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

## Amendment 2: `verify_frozen.py` resolves baselines without commit ids (tag `edge-amended-2`)

- **Authorized by**: repository owner ("do these fixes in files, on behalf of the agent"), 2026-12-05.
- **File**: `scripts/verify_frozen.py` (hash-covered by `tests/edge/MANIFEST.sha256`, whose line for it was updated) and `docs/FREEZE_REGISTRY.txt` (format change).
- **Reason**: the registry stored full commit hashes. Those hashes belong to the environment that created the commits; the owner's repository uses ordinary SHA-1 git and receives the changes as patches, which produces different commit ids. With hashes only, `verify_frozen.py` would (correctly) report SKIPPED and exit 1 on the owner's machine. Refs are now `hash:` / `tag:` / `subject:` alternatives resolved against the history of HEAD; subjects are matched exactly, oldest first.
- **No test was changed.** `git diff` of `tests/edge` against the amended-1 baseline shows only the manifest line for `scripts/verify_frozen.py`. The behaviour is pinned by the unchanged V13 test, which still passes.
- **Security note**: a tag or a commit subject is weaker evidence than a commit id (someone could recreate a commit with the same subject). The hash manifests (file contents) remain the primary tamper check; the git baseline is a second layer. Pushing tags (`git push origin --tags`) restores the stricter tag-based resolution.
