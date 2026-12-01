"""CLI entry point for Mini-Forge unattended batch payer-denial triage.

Inputs:
    Command-line arguments passed to mini_forge.runner.run_batch().
Outputs:
    Writes outbox JSON files and audit/decision/model_request logs.
Failure behaviour:
    Returns exit code 2 on invalid config/catalogue/policy, 0 on batch completion.
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from mini_forge.runner import run_batch  # noqa: E402


def main() -> int:
    return run_batch()


if __name__ == "__main__":
    raise SystemExit(main())
