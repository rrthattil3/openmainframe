"""Global user-level keyword-mapper cache.

The cache lives outside project ``.omf`` artifacts. ``omf clean`` must not delete it.
Only ``omf cache clear-mapper`` clears entries. No secrets or raw customer data.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class KeywordMapperCache:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS keyword_mappings (
                    signature_hash TEXT PRIMARY KEY,
                    construct_kind TEXT,
                    canonical_construct TEXT,
                    dialect_context TEXT,
                    abi_version TEXT,
                    prompt_version TEXT,
                    provider TEXT,
                    model TEXT,
                    mapping_rule_json TEXT,
                    validation_status TEXT,
                    validation_evidence TEXT,
                    created_at TEXT,
                    updated_at TEXT
                )
                """
            )
            conn.commit()

    def get(self, signature_hash: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM keyword_mappings WHERE signature_hash = ?",
                (signature_hash,),
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            data["mapping_rule"] = json.loads(data.get("mapping_rule_json") or "{}")
        except Exception:
            data["mapping_rule"] = {}
        return data

    def put(self, record: Dict[str, Any]) -> None:
        now = _now()
        payload = json.dumps(record.get("mapping_rule") or {}, sort_keys=True)
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT created_at FROM keyword_mappings WHERE signature_hash = ?",
                (record["signature_hash"],),
            ).fetchone()
            created = existing["created_at"] if existing else now
            conn.execute(
                """
                INSERT INTO keyword_mappings (
                    signature_hash, construct_kind, canonical_construct, dialect_context,
                    abi_version, prompt_version, provider, model, mapping_rule_json,
                    validation_status, validation_evidence, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signature_hash) DO UPDATE SET
                    construct_kind=excluded.construct_kind,
                    canonical_construct=excluded.canonical_construct,
                    dialect_context=excluded.dialect_context,
                    abi_version=excluded.abi_version,
                    prompt_version=excluded.prompt_version,
                    provider=excluded.provider,
                    model=excluded.model,
                    mapping_rule_json=excluded.mapping_rule_json,
                    validation_status=excluded.validation_status,
                    validation_evidence=excluded.validation_evidence,
                    updated_at=excluded.updated_at
                """,
                (
                    record["signature_hash"],
                    record.get("construct_kind", ""),
                    record.get("canonical_construct", ""),
                    record.get("dialect_context", ""),
                    record.get("abi_version", ""),
                    record.get("prompt_version", ""),
                    record.get("provider", ""),
                    record.get("model", ""),
                    payload,
                    record.get("validation_status", "unvalidated"),
                    record.get("validation_evidence", ""),
                    created,
                    now,
                ),
            )
            conn.commit()

    def clear(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM keyword_mappings")
            conn.commit()
            return cur.rowcount or 0

    def count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM keyword_mappings").fetchone()
            return int(row["n"] if row else 0)
