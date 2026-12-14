"""Executable SQL subset: host-variable binding, cursors, and SQLCA status.

Unsupported syntax returns an explicit non-success SQLCODE. Success is never fabricated.
"""

from __future__ import annotations

import re
import struct
from typing import Any, Dict, List, Optional, Tuple


SLOT = 32
MAX_SLOTS = 32
META_RE = re.compile(r"^/\*OMFMETA\s+in=(\d+)\s+out=(\d+)\*/\s*", re.IGNORECASE)
HOST_HEX_RE = re.compile(r"/\*OMFH:([0-9A-Fa-f]*)\*/")
DECLARE_RE = re.compile(
    r"DECLARE\s+([A-Z0-9_\-]+)\s+CURSOR\s+FOR\s+(.+)$",
    re.IGNORECASE,
)


def split_slots(buf: bytes) -> List[bytes]:
    raw = buf or b""
    slots = []
    for i in range(MAX_SLOTS):
        chunk = raw[i * SLOT : (i + 1) * SLOT]
        if len(chunk) < SLOT:
            chunk = chunk.ljust(SLOT, b" ")
        slots.append(chunk)
    return slots


def pack_slots(values: List[Any], count: Optional[int] = None) -> bytes:
    buf = bytearray(b" " * (SLOT * MAX_SLOTS))
    limit = count if count is not None else len(values)
    for i, value in enumerate(values[:limit]):
        text = "" if value is None else str(value)
        encoded = text.encode("latin-1", errors="replace")[:SLOT]
        start = i * SLOT
        buf[start : start + len(encoded)] = encoded
    return bytes(buf)


def slot_text(slot: bytes) -> str:
    """Decode one 32-byte host slot.

    DCLGEN VARCHAR groups MOVE as big-endian S9(4) COMP LEN + TEXT. Detect that
    layout when LEN is a plausible payload size; otherwise treat as flat CHAR.
    When LEN exceeds the slot payload (e.g. PIC X(50) group into 32 bytes),
    take min(LEN, SLOT-2) of the following text instead of decoding the NUL prefix.
    """
    raw = slot or b""
    if len(raw) >= 2:
        length = struct.unpack(">h", raw[:2])[0]
        if 0 <= length <= SLOT - 2:
            return raw[2 : 2 + length].decode("latin-1", errors="replace")
        # Truncated VARCHAR: high byte 0, LEN in 1..255 but larger than slot text.
        if raw[0] == 0 and 1 <= length <= 255:
            avail = min(length, SLOT - 2, len(raw) - 2)
            return raw[2 : 2 + avail].decode("latin-1", errors="replace")
    return raw.decode("latin-1", errors="replace").rstrip()


class SqlRuntime:
    def execute(
        self,
        db: Any,
        session: Any,
        op: str,
        stmt: str,
        hosts: bytes = b"",
    ) -> Tuple[int, str, str, int, bytes]:
        op_u = (op or "").strip().upper()
        # Defensive: tolerate garbled OP where STMT/meta leaked into OP field.
        if op_u and op_u not in ("INSERT", "UPDATE", "DELETE", "SELECT", "OPEN", "FETCH", "CLOSE", "DECLARE", "COMMIT", "ROLLBACK", "UNSUPPORTED"):
            head = op_u.split(None, 1)[0]
            if head in ("INSERT", "UPDATE", "DELETE", "SELECT", "OPEN", "FETCH", "CLOSE", "DECLARE", "COMMIT", "ROLLBACK"):
                op_u = head
        sql_text = (stmt or "").strip()
        in_count, out_count, sql_text = _parse_meta(sql_text)
        if hosts and not hosts.strip(b" \x00"):
            embedded = _embedded_hosts(stmt or "")
            if embedded:
                hosts = embedded
        cursors = getattr(session, "sql_cursors", None)
        if cursors is None:
            cursors = {}
            setattr(session, "sql_cursors", cursors)

        if op_u in ("INSERT", "UPDATE", "DELETE", "SELECT", "OPEN") and _needs_host(sql_text, in_count) and (hosts is None or len(hosts) == 0):
            return -313, "07001", "HOST VAR BINDING REQUIRED", 0, hosts or b""
        if op_u in ("COMMIT",):
            db.commit()
            return 0, "00000", "", 0, hosts or b""
        if op_u in ("ROLLBACK",):
            db.rollback()
            return 0, "00000", "", 0, hosts or b""
        if op_u == "LOCK":
            # SQLite has no LOCK TABLE; treat as accepted deterministic no-op.
            return 0, "00000", "", 0, hosts or b""
        if op_u == "CALL":
            return self._exec_call(db, sql_text, hosts, in_count, out_count)
        if op_u == "UNSUPPORTED":
            return -904, "0A000", "UNSUPPORTED SQL OP", 0, hosts or b""
        if op_u == "DECLARE":
            return self._declare(cursors, sql_text)
        if op_u == "OPEN":
            return self._open(db, cursors, sql_text, hosts, in_count)
        if op_u == "FETCH":
            return self._fetch(cursors, sql_text, out_count)
        if op_u == "CLOSE":
            return self._close(cursors, sql_text)
        if op_u in ("INSERT", "UPDATE", "DELETE", "SELECT"):
            return self._exec_dml(db, op_u, sql_text, hosts, in_count, out_count)
        return -904, "0A000", f"UNSUPPORTED SQL OP {op_u}", 0, hosts or b""

    def _declare(self, cursors: Dict[str, Any], sql_text: str) -> Tuple[int, str, str, int, bytes]:
        match = DECLARE_RE.search(sql_text)
        if not match:
            return -504, "34000", "INVALID DECLARE CURSOR", 0, b""
        name = match.group(1).upper()
        body = match.group(2).strip().rstrip(";")
        body = re.sub(r":[A-Z0-9_\-]+", "?", body, flags=re.IGNORECASE)
        cursors[name] = {"sql": body, "rows": [], "pos": 0, "open": False}
        return 0, "00000", "", 0, b""

    def _open(
        self,
        db: Any,
        cursors: Dict[str, Any],
        sql_text: str,
        hosts: bytes,
        in_count: int,
    ) -> Tuple[int, str, str, int, bytes]:
        name = _cursor_name(sql_text)
        entry = cursors.get(name)
        if not entry:
            m = re.search(r"\bFOR\s+(.+)$", sql_text or "", flags=re.IGNORECASE)
            if m:
                body = re.sub(r":[A-Z0-9_\-]+", "?", m.group(1).strip().rstrip(";"), flags=re.IGNORECASE)
                entry = {"sql": body, "rows": [], "pos": 0, "open": False}
                cursors[name] = entry
            else:
                return -504, "34000", f"CURSOR {name} NOT DECLARED", 0, hosts or b""
        cursor_sql = _normalize_db2_sql(entry["sql"])
        params, err = _bind_params(cursor_sql, hosts, in_count)
        if err:
            return -313, "07001", err, 0, hosts or b""
        try:
            cur = db.connect().execute(cursor_sql, params)
            rows = cur.fetchall()
        except Exception as exc:
            return -904, "58004", str(exc)[:70], 0, hosts or b""
        entry["rows"] = rows
        entry["pos"] = 0
        entry["open"] = True
        return 0, "00000", "", len(rows), hosts or b""

    def _fetch(self, cursors: Dict[str, Any], sql_text: str, out_count: int) -> Tuple[int, str, str, int, bytes]:
        name = _cursor_name(sql_text)
        entry = cursors.get(name)
        if not entry or not entry.get("open"):
            return -501, "34000", f"CURSOR {name} NOT OPEN", 0, b""
        rows = entry.get("rows") or []
        pos = int(entry.get("pos") or 0)
        if pos >= len(rows):
            return 100, "02000", "NO DATA", 0, b""
        row = rows[pos]
        entry["pos"] = pos + 1
        values = _row_values(row)
        if out_count and len(values) < out_count:
            return -305, "22002", "FETCH COLUMN COUNT", 0, b""
        packed = pack_slots(values[: out_count or len(values)])
        return 0, "00000", "", 1, packed

    def _close(self, cursors: Dict[str, Any], sql_text: str) -> Tuple[int, str, str, int, bytes]:
        name = _cursor_name(sql_text)
        entry = cursors.get(name)
        if not entry:
            return -504, "34000", f"CURSOR {name} NOT DECLARED", 0, b""
        entry["open"] = False
        entry["rows"] = []
        entry["pos"] = 0
        return 0, "00000", "", 0, b""

    def _exec_call(
        self,
        db: Any,
        sql_text: str,
        hosts: bytes,
        in_count: int,
        out_count: int,
    ) -> Tuple[int, str, str, int, bytes]:
        """Execute a stored-procedure CALL via a registered Python/SQL routine.

        Supported deterministic form: CALL name(:in..., :out...) where `name` is a
        known routine implemented by OMF runtime (currently none app-specific) or
        where a same-named executable module is not a DB concern. For unknown
        procedures we return a clear non-success SQLCODE (-471) rather than
        fabricating success.
        """
        m = re.search(r"\bCALL\s+([A-Z0-9_]+)", sql_text or "", re.IGNORECASE)
        name = m.group(1).upper() if m else ""
        # Allow runtime-registered procedures on db object.
        registry = getattr(db, "procedures", None)
        if isinstance(registry, dict) and name in registry:
            fn = registry[name]
            in_vals = _split_host_values(hosts, in_count) if in_count else []
            try:
                out_vals = fn(in_vals, out_count)
            except Exception as exc:
                return -471, "55001", str(exc)[:70], 0, hosts or b""
            packed = _pack_host_values(out_vals or [], out_count)
            return 0, "00000", "", 0, packed
        # No registered procedure: explicit non-success.
        return -471, "55001", f"PROC {name} NOT SUPPORTED"[:70], 0, hosts or b""

    def _exec_dml(
        self,
        db: Any,
        op: str,
        sql_text: str,
        hosts: bytes,
        in_count: int,
        out_count: int,
    ) -> Tuple[int, str, str, int, bytes]:
        executable = _strip_into(sql_text)
        executable = _normalize_db2_sql(executable)
        if ":" in executable:
            return -313, "07001", "HOST VAR BINDING REQUIRED", 0, hosts or b""
        executable = executable.rstrip().rstrip(";")
        params, err = _bind_params(executable, hosts, in_count)
        if err:
            return -313, "07001", err, 0, hosts or b""
        try:
            cur = db.connect().execute(executable, params)
            if op == "SELECT":
                row = cur.fetchone()
                if row is None:
                    return 100, "02000", "NO DATA", 0, b""
                values = _row_values(row)
                if out_count and len(values) < out_count:
                    return -305, "22002", "INTO TARGET COUNT", 0, b""
                return 0, "00000", "", 1, pack_slots(values[: out_count or len(values)])
            rows = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
            db.commit()
            return 0, "00000", "", rows, hosts or b""
        except Exception as exc:
            return -904, "58004", str(exc)[:70], 0, hosts or b""


def _needs_host(sql_text: str, in_count: int) -> bool:
    if in_count > 0:
        return True
    body = sql_text or ""
    return "?" in body or bool(re.search(r":[A-Z0-9_\-]+", body, flags=re.IGNORECASE))


def _parse_meta(sql_text: str) -> Tuple[int, int, str]:
    match = META_RE.match(sql_text or "")
    if not match:
        return 0, 0, sql_text
    return int(match.group(1)), int(match.group(2)), sql_text[match.end() :].strip()


def _embedded_hosts(stmt: str) -> bytes:
    match = HOST_HEX_RE.search(stmt or "")
    if not match or not match.group(1):
        return b""
    try:
        return bytes.fromhex(match.group(1))
    except Exception:
        return b""


_FETCH_FIRST_RE = re.compile(r"\bFETCH\s+FIRST\s+(\d+)\s+ROWS?\s+ONLY\b", re.IGNORECASE)
_SYSDUMMY_RE = re.compile(
    r"\bFROM\s+(?:SYSIBM\.)?SYSDUMMY1\b(?:\s+(?!FETCH\b|WHERE\b|ORDER\b|GROUP\b|HAVING\b|FOR\b|UNION\b|WITH\b|LIMIT\b)\w+)?",
    re.IGNORECASE,
)


def _normalize_db2_sql(sql_text: str) -> str:
    """Normalize small, well-known DB2 idioms for the SQLite-backed runtime."""
    sql = sql_text or ""
    # DB2 priming/dummy table -> SQLite-compatible dummy subselect.
    if _SYSDUMMY_RE.search(sql):
        sql = _SYSDUMMY_RE.sub("FROM (SELECT 1 AS IBMREQD) AS SYSDUMMY1", sql)
    # DB2 schema-qualified table names -> SQLite unqualified names.
    # Only strip schema in table-name positions to avoid mangling alias.column refs.
    sql = re.sub(
        r"\b(FROM|JOIN|UPDATE|INTO|TABLE)\s+([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b",
        lambda m: f"{m.group(1)} {m.group(3)}",
        sql,
        flags=re.IGNORECASE,
    )
    # Strip stray COBOL sequence numbers left on END-EXEC / card edges (all DML).
    # Must run before FETCH FIRST -> LIMIT so we do not strip the LIMIT count.
    sql = re.sub(r"\s+\d{4,8}\s*$", "", sql)
    # DB2 cursor ornaments SQLite rejects (INQACCCU ACC-CURSOR, etc.).
    sql = re.sub(r"\bFOR\s+FETCH\s+ONLY\b", "", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bWITH\s+HOLD\b", "", sql, flags=re.IGNORECASE)
    # DB2 FETCH FIRST n ROWS ONLY -> SQLite LIMIT n.
    m = _FETCH_FIRST_RE.search(sql)
    if m:
        limit = m.group(1)
        sql = _FETCH_FIRST_RE.sub("", sql).rstrip().rstrip(";")
        sql = f"{sql} LIMIT {limit}"
    return sql.strip()


def _cursor_name(sql_text: str) -> str:
    tokens = (sql_text or "").upper().split()
    if not tokens:
        return ""
    if tokens[0] in ("OPEN", "FETCH", "CLOSE") and len(tokens) > 1:
        return tokens[1].strip(",")
    return tokens[0].strip(",")


def _strip_into(sql_text: str) -> str:
    return re.sub(
        r"\bINTO\s+\?(?:\s*,\s*\?)*",
        " ",
        sql_text or "",
        count=1,
        flags=re.IGNORECASE,
    )


def _bind_params(sql_text: str, hosts: bytes, in_count: int) -> Tuple[tuple, str]:
    needed = (sql_text or "").count("?")
    if needed == 0:
        return tuple(), ""
    count = in_count or needed
    if count < needed:
        return tuple(), "HOST VAR BINDING REQUIRED"
    slots = split_slots(hosts or b"")
    values = [slot_text(slots[i]) for i in range(needed)]
    if hosts is None or len(hosts) == 0:
        return tuple(), "HOST VAR BINDING REQUIRED"
    return tuple(values), ""


def _row_values(row: Any) -> List[Any]:
    if row is None:
        return []
    try:
        return list(row)
    except Exception:
        return [row]
