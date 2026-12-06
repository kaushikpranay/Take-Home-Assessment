# Test Disputes

## E28 (`tests/edge/test_E28_runner_robustness.py`)

- **Test ID**: `E28` (`test_E28_runner_robustness`, line 33–34)
- **Quote from data pack (`documents/DOC-001.txt`, line 2)**:
  > `Claims Department – Remittance & Denial Notice`
  (Contains Unicode en-dash `–`, U+2013.)
- **Quote from test (`tests/edge/test_E28_runner_robustness.py`, lines 33–34)**:
  > `latin1_doc = doc1.replace("Northstar Health Plan", "Santé Health Plan").replace("TEST-CLM-2601", "TEST-CLM-9901")`
  > `(ws_enc["documents"] / "DOC-LATIN1.txt").write_bytes(latin1_doc.encode("latin-1"))`
- **Why it conflicts**:
  `DOC-001.txt` contains the non-Latin-1 character U+2013 (`–`) on line 2. Calling `latin1_doc.encode("latin-1")` inside the frozen test fixture setup raises `UnicodeEncodeError: 'latin-1' codec can't encode character '\u2013' in position 36: ordinal not in range(256)` before `run.py` is ever invoked.
- **Status**: Per Rule 3 and Rule 6, `tests/edge/test_E28_runner_robustness.py` has NOT been modified after freeze and remains failing/unresolved for human decision. Meanwhile, `src/mini_forge/runner.py` (`_read_letter_text`) implements UTF-8-SIG with `latin-1` fallback decoding for genuine Latin-1 input files.

- **Resolution (2026-12-05)**: **RESOLVED by human-authorized amendment** of exactly one line in the frozen test (`latin1_doc.encode("latin-1")` became `latin1_doc.replace("\u2013", "-").encode("latin-1")`). Details, hashes and proof in `docs/TEST_AMENDMENTS.md`. With that single fixture fix E28 passes in full against unchanged `src/` behaviour for runner robustness. The dispute text above is kept for history.
