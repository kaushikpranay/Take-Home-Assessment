"""SQLite-backed PHI token vault scoped by correlation_id.

Inputs:
    SQLite database path, correlation_id, field_type, token, and PHI value.
Outputs:
    Random, opaque, typed tokens ([FIELD_TYPE_hex]) and scoped resolution.
Failure behaviour:
    Returns None when resolving unknown, forged, or cross-letter tokens.
"""

from __future__ import annotations

import pathlib
import secrets
import sqlite3


class Vault:
    """Local SQLite vault mapping correlation-scoped tokens to PHI values."""

    def __init__(self, db_path: str | pathlib.Path) -> None:
        self.db_path = pathlib.Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS phi_tokens (
                    correlation_id TEXT NOT NULL,
                    token TEXT NOT NULL,
                    field_type TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY (correlation_id, token)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_phi_lookup
                ON phi_tokens (correlation_id, field_type, value)
                """
            )
            conn.commit()

    def store(self, correlation_id: str, field_type: str, token: str, value: str) -> None:
        """Explicitly store a token -> value mapping scoped to correlation_id."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO phi_tokens (correlation_id, token, field_type, value)
                VALUES (?, ?, ?, ?)
                """,
                (correlation_id, token, field_type, value),
            )
            conn.commit()

    def get_or_create_token(self, correlation_id: str, field_type: str, value: str) -> str:
        """Return existing token for (correlation_id, field_type, value) or generate a random one."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT token FROM phi_tokens
                WHERE correlation_id = ? AND field_type = ? AND value = ?
                """,
                (correlation_id, field_type, value),
            ).fetchone()
            if row is not None:
                return str(row[0])

            prefix = field_type.upper()
            while True:
                token = f"[{prefix}_{secrets.token_hex(4)}]"
                exists = conn.execute(
                    "SELECT 1 FROM phi_tokens WHERE correlation_id = ? AND token = ?",
                    (correlation_id, token),
                ).fetchone()
                if exists is None:
                    break

            conn.execute(
                """
                INSERT INTO phi_tokens (correlation_id, token, field_type, value)
                VALUES (?, ?, ?, ?)
                """,
                (correlation_id, token, field_type, value),
            )
            conn.commit()
            return token

    def resolve(self, correlation_id: str, token: str) -> tuple[str, str] | None:
        """Resolve token strictly within correlation_id scope. Returns (field_type, value) or None."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT field_type, value FROM phi_tokens
                WHERE correlation_id = ? AND token = ?
                """,
                (correlation_id, token),
            ).fetchone()
            if row is None:
                return None
            return (str(row[0]), str(row[1]))

    def get_scope_entries(self, correlation_id: str) -> list[tuple[str, str, str]]:
        """Return all (field_type, token, value) entries for a correlation_id."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT field_type, token, value FROM phi_tokens
                WHERE correlation_id = ?
                """,
                (correlation_id,),
            ).fetchall()
            return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]
