"""Structured JSON-lines audit logger for Mini-Forge.

Inputs:
    Output audit JSONL path and batch_id.
Outputs:
    Appends one JSON object per event with UTC timestamp, batch_id, correlation_id,
    optional doc_id, event name, and metadata dict (never raw PHI).
Failure behaviour:
    Creates parent directories automatically; raises OSError if disk write fails.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
from typing import Any


class AuditLogger:
    """Append-only JSON-lines audit trail logger."""

    def __init__(self, audit_path: str | pathlib.Path, batch_id: str) -> None:
        self.audit_path = pathlib.Path(audit_path)
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        self.batch_id = batch_id

    def log(
        self,
        event: str,
        correlation_id: str,
        doc_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Write one structured audit record."""
        record: dict[str, Any] = {
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "batch_id": self.batch_id,
            "correlation_id": correlation_id,
            "event": event,
        }
        if doc_id is not None:
            record["doc_id"] = doc_id
        record["data"] = data or {}
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
