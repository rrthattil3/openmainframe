"""Minimal hierarchical DL/I subset over omf_ims_segments.

Supported: SCHD, GU, GN, GNP, ISRT, REPL, DLET, TERM, CHKP.
Unimplemented verbs return status II (invalid request), never blank success.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple


class DliService:
    def __init__(self, db: Any, dbd_name: str = "OMFDLI"):
        self.db = db
        self.dbd_name = dbd_name or "OMFDLI"
        self.position: Dict[int, Dict[str, Any]] = {}
        self._scheduled_psb: str = ""

    def call(
        self,
        func: str,
        seg: str = "",
        buf: bytes = b"",
        pcb: int = 1,
        parent_seg: str = "",
        key: bytes = b"",
    ) -> Tuple[str, bytes]:
        raw = (func or "").strip().upper()
        verb = raw[:4]
        # Hold-form aliases (GHU/GHN/GHNP) when called via CBLTDLI without translator
        if raw in ("GHU", "GHN", "GHNP"):
            verb = {"GHU": "GU", "GHN": "GN", "GHNP": "GNP"}[raw]
        segment = (seg or "").strip().upper()[:8]
        key_buf = key if key else b""
        if verb in ("SCHD", "TERM", "CHKP"):
            if verb == "SCHD" and key_buf:
                # Evidenced PSB name stored in key for diagnostics / future PCB binding
                self._scheduled_psb = _key_text(key_buf)
            if verb == "TERM":
                self.position.pop(pcb, None)
                self._scheduled_psb = ""
            return "  ", buf or b""
        if verb == "GU":
            return self._get_unique(pcb, segment, buf, key_buf)
        if verb == "GN":
            return self._get_next(pcb, segment, buf, under_parent=False)
        if verb == "GNP":
            return self._get_next(pcb, segment, buf, under_parent=True)
        if verb == "ISRT":
            return self._insert(pcb, segment, buf, parent_seg)
        if verb == "REPL":
            return self._replace(pcb, segment, buf)
        if verb == "DLET":
            return self._delete(pcb, segment)
        return "II", buf or b""

    def _get_unique(self, pcb: int, segment: str, buf: bytes, key: bytes = b"") -> Tuple[str, bytes]:
        if not segment:
            return "II", buf or b""
        key_text = _key_text(key)
        if key_text:
            row = self.db.fetchone(
                """
                SELECT id, parent_id, payload FROM omf_ims_segments
                WHERE dbd_name = ? AND seg_name = ?
                  AND (seq_key = ? OR payload = ? OR substr(CAST(payload AS TEXT), 1, ?) = ?)
                ORDER BY id LIMIT 1
                """,
                (self.dbd_name, segment, key_text.encode("latin-1"), key or b"", len(key_text), key_text),
            )
            if not row:
                return "GE", buf or b""
        else:
            row = self.db.fetchone(
                """
                SELECT id, parent_id, payload FROM omf_ims_segments
                WHERE dbd_name = ? AND seg_name = ?
                ORDER BY id LIMIT 1
                """,
                (self.dbd_name, segment),
            )
            if not row:
                return "GE", buf or b""
        self.position[pcb] = {"last_id": row["id"], "parent_id": row["parent_id"], "seg": segment}
        return "  ", _payload(row["payload"])

    def _get_next(self, pcb: int, segment: str, buf: bytes, under_parent: bool) -> Tuple[str, bytes]:
        if not segment:
            return "II", buf or b""
        pos = self.position.get(pcb) or {}
        last_id = int(pos.get("last_id") or 0)
        params = [self.dbd_name, segment, last_id]
        sql = """
            SELECT id, parent_id, payload FROM omf_ims_segments
            WHERE dbd_name = ? AND seg_name = ? AND id > ?
        """
        if under_parent:
            parent_id = int(pos.get("parent_id") or 0)
            if parent_id <= 0 and pos.get("seg"):
                parent_id = int(pos.get("last_id") or 0)
            sql += " AND parent_id = ?"
            params.append(parent_id)
        sql += " ORDER BY id LIMIT 1"
        row = self.db.fetchone(sql, tuple(params))
        if not row:
            return "GB", buf or b""
        self.position[pcb] = {"last_id": row["id"], "parent_id": row["parent_id"], "seg": segment}
        return "  ", _payload(row["payload"])

    def _insert(self, pcb: int, segment: str, buf: bytes, parent_seg: str) -> Tuple[str, bytes]:
        if not segment:
            return "II", buf or b""
        parent_id = 0
        if parent_seg:
            parent = self.db.fetchone(
                "SELECT id FROM omf_ims_segments WHERE dbd_name = ? AND seg_name = ? ORDER BY id DESC LIMIT 1",
                (self.dbd_name, parent_seg.strip().upper()[:8]),
            )
            parent_id = int(parent["id"]) if parent else 0
        elif pcb in self.position:
            parent_id = int(self.position[pcb].get("last_id") or 0)
        key_text = _key_text(buf)
        cur = self.db.execute(
            """
            INSERT INTO omf_ims_segments (dbd_name, seg_name, parent_id, seq_key, payload)
            VALUES (?, ?, ?, ?, ?)
            """,
            (self.dbd_name, segment, parent_id, key_text.encode("latin-1") if key_text else None, buf or b""),
        )
        self.db.commit()
        new_id = getattr(cur, "lastrowid", 0) or 0
        self.position[pcb] = {"last_id": new_id, "parent_id": parent_id, "seg": segment}
        return "  ", buf or b""

    def _replace(self, pcb: int, segment: str, buf: bytes) -> Tuple[str, bytes]:
        pos = self.position.get(pcb)
        if not pos or (segment and pos.get("seg") != segment):
            return "GE", buf or b""
        self.db.execute("UPDATE omf_ims_segments SET payload = ? WHERE id = ?", (buf or b"", pos["last_id"]))
        self.db.commit()
        return "  ", buf or b""

    def _delete(self, pcb: int, segment: str) -> Tuple[str, bytes]:
        pos = self.position.get(pcb)
        if not pos or (segment and pos.get("seg") != segment):
            return "GE", b""
        self.db.execute("DELETE FROM omf_ims_segments WHERE id = ?", (pos["last_id"],))
        self.db.commit()
        self.position.pop(pcb, None)
        return "  ", b""


def _key_text(value: bytes) -> str:
    if not value:
        return ""
    text = value.split(b"\x00", 1)[0].decode("latin-1", errors="replace").strip()
    return text


def _payload(value: Any) -> bytes:
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    return str(value).encode("latin-1", errors="replace")
