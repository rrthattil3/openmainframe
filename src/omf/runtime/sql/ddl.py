"""Apply unambiguous discovered CREATE TABLE statements before SQL execution."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Tuple


_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def apply_discovered_ddl(db: Any, tables: Dict[str, Any]) -> Tuple[List[str], List[Dict[str, str]]]:
    applied: List[str] = []
    skipped: List[Dict[str, str]] = []
    conn = db.connect()
    for table in _iter_tables(tables):
        raw_name = str(getattr(table, "table_name", "") or "").upper()
        name = raw_name.split(".", 1)[-1] if "." in raw_name else raw_name
        columns = list(getattr(table, "columns", None) or [])
        statement = f"CREATE TABLE {raw_name}" if raw_name else "CREATE TABLE"
        if not name or not _NAME.match(name) or not columns:
            skipped.append({"statement": statement, "reason": "ambiguous DDL; table was not created"})
            continue
        sql_cols = []
        ambiguous = False
        for col in columns:
            cname = str(col.get("name") or "").upper()
            ctype = str(col.get("type") or "")
            mapped = _sqlite_type(ctype)
            if not cname or not _NAME.match(cname) or not mapped:
                ambiguous = True
                break
            null_sql = " NOT NULL" if col.get("not_null") else ""
            sql_cols.append(f"{cname} {mapped}{null_sql}")
        if ambiguous or not sql_cols:
            skipped.append({"statement": statement, "reason": "ambiguous DDL; column types were not applied"})
            continue
        pks = [str(p).upper() for p in (getattr(table, "primary_keys", None) or []) if _NAME.match(str(p).upper())]
        if pks:
            sql_cols.append(f"PRIMARY KEY ({', '.join(pks)})")
        try:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {name} ({', '.join(sql_cols)})")
            db.commit()
            applied.append(name)
        except Exception as exc:
            skipped.append({"statement": statement, "reason": str(exc)[:160]})
            continue

        for idx in list(getattr(table, "indexes", None) or []):
            idx_name = str(idx.get("index_name") or "").upper().split(".")[-1]
            cols = [str(c).upper() for c in (idx.get("columns") or []) if _NAME.match(str(c).upper())]
            if not idx_name or not _NAME.match(idx_name) or not cols:
                skipped.append(
                    {
                        "statement": f"CREATE INDEX {idx_name or '?'}",
                        "reason": "ambiguous index; skipped",
                    }
                )
                continue
            unique = "UNIQUE " if idx.get("unique") else ""
            try:
                conn.execute(
                    f"CREATE {unique}INDEX IF NOT EXISTS {idx_name} ON {name} ({', '.join(cols)})"
                )
                db.commit()
            except Exception as exc:
                skipped.append({"statement": f"CREATE INDEX {idx_name}", "reason": str(exc)[:160]})
    return applied, skipped


def _iter_tables(tables: Dict[str, Any]) -> Iterable[Any]:
    if isinstance(tables, dict):
        return tables.values()
    return tables or []


def _sqlite_type(db2_type: str) -> str:
    text = (db2_type or "").upper().strip()
    if text.startswith(("CHAR", "CHARACTER", "VARCHAR", "GRAPHIC", "DATE", "TIME", "TIMESTAMP", "CLOB")):
        return "TEXT"
    if text.startswith(("INT", "SMALLINT", "BIGINT")):
        return "INTEGER"
    if text.startswith(("DEC", "NUMERIC", "FLOAT", "REAL", "DOUBLE")):
        return "REAL"
    return ""
