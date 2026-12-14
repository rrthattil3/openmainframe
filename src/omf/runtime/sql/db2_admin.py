"""Compatibility handling for z/OS DB2 admin JCL patterns.

Supports DSNTIAD-style SQL execution and DSN BIND command reporting.
Behavior is generic and explicit: no fabricated success.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class Db2AdminResult:
    cc: int
    stdout: str
    stderr: str
    not_run: List[Dict[str, str]]


def run_ikjeft01_db2_admin(
    systsin: str,
    sysin: str,
    db: Any,
    *,
    db2_backend: str = "sqlite-runtime",
) -> Optional[Db2AdminResult]:
    """Handle IKJEFT01 DSN/DSNTIAD/BIND patterns. Returns None if not applicable."""
    text = systsin or ""
    upper = text.upper()
    has_dsn = bool(re.search(r"\bDSN\s+SYSTEM\s*\(", upper))
    has_run = re.search(r"\bRUN\s+PROGRAM\s*\(\s*([A-Z0-9_$#@\-]+)\s*\)", upper)
    has_bind = bool(re.search(r"\bBIND\s+(PACKAGE|PLAN)\b", upper))
    target = has_run.group(1).upper() if has_run else ""

    if not (has_dsn or has_bind or target in {"DSNTIAD", "DSNTIAUL", "DSNTEP2", "DSNTEP4"}):
        return None

    results: List[Db2AdminResult] = []
    if has_bind:
        results.append(_handle_bind(text, db2_backend=db2_backend))
    if target == "DSNTIAD":
        results.append(_handle_dsntiad(sysin or "", db, db2_backend=db2_backend))
    elif target in {"DSNTEP2", "DSNTEP4"}:
        # For sqlite-runtime, DSNTEP2/4 SYSIN is the same evidenced DDL/DML path as DSNTIAD.
        # Non-sqlite backends remain explicit unsupported (no fabricated success).
        if db2_backend == "sqlite-runtime":
            res = _handle_dsntiad(sysin or "", db, db2_backend=db2_backend)
            # Relabel stdout header for diagnostics
            stdout = (res.stdout or "").replace("DSNTIAD compatibility", f"{target} compatibility (DSNTIAD-equivalent)")
            results.append(
                Db2AdminResult(cc=res.cc, stdout=stdout, stderr=res.stderr, not_run=list(res.not_run))
            )
        else:
            results.append(
                Db2AdminResult(
                    cc=8,
                    stdout=f"IKJEFT01 DB2 utility {target} detected.\n",
                    stderr=f"UNSUPPORTED DB2 ADMIN UTILITY: {target} is not emulated in OMF {db2_backend} mode",
                    not_run=[{"kind": "db2-admin", "statement": target, "reason": f"{target} not emulated"}],
                )
            )
    elif target == "DSNTIAUL":
        results.append(
            Db2AdminResult(
                cc=8,
                stdout=f"IKJEFT01 DB2 utility {target} detected.\n",
                stderr=f"UNSUPPORTED DB2 ADMIN UTILITY: {target} is not emulated in OMF {db2_backend} mode",
                not_run=[{"kind": "db2-admin", "statement": target, "reason": f"{target} not emulated"}],
            )
        )
    elif has_dsn and not target and not has_bind:
        results.append(
            Db2AdminResult(
                cc=8,
                stdout="IKJEFT01 DSN session detected.\n",
                stderr="UNSUPPORTED DSN COMMAND: no supported RUN PROGRAM/BIND command found",
                not_run=[{"kind": "db2-admin", "statement": "DSN", "reason": "no supported DSN command"}],
            )
        )

    if not results:
        return None
    if len(results) == 1:
        return results[0]
    cc = max(r.cc for r in results)
    stdout = "\n".join(r.stdout.rstrip() for r in results if r.stdout).rstrip() + "\n"
    stderr_parts = [r.stderr.rstrip() for r in results if r.stderr]
    not_run: List[Dict[str, str]] = []
    for r in results:
        not_run.extend(r.not_run)
    return Db2AdminResult(cc=cc, stdout=stdout, stderr="\n".join(stderr_parts), not_run=not_run)


def _handle_bind(systsin: str, *, db2_backend: str) -> Db2AdminResult:
    binds = []
    for m in re.finditer(r"\bBIND\s+(PACKAGE|PLAN)\b(?:\s*\(([^)]*)\))?", systsin, re.IGNORECASE):
        kind = m.group(1).upper()
        name = (m.group(2) or "").strip().upper()
        binds.append(f"{kind}({name})" if name else kind)
    if not binds:
        binds = ["BIND"]
    lines = [
        "DSN BIND compatibility:",
        f"  backend: {db2_backend}",
    ]
    for b in binds:
        if db2_backend == "sqlite-runtime":
            lines.append(f"  {b}: OK (compatibility no-op; no bind artifact required in sqlite-runtime)")
        else:
            lines.append(f"  {b}: NOT RUN (bind not implemented for backend {db2_backend})")
    if db2_backend == "sqlite-runtime":
        return Db2AdminResult(cc=0, stdout="\n".join(lines) + "\n", stderr="", not_run=[])
    return Db2AdminResult(
        cc=8,
        stdout="\n".join(lines) + "\n",
        stderr=f"UNSUPPORTED DB2 ADMIN: BIND not implemented for backend {db2_backend}",
        not_run=[{"kind": "db2-admin", "statement": b, "reason": f"BIND not implemented for {db2_backend}"} for b in binds],
    )


def _handle_dsntiad(sysin: str, db: Any, *, db2_backend: str) -> Db2AdminResult:
    statements = split_sql_statements(sysin)
    if not statements:
        return Db2AdminResult(
            cc=4,
            stdout="DSNTIAD: no SQL statements found in SYSIN.\n",
            stderr="",
            not_run=[],
        )

    out: List[str] = [f"DSNTIAD compatibility ({db2_backend}):"]
    not_run: List[Dict[str, str]] = []
    cc = 0
    conn = db.connect()
    for raw in statements:
        stmt = raw.strip()
        if not stmt:
            continue
        upper = stmt.upper().lstrip()
        if upper.startswith("SET CURRENT SQLID"):
            out.append(f"  SKIP: {summarize(stmt)} (z/OS SQLID setting not applicable)")
            continue
        if upper.startswith("COMMIT") or upper.startswith("ROLLBACK"):
            try:
                if upper.startswith("COMMIT"):
                    db.commit()
                else:
                    db.rollback()
            except Exception:
                pass
            out.append(f"  OK: {summarize(stmt)}")
            continue

        kind = statement_kind(stmt)
        translated, reason = translate_db2_ddl(stmt, db2_backend=db2_backend)

        if reason and translated is None:
            level = reason.get("level", "unsupported")
            msg = reason.get("reason", "unsupported statement")
            out.append(f"  {level.upper()}: {summarize(stmt)} -- {msg}")
            not_run.append({"kind": "db2-admin", "statement": summarize(stmt), "reason": msg})
            if level == "unsupported":
                cc = max(cc, 8)
            else:
                cc = max(cc, 4)
            continue

        if translated is None:
            out.append(f"  UNSUPPORTED: {summarize(stmt)}")
            not_run.append({"kind": "db2-admin", "statement": summarize(stmt), "reason": "unsupported SQL statement"})
            cc = max(cc, 8)
            continue

        try:
            conn.execute(translated)
            db.commit()
            suffix = " (translated)" if translated.strip() != stmt.strip() else ""
            out.append(f"  OK: {summarize(stmt)}{suffix}")
        except Exception as exc:
            msg = str(exc)[:160]
            out.append(f"  ERROR: {summarize(stmt)} -- {msg}")
            not_run.append({"kind": "db2-admin", "statement": summarize(stmt), "reason": msg})
            cc = max(cc, 8)

    stderr = "" if cc < 8 else "DSNTIAD completed with unsupported/failed statements"
    return Db2AdminResult(cc=cc, stdout="\n".join(out) + "\n", stderr=stderr, not_run=not_run)


def split_sql_statements(sysin: str) -> List[str]:
    text = (sysin or "").replace("\r\n", "\n")
    # Strip /* ... */ block comments (common in DB2 ctl members)
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    # Remove SQL line comments
    cleaned: List[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("--"):
            continue
        # strip trailing -- comments
        if "--" in line:
            idx = line.find("--")
            # naive but safe for DDL: only strip if not in quotes is hard; acceptable for admin JCL
            line = line[:idx]
        cleaned.append(line)
    text = "\n".join(cleaned)

    stmts: List[str] = []
    buf: List[str] = []
    in_quote = False
    quote_ch = ""
    i = 0
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if in_quote:
            buf.append(ch)
            if ch == quote_ch:
                if nxt == quote_ch:
                    buf.append(nxt)
                    i += 2
                    continue
                in_quote = False
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = True
            quote_ch = ch
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def statement_kind(stmt: str) -> str:
    m = re.match(r"\s*([A-Z]+(?:\s+[A-Z]+){0,2})", stmt or "", re.IGNORECASE)
    return (m.group(1).upper() if m else "UNKNOWN").strip()


def summarize(stmt: str, limit: int = 90) -> str:
    s = re.sub(r"\s+", " ", (stmt or "").strip())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def translate_db2_ddl(stmt: str, *, db2_backend: str) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
    upper = stmt.strip().upper()
    kind = statement_kind(stmt)

    # z/OS physical/admin objects - no sqlite/runtime equivalent
    if re.match(r"(CREATE|ALTER)\s+(STOGROUP|DATABASE|TABLESPACE)\b", upper):
        return None, {"level": "compat", "reason": f"z/OS DB2 physical object not required in {db2_backend}"}
    if upper.startswith("GRANT ") or upper.startswith("REVOKE "):
        return None, {"level": "compat", "reason": f"authorization statement not enforced in {db2_backend}"}
    # Referential ALTER ... FOREIGN KEY is not applied in sqlite-runtime (schema already created)
    if re.match(r"ALTER\s+TABLE\b", upper) and "FOREIGN KEY" in upper:
        return None, {
            "level": "compat",
            "reason": f"FOREIGN KEY alter not enforced in {db2_backend}",
        }
    if upper.startswith("COMMIT") or upper.startswith("ROLLBACK"):
        return stmt.strip().rstrip(";"), None

    if upper.startswith("CREATE TABLE"):
        return _translate_create_table(stmt, db2_backend=db2_backend)
    if upper.startswith("CREATE UNIQUE INDEX") or upper.startswith("CREATE INDEX"):
        return _translate_create_index(stmt)
    if upper.startswith("DROP "):
        return stmt.strip().rstrip(";"), None
    if upper.startswith("INSERT ") or upper.startswith("UPDATE ") or upper.startswith("DELETE ") or upper.startswith("SELECT "):
        return _normalize_sql(stmt), None

    return None, {"level": "unsupported", "reason": f"unsupported DB2 admin SQL: {kind}"}


def _translate_create_table(stmt: str, *, db2_backend: str) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
    m = re.match(
        r"\s*CREATE\s+TABLE\s+([A-Za-z0-9_.]+)\s*\((.*)\)\s*(.*)$",
        stmt.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return None, {"level": "unsupported", "reason": "could not parse CREATE TABLE"}
    raw_name = m.group(1)
    body = m.group(2)
    tail = m.group(3) or ""
    table_name = normalize_table_name(raw_name)

    cols, pk = _split_table_body(body)
    if not cols:
        return None, {"level": "unsupported", "reason": "CREATE TABLE has no parseable columns"}

    col_defs: List[str] = []
    for c in cols:
        c = c.strip()
        if not c:
            continue
        pk_m = re.match(r"PRIMARY\s+KEY\s*\(([^)]+)\)", c, re.IGNORECASE)
        if pk_m:
            pk_cols = [p.strip().split()[0].strip('"') for p in pk_m.group(1).split(",") if p.strip()]
            pk.extend([p.upper() for p in pk_cols])
            continue
        col_m = re.match(r"^([A-Za-z0-9_]+)\s+(.*)$", c, re.DOTALL)
        if not col_m:
            return None, {"level": "unsupported", "reason": f"unsupported column definition: {summarize(c, 40)}"}
        cname = col_m.group(1).upper()
        rest = col_m.group(2).strip()
        ctype, not_null = _translate_column_type(rest)
        if not ctype:
            return None, {"level": "unsupported", "reason": f"unsupported column type for {cname}"}
        col_defs.append(f"{cname} {ctype}{' NOT NULL' if not_null else ''}")

    if pk:
        # dedupe preserving order
        seen = set()
        pk_clean = []
        for p in pk:
            pu = p.upper()
            if pu not in seen:
                seen.add(pu)
                pk_clean.append(pu)
        col_defs.append(f"PRIMARY KEY ({', '.join(pk_clean)})")

    sql = f"CREATE TABLE IF NOT EXISTS {table_name} ({', '.join(col_defs)})"
    _ = tail  # z/OS tail clauses intentionally ignored (IN tablespace, CCSID, etc.)
    return sql, None


def _translate_create_index(stmt: str) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
    m = re.match(
        r"\s*CREATE\s+(UNIQUE\s+)?INDEX\s+([A-Za-z0-9_.]+)\s+ON\s+([A-Za-z0-9_.]+)\s*\(([^)]+)\)",
        stmt.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return None, {"level": "unsupported", "reason": "could not parse CREATE INDEX"}
    unique = "UNIQUE " if m.group(1) else ""
    idx_name = m.group(2).split(".")[-1].upper()
    table = normalize_table_name(m.group(3))
    cols = [c.strip().split()[0].upper() for c in m.group(4).split(",") if c.strip()]
    if not cols:
        return None, {"level": "unsupported", "reason": "CREATE INDEX has no columns"}
    return f"CREATE {unique}INDEX IF NOT EXISTS {idx_name} ON {table} ({', '.join(cols)})", None


def _split_table_body(body: str) -> Tuple[List[str], List[str]]:
    items: List[str] = []
    buf: List[str] = []
    depth = 0
    in_quote = False
    q = ""
    for ch in body:
        if in_quote:
            buf.append(ch)
            if ch == q:
                in_quote = False
            continue
        if ch in ("'", '"'):
            in_quote = True
            q = ch
            buf.append(ch)
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
            continue
        if ch == "," and depth == 0:
            items.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items, []


def _translate_column_type(rest: str) -> Tuple[str, bool]:
    text = re.sub(r"\s+", " ", rest.strip())
    upper = text.upper()
    not_null = "NOT NULL" in upper
    # remove common z/OS/DB2 column clauses
    upper = re.sub(r"\bNOT\s+NULL\b", " ", upper)
    upper = re.sub(r"\bWITH\s+DEFAULT\b.*$", " ", upper)
    upper = re.sub(r"\bDEFAULT\b.*$", " ", upper)
    upper = re.sub(r"\bGENERATED\b.*$", " ", upper)
    upper = re.sub(r"\bPRIMARY\s+KEY\b", " ", upper)
    upper = upper.strip().rstrip(",")

    m = re.match(r"(CHAR|CHARACTER|VARCHAR|DECIMAL|DEC|NUMERIC|INTEGER|INT|SMALLINT|BIGINT|DATE|TIME|TIMESTAMP|FLOAT|REAL|DOUBLE|CLOB|BLOB)\b(.*)$", upper)
    if not m:
        # Fallback: take first token as type-ish
        tok = upper.split()[0] if upper.split() else ""
        m = re.match(r"(CHAR|VARCHAR|DECIMAL|NUMERIC|INTEGER|INT|SMALLINT|BIGINT|DATE|TIME|TIMESTAMP|FLOAT|REAL|DOUBLE|CLOB|BLOB)\b", tok)
        if not m:
            return "", not_null
    base = m.group(1)
    tail = m.group(2).strip()
    # capture length/precision
    paren = ""
    pm = re.match(r"(\([^\)]+\))", tail)
    if pm:
        paren = pm.group(1)

    if base in ("CHAR", "CHARACTER", "VARCHAR", "DATE", "TIME", "TIMESTAMP", "CLOB"):
        mapped = "TEXT" if base in ("DATE", "TIME", "TIMESTAMP", "CLOB") else ("TEXT")
        # preserve CHAR/VARCHAR len? SQLite ignores length but harmless; keep TEXT for simplicity
        return "TEXT", not_null
    if base in ("INT", "INTEGER", "SMALLINT", "BIGINT"):
        return "INTEGER", not_null
    if base in ("DECIMAL", "DEC", "NUMERIC", "FLOAT", "REAL", "DOUBLE"):
        return "REAL", not_null
    if base == "BLOB":
        return "BLOB", not_null
    return "", not_null


def normalize_table_name(name: str) -> str:
    raw = (name or "").strip().strip('"').upper()
    if "." in raw:
        raw = raw.split(".")[-1]
    return raw


_SYSDUMMY_RE = re.compile(
    r"\bFROM\s+(?:SYSIBM\.)?SYSDUMMY1\b(?:\s+(?!FETCH\b|WHERE\b|ORDER\b|GROUP\b|HAVING\b|FOR\b|UNION\b|WITH\b|LIMIT\b)\w+)?",
    re.IGNORECASE,
)


def _normalize_sql(stmt: str) -> str:
    s = stmt.strip().rstrip(";")
    # DB2 dummy table → SQLite-compatible subselect (same idiom as runtime SQL engine)
    if _SYSDUMMY_RE.search(s):
        s = _SYSDUMMY_RE.sub("FROM (SELECT 1 AS IBMREQD) AS SYSDUMMY1", s)
    # strip schema qualifier in common table positions
    s = re.sub(
        r"\b(FROM|JOIN|UPDATE|INTO|TABLE)\s+([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b",
        lambda m: f"{m.group(1)} {m.group(3)}",
        s,
        flags=re.IGNORECASE,
    )
    return s
