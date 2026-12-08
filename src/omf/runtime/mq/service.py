"""Durable MQ subset backed by omf_mq_queues / omf_mq_messages.

Completion and reason codes are explicit. Empty GET is MQCC_WARNING / MQRC_NO_MSG_AVAILABLE,
never silent success.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Tuple

MQCC_OK = 0
MQCC_WARNING = 1
MQCC_FAILED = 2

MQRC_NONE = 0
MQRC_HCONN_ERROR = 2018
MQRC_HOBJ_ERROR = 2019
MQRC_NO_MSG_AVAILABLE = 2033
MQRC_CONNECTION_BROKEN = 2009
MQRC_Q_MGR_NAME_ERROR = 2058
MQRC_UNKNOWN_OBJECT_NAME = 2085
MQRC_NOT_OPEN_FOR_OUTPUT = 2039
MQRC_OPTIONS_ERROR = 2046


class MqService:
    def __init__(self, db: Any):
        self.db = db
        self.connections: Dict[int, str] = {}
        self.opens: Dict[int, Dict[str, Any]] = {}
        self._next_conn = 1
        self._next_obj = 1

    def call(self, verb: str, hconn: int = 0, hobj: int = 0, queue: str = "", payload: bytes = b"") -> Tuple[int, int, int, int, bytes]:
        verb_u = (verb or "").strip().upper()
        if verb_u == "MQCONN":
            cc, reason, handle = self.mqconn(queue)
            return cc, reason, handle, 0, b""
        if verb_u == "MQDISC":
            cc, reason = self.mqdisc(hconn)
            return cc, reason, 0, 0, b""
        if verb_u == "MQOPEN":
            cc, reason, handle = self.mqopen(hconn, queue)
            return cc, reason, hconn, handle, b""
        if verb_u == "MQCLOSE":
            cc, reason = self.mqclose(hconn, hobj)
            return cc, reason, hconn, 0, b""
        if verb_u == "MQPUT":
            cc, reason = self.mqput(hconn, hobj, payload)
            return cc, reason, hconn, hobj, b""
        if verb_u == "MQPUT1":
            cc, reason = self.mqput1(hconn, queue, payload)
            return cc, reason, hconn, 0, b""
        if verb_u == "MQGET":
            cc, reason, data = self.mqget(hconn, hobj)
            return cc, reason, hconn, hobj, data
        if verb_u == "MQCMIT":
            try:
                self._promote_pending(hconn)
                self.db.commit()
                return MQCC_OK, MQRC_NONE, hconn, 0, b""
            except Exception:
                return MQCC_FAILED, MQRC_CONNECTION_BROKEN, hconn, 0, b""
        if verb_u == "MQBACK":
            try:
                self._discard_pending(hconn)
                self.db.commit()
                return MQCC_OK, MQRC_NONE, hconn, 0, b""
            except Exception:
                return MQCC_FAILED, MQRC_OPTIONS_ERROR, hconn, 0, b""
        return MQCC_FAILED, MQRC_OPTIONS_ERROR, hconn, hobj, b""

    def mqconn(self, qmgr: str) -> Tuple[int, int, int]:
        name = (qmgr or "").strip()
        if not name:
            return MQCC_FAILED, MQRC_Q_MGR_NAME_ERROR, 0
        handle = self._next_conn
        self._next_conn += 1
        self.connections[handle] = name
        return MQCC_OK, MQRC_NONE, handle

    def mqdisc(self, hconn: int) -> Tuple[int, int]:
        if hconn not in self.connections:
            return MQCC_FAILED, MQRC_HCONN_ERROR
        self._discard_pending(hconn)
        self.opens = {k: v for k, v in self.opens.items() if v.get("hconn") != hconn}
        self.connections.pop(hconn, None)
        return MQCC_OK, MQRC_NONE

    def mqopen(self, hconn: int, queue: str) -> Tuple[int, int, int]:
        if hconn not in self.connections:
            return MQCC_FAILED, MQRC_HCONN_ERROR, 0
        name = (queue or "").strip()
        if not name:
            return MQCC_FAILED, MQRC_UNKNOWN_OBJECT_NAME, 0
        self.db.execute(
            "INSERT OR IGNORE INTO omf_mq_queues (queue_name, queue_type, depth) VALUES (?, 'QLOCAL', 0)",
            (name,),
        )
        self.db.commit()
        handle = self._next_obj
        self._next_obj += 1
        self.opens[handle] = {"hconn": hconn, "queue": name}
        return MQCC_OK, MQRC_NONE, handle

    def mqclose(self, hconn: int, hobj: int) -> Tuple[int, int]:
        opened = self.opens.get(hobj)
        if not opened or opened.get("hconn") != hconn:
            return MQCC_FAILED, MQRC_HOBJ_ERROR
        self.opens.pop(hobj, None)
        return MQCC_OK, MQRC_NONE

    def mqput(self, hconn: int, hobj: int, payload: bytes) -> Tuple[int, int]:
        opened = self.opens.get(hobj)
        if hconn not in self.connections:
            return MQCC_FAILED, MQRC_HCONN_ERROR
        if not opened or opened.get("hconn") != hconn:
            return MQCC_FAILED, MQRC_HOBJ_ERROR
        self._insert(opened["queue"], payload or b"", status="PENDING", hconn=hconn)
        return MQCC_OK, MQRC_NONE

    def mqput1(self, hconn: int, queue: str, payload: bytes) -> Tuple[int, int]:
        cc, reason, hobj = self.mqopen(hconn, queue)
        if cc != MQCC_OK:
            return cc, reason
        cc, reason = self.mqput(hconn, hobj, payload)
        self.mqclose(hconn, hobj)
        return cc, reason

    def mqget(self, hconn: int, hobj: int) -> Tuple[int, int, bytes]:
        opened = self.opens.get(hobj)
        if hconn not in self.connections:
            return MQCC_FAILED, MQRC_HCONN_ERROR, b""
        if not opened or opened.get("hconn") != hconn:
            return MQCC_FAILED, MQRC_HOBJ_ERROR, b""
        row = self.db.fetchone(
            """
            SELECT msg_id, payload FROM omf_mq_messages
            WHERE queue_name = ? AND status = 'AVAILABLE'
            ORDER BY put_time, msg_id
            LIMIT 1
            """,
            (opened["queue"],),
        )
        if not row:
            return MQCC_WARNING, MQRC_NO_MSG_AVAILABLE, b""
        self.db.execute("UPDATE omf_mq_messages SET status = 'CONSUMED' WHERE msg_id = ?", (row["msg_id"],))
        self.db.execute(
            "UPDATE omf_mq_queues SET depth = CASE WHEN depth > 0 THEN depth - 1 ELSE 0 END WHERE queue_name = ?",
            (opened["queue"],),
        )
        self.db.commit()
        payload = row["payload"] or b""
        if isinstance(payload, str):
            payload = payload.encode("latin-1", errors="replace")
        return MQCC_OK, MQRC_NONE, bytes(payload)

    def _insert(self, queue: str, payload: bytes, status: str, hconn: int) -> None:
        msg_id = uuid.uuid4().hex
        self.db.execute(
            """
            INSERT INTO omf_mq_messages (msg_id, queue_name, payload, status)
            VALUES (?, ?, ?, ?)
            """,
            (msg_id, queue, payload, status),
        )
        self.db.execute(
            "INSERT OR IGNORE INTO omf_mq_queues (queue_name, queue_type, depth) VALUES (?, 'QLOCAL', 0)",
            (queue,),
        )
        if status == "AVAILABLE":
            self.db.execute("UPDATE omf_mq_queues SET depth = depth + 1 WHERE queue_name = ?", (queue,))
        self.db.commit()
        self.opens.setdefault(-hconn, {"pending": []})

    def _promote_pending(self, hconn: int) -> None:
        self.db.execute("UPDATE omf_mq_messages SET status = 'AVAILABLE' WHERE status = 'PENDING'")
        self.db.execute(
            """
            UPDATE omf_mq_queues
            SET depth = (
                SELECT COUNT(*) FROM omf_mq_messages
                WHERE omf_mq_messages.queue_name = omf_mq_queues.queue_name
                  AND omf_mq_messages.status = 'AVAILABLE'
            )
            """
        )
        self.db.commit()

    def _discard_pending(self, hconn: int) -> None:
        self.db.execute("DELETE FROM omf_mq_messages WHERE status = 'PENDING'")
        self.db.commit()
