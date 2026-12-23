"""Python CICS Transaction Host servicing CICS bridge commands and terminal sessions."""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from omf.model.air import AIRModel
from omf.runtime.datasets.manager import DatasetManager

# OMF-CICS-FLAGS bits (translator → bridge → host).
FLAG_READ_UPDATE = 1
FLAG_IMPLICIT_RID = 2
FLAG_READ_GTEQ = 4
FLAG_BROWSE_EQUAL = 8
FLAG_SEND_DATAONLY = 1  # SEND MAP ... DATAONLY
FLAG_SEND_ERASE = 2  # SEND MAP ... ERASE / ERASEAUP
FLAG_SEND_FRSET = 4  # SEND MAP ... FRSET
FLAG_TSQ_REWRITE = 1  # WRITEQ TS ... REWRITE
FLAG_TSQ_NEXT = 2  # READQ TS ... NEXT


@dataclass
class CicsInputState:
    """Session-scoped terminal input metadata for generic RECEIVE MAP compatibility."""

    data: bytes = b""
    map_name: str = ""
    mapset_name: str = ""
    consumed: bool = False
    source: str = ""  # "map" | "text" | "none"


@dataclass
class CicsSessionState:
    session_id: str
    active_transaction: Optional[str] = None
    next_transaction: Optional[str] = None
    commarea: bytes = b""
    last_sent_map: Optional[str] = None
    last_sent_mapset: Optional[str] = None
    last_sent_data: bytes = b""
    # FLAG_SEND_* options of the last SEND MAP (DATAONLY / ERASE / FRSET).
    last_sent_send_flags: int = 0
    last_sent_text: str = ""
    last_received_data: bytes = b""
    input_state: CicsInputState = field(default_factory=CicsInputState)
    browse_cursors: Dict[str, Tuple[int, List[Tuple[str, bytes]]]] = field(default_factory=dict)
    # Per-DSN current record after READ UPDATE (DELETE/REWRITE without RIDFLD).
    file_records: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    sql_cursors: Dict[str, Any] = field(default_factory=dict)
    # Internal-reader (JOBS) JCL lines until /*EOF.
    intrdr_buffer: List[str] = field(default_factory=list)
    last_resp: int = 0
    last_resp2: int = 0
    last_abend: Optional[str] = None
    last_message: str = ""
    containers: Dict[str, bytes] = field(default_factory=dict)
    program_depth: int = 0
    pending_xctl: Optional[str] = None
    # Async RUN TRANSID / FETCH ANY (sync-completed child model).
    pending_run: Optional[Dict[str, str]] = None
    completed_children: List[Dict[str, Any]] = field(default_factory=list)
    child_seq: int = 0
    not_run: List[Dict[str, str]] = field(default_factory=list)
    ran_screens: List[str] = field(default_factory=list)
    ran_codes: List[str] = field(default_factory=list)
    ran_records: List[str] = field(default_factory=list)
    uctranst: int = 0


class CicsHost:
    """CICS host handling program control, VSAM file control, BMS terminal I/O, and TDQs."""

    def __init__(
        self,
        air: AIRModel,
        dataset_manager: DatasetManager,
        host: str = "127.0.0.1",
        port: int = 29876,
        jes_submit_callback: Optional[Callable[[str], None]] = None,
        build_dir: Optional[Path] = None,
        base_dir: Optional[Path] = None,
        config: Optional[Any] = None,
    ):
        self.air = air
        self.dataset_manager = dataset_manager
        self.host = host
        self.port = port
        self.jes_submit_callback = jes_submit_callback
        self.build_dir = Path(build_dir) if build_dir else (Path(base_dir or os.getcwd()) / ".omf" / "build")
        self.base_dir = Path(base_dir) if base_dir else Path(os.getcwd())
        self.config = config

        self.server_sock: Optional[socket.socket] = None
        self.is_running = False
        self._thread: Optional[threading.Thread] = None
        self._exec_lock = threading.RLock()
        self._current_session_id: Optional[str] = None
        self._current_request_id: Optional[str] = None

        self.sessions: Dict[str, CicsSessionState] = {}
        # Temporary storage queues, shared by all sessions of this region and
        # lost when it stops (MAIN storage). _ts_next is the last item read.
        self._ts_queues: Dict[str, List[bytes]] = {}
        self._ts_next: Dict[str, int] = {}
        self._tls = threading.local()
        self._ddl_applied = False
        # Process-lifetime cache of GnuCOBOL program modules (path → CDLL).
        # Reloading the same .dylib/.so with RTLD_GLOBAL each request corrupts libcob heap.
        self._cobol_modules: Dict[str, Any] = {}
        # Programs currently on the native call stack (never CANCEL these).
        self._active_programs: Dict[str, int] = {}
        self._default_session = self._get_or_create_session("default")
        from omf.runtime.ims.dli import DliService
        from omf.runtime.mq.service import MqService

        self.mq_service = MqService(dataset_manager.db)
        self.dli_service = DliService(dataset_manager.db)

        # Backward-compatible aliases for legacy single-session callers/tests
        self._sync_legacy_aliases(self._default_session)

    # ---------- session helpers ----------
    def _get_or_create_session(self, session_id: Optional[str]) -> CicsSessionState:
        sid = (session_id or "default").strip() or "default"
        if sid not in self.sessions:
            self.sessions[sid] = CicsSessionState(session_id=sid)
        return self.sessions[sid]

    def _sync_legacy_aliases(self, s: CicsSessionState) -> None:
        self.active_transaction = s.active_transaction
        self.next_transaction = s.next_transaction
        self.commarea = s.commarea
        self.terminal_screen = {}
        self.last_sent_map = s.last_sent_map
        self.last_sent_mapset = s.last_sent_mapset
        self.last_sent_data = s.last_sent_data
        self.last_sent_text = s.last_sent_text
        self.last_received_data = s.last_received_data
        self.browse_cursors = s.browse_cursors

    @staticmethod
    def _terminal_id_for_session(s: CicsSessionState) -> str:
        """Stable 4-char EIBTRMID derived from session id (generic, not app-specific)."""
        raw = (getattr(s, "session_id", None) or "T001").replace("-", "").upper()
        if not raw:
            return "T001"
        # Prefer alphanumeric; fall back to T + last 3 hex chars
        alnum = "".join(ch for ch in raw if ch.isalnum())
        if len(alnum) >= 4:
            return alnum[:4]
        return ("T" + (alnum or "001"))[:4].ljust(4, "0")

    def _format_cics_time_buffer(self, cmd_u: str, arg1: str, arg2: str, length: int) -> bytes:
        """Build ASKTIME/FORMATTIME response bytes for the COBOL INTO/target buffer."""
        from omf.runtime.encoding import pack_comp3

        now = time.localtime()
        kind = (arg1 or "").strip().upper()
        sep = (arg2 or "").strip()[:1]

        if "ASKTIME" in cmd_u:
            # CICS ABSTIME: packed decimal milliseconds since 1900-01-01.
            # For local verification we pack YYYYMMDDHHMMSS as COMP-3 (sufficient for FORMATTIME apps
            # that only need ASKTIME to succeed before a separate FORMATTIME of wall-clock time).
            stamp = int(time.strftime("%Y%m%d%H%M%S", now))
            size = length if length and length > 0 else 8
            return pack_comp3(stamp, size)

        # FORMATTIME — ARG1 names the output form; ARG2 is the separator
        # (blank = none, matching CICS when DATESEP/TIMESEP is not coded)
        if kind in ("MMDDYY", "DATE"):
            s = sep
            text = time.strftime(f"%m{s}%d{s}%y", now)
        elif kind == "DDMMYY":
            s = sep
            text = time.strftime(f"%d{s}%m{s}%y", now)
        elif kind == "YYMMDD":
            s = sep
            text = time.strftime(f"%y{s}%m{s}%d", now)
        elif kind == "YYYYMMDD":
            s = sep
            text = time.strftime(f"%Y{s}%m{s}%d", now)
        elif kind == "YYDDD":
            text = time.strftime("%y%j", now)
        elif kind == "TIME":
            s = sep
            text = time.strftime(f"%H{s}%M{s}%S", now)
        elif kind == "DAYOFWEEK":
            # COBOL often expects PIC S9(1)/S9(4); return ASCII digit as text padded
            text = str((now.tm_wday + 1) % 7 + 1)  # rough 1-7
        elif kind == "DAYOFMONTH":
            text = f"{now.tm_mday:02d}"
        elif kind == "MONTHOFYEAR":
            text = f"{now.tm_mon:02d}"
        elif kind == "YEAR":
            text = f"{now.tm_year:04d}"
        else:
            # Unknown / empty kind: return full stamp for diagnostics
            text = time.strftime("%Y%m%d%H%M%S", now)

        # CICS stores only the formatted characters; bytes of a longer target
        # are left as they were (MMDDYY into PIC 9(8) sets the first 6 only).
        raw = text.encode("latin-1", errors="replace")
        if length and length > 0:
            return raw[:length]
        return raw

    def start(self) -> int:
        """Starts CICS host server on background thread, returns bound port."""
        self._ensure_native_bridge_for_process()
        self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_sock.bind((self.host, self.port))
        self.server_sock.listen(20)
        self.port = self.server_sock.getsockname()[1]
        self.is_running = True

        self._thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self.is_running = False
        if self.server_sock:
            try:
                self.server_sock.close()
            except Exception:
                pass

    def _listen_loop(self) -> None:
        assert self.server_sock is not None
        while self.is_running:
            try:
                client_sock, _ = self.server_sock.accept()
                t = threading.Thread(target=self._handle_client, args=(client_sock,), daemon=True)
                t.start()
            except Exception:
                break

    def _handle_client(self, sock: socket.socket) -> None:
        with sock:
            try:
                f = sock.makefile("r", encoding="latin-1", newline="\n")
                self._tls.inbound = f
                while self.is_running:
                    line = f.readline()
                    if not line:
                        break
                    line = line.strip("\r\n")
                    if not line:
                        continue

                    # Terminal session protocol (JSON line)
                    if line.startswith("{") and '"type"' in line and '"term"' in line:
                        resp_obj = self._handle_terminal_request(line)
                        sock.sendall((json.dumps(resp_obj) + "\n").encode("utf-8"))
                        continue

                    # Native CICS/SQL/MQ/DLI bridge protocol (pipe-delimited)
                    parts = line.split("|")
                    cmd0 = parts[0].upper().strip() if parts else ""

                    # OMFDLI wire format is 6 fields (OMFDLI|func|seg|hex|pcb|key).
                    # Must be handled before the 7-field CICS gate or SCHD hangs on recv.
                    if cmd0 == "OMFDLI":
                        reply = self._handle_dli_line(parts)
                        sock.sendall(reply.encode("latin-1"))
                        continue

                    if len(parts) < 7:
                        if cmd0 == "OMFSQL":
                            err_sqlca = build_sqlca_bytes(sqlcode=-904, sqlstate="58004", sqlerrmc="MALFORMED OMFSQL REQUEST")
                            reply = f"-904|0|{len(err_sqlca)}|{err_sqlca.hex().upper()}|\n"
                            try:
                                sock.sendall(reply.encode("latin-1"))
                            except Exception:
                                pass
                        continue

                    cmd = cmd0
                    arg1 = parts[1].strip()
                    arg2 = parts[2].strip()
                    flags = int(parts[3]) if parts[3] else 0
                    length = int(parts[4]) if parts[4] else 0
                    hex_data = parts[5].strip()
                    hex_key = parts[6].strip()

                    if cmd == "OMFSQL":
                        op = arg1
                        try:
                            stmt = bytes.fromhex(arg2).decode("latin-1", errors="replace") if arg2 else ""
                        except Exception:
                            stmt = arg2
                        try:
                            in_sqlca = bytes.fromhex(hex_key) if hex_key else b""
                        except Exception:
                            in_sqlca = b""
                        try:
                            hosts = bytes.fromhex(hex_data) if hex_data else b""
                        except Exception:
                            hosts = b""
                        resp, resp2, ret_len, out_sqlca, out_hosts = self.process_sql_command(
                            op, stmt, in_sqlca, session_id=self._current_session_id, hosts=hosts
                        )
                        reply = (
                            f"{resp}|{resp2}|{ret_len}|{(out_sqlca or b'').hex().upper()}|"
                            f"{(out_hosts or b'').hex().upper()}\n"
                        )
                        sock.sendall(reply.encode("latin-1"))
                        continue

                    if cmd == "OMFMQ":
                        reply = self._handle_mq_line(parts)
                        sock.sendall(reply.encode("latin-1"))
                        continue

                    raw_data = bytes.fromhex(hex_data) if hex_data else b""
                    raw_key = bytes.fromhex(hex_key) if hex_key else b""

                    resp, resp2, ret_len, out_data, out_key = self.process_command(
                        cmd, arg1, arg2, flags, length, raw_data, raw_key, session_id=self._current_session_id
                    )

                    out_hex_data = out_data.hex().upper() if out_data else ""
                    out_hex_key = out_key.hex().upper() if out_key else ""
                    reply = f"{resp}|{resp2}|{ret_len}|{out_hex_data}|{out_hex_key}\n"
                    sock.sendall(reply.encode("latin-1"))
            except Exception:
                return
            finally:
                self._tls.inbound = None

    def _note_not_run(self, session: CicsSessionState, kind: str, statement: str, reason: str) -> None:
        session.not_run.append({
            "kind": kind,
            "statement": (statement or "")[:240],
            "reason": (reason or "")[:240],
        })

    def _note_code(self, session: CicsSessionState, code: str) -> None:
        text = str(code)
        if text and text not in session.ran_codes:
            session.ran_codes.append(text)

    # ---------- input-state / trace helpers ----------
    def _cics_trace_enabled(self) -> bool:
        val = os.environ.get("OMF_CICS_TRACE", "").strip().lower()
        return val not in ("", "0", "false", "no", "off")

    def _cics_trace_path(self) -> Optional[Path]:
        val = os.environ.get("OMF_CICS_TRACE", "").strip()
        if val.lower().startswith("jsonl:"):
            p = val.split(":", 1)[1].strip()
            if p:
                return Path(p)
        if self._cics_trace_enabled():
            return self.base_dir / ".omf" / "reports" / "traces" / "cics-trace.jsonl"
        return None

    def _cics_trace(self, session: CicsSessionState, **fields: Any) -> None:
        if not self._cics_trace_enabled():
            return
        payload = {
            "ts": time.time(),
            "request_id": self._current_request_id or "",
            "session_id": session.session_id,
            "trans": session.active_transaction or "",
            "next_trans": session.next_transaction or "",
            "last_sent_map": session.last_sent_map or "",
            "last_sent_mapset": session.last_sent_mapset or "",
            "input_map": session.input_state.map_name,
            "input_mapset": session.input_state.mapset_name,
            "input_consumed": session.input_state.consumed,
            "input_len": len(session.input_state.data or b""),
            "input_hex_preview": (session.input_state.data or b"")[:64].hex().upper(),
            # Mid-slice covers typical first input field after COMPANY (e.g. CUSTNO L/A/I at 72–84).
            "input_hex_mid": (
                (session.input_state.data or b"")[72:85].hex().upper()
                if len(session.input_state.data or b"") >= 85
                else ""
            ),
        }
        payload.update(fields)
        try:
            line = json.dumps(payload, sort_keys=True)
            print("[OMF-CICS-TRACE] " + line, flush=True)
            path = self._cics_trace_path()
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except Exception:
            pass

    @staticmethod
    def _norm_map_name(value: Optional[str]) -> str:
        return str(value or "").strip().upper()

    def _set_input_state(
        self,
        session: CicsSessionState,
        data: bytes,
        map_name: str = "",
        mapset_name: str = "",
        consumed: bool = False,
        source: str = "",
    ) -> None:
        session.input_state = CicsInputState(
            data=data or b"",
            map_name=self._norm_map_name(map_name),
            mapset_name=self._norm_map_name(mapset_name),
            consumed=bool(consumed),
            source=str(source or ""),
        )
        session.last_received_data = session.input_state.data

    def _invalidate_input_state(self, session: CicsSessionState, reason: str = "") -> None:
        if session.input_state.data or not session.input_state.consumed:
            self._cics_trace(session, event="invalidate_input", reason=reason)
        self._set_input_state(session, b"", "", "", consumed=True, source="none")

    def _mark_input_consumed(self, session: CicsSessionState) -> None:
        session.input_state.consumed = True
        session.last_received_data = session.input_state.data

    def _receive_map_compatible(self, session: CicsSessionState, req_map: str, req_mapset: str) -> bool:
        st = session.input_state
        if st.consumed or st.source != "map":
            return False
        req_map_n = self._norm_map_name(req_map)
        req_mapset_n = self._norm_map_name(req_mapset)
        # If RECEIVE MAP specifies a map/mapset, require it to match captured input context.
        if req_map_n and st.map_name and req_map_n != st.map_name:
            return False
        if req_mapset_n and st.mapset_name and req_mapset_n != st.mapset_name:
            return False
        # Input must correspond to the currently displayed sent map context.
        sent_map = self._norm_map_name(session.last_sent_map)
        sent_mapset = self._norm_map_name(session.last_sent_mapset)
        if st.map_name and sent_map and st.map_name != sent_map:
            return False
        if st.mapset_name and sent_mapset and st.mapset_name != sent_mapset:
            return False
        if req_map_n and sent_map and req_map_n != sent_map:
            return False
        if req_mapset_n and sent_mapset and req_mapset_n != sent_mapset:
            return False
        return True

    # ---------- terminal session protocol ----------
    def _handle_terminal_request(self, line: str) -> Dict[str, Any]:
        try:
            req = json.loads(line)
        except Exception:
            return {"ok": False, "error": "invalid_json"}

        action = (req.get("action") or "").lower()
        session_id = req.get("session_id") or str(uuid.uuid4())
        s = self._get_or_create_session(session_id)

        request_id = str(req.get("request_id") or uuid.uuid4())
        if action in ("attach", "init"):
            trans_id = (req.get("trans_id") or s.next_transaction or s.active_transaction or "").upper()
            self._sync_legacy_aliases(s)
            return {"ok": True, "session_id": session_id, "request_id": request_id, "state": self._session_state_payload(s, trans_id)}

        if action == "run":
            request_id = str(req.get("request_id") or uuid.uuid4())
            trans_id = (req.get("trans_id") or s.next_transaction or s.active_transaction or "").upper()
            aid_hex = (req.get("aid") or "7D").strip() or "7D"
            try:
                aid = bytes.fromhex(aid_hex)
            except Exception:
                aid = b"\x7d"
            input_hex = req.get("input_hex") or ""
            try:
                input_data = bytes.fromhex(input_hex) if input_hex else b""
            except Exception:
                input_data = b""
            # Capture input with the screen context the user responded to.
            sent_map = self._norm_map_name(s.last_sent_map)
            sent_mapset = self._norm_map_name(s.last_sent_mapset)
            source = "map" if sent_map or sent_mapset else "none"
            self._set_input_state(
                s,
                input_data,
                map_name=sent_map,
                mapset_name=sent_mapset,
                consumed=False,
                source=source,
            )
            self._cics_trace(s, event="term.request", request_id=request_id, trans_id=trans_id, aid=aid_hex, input_hex_len=len(input_hex))
            # Execute serialized; host owns dispatch/coordination
            with self._exec_lock:
                self._current_session_id = session_id
                self._current_request_id = request_id
                try:
                    result = self.execute_transaction_for_session(session_id, trans_id, aid=aid)
                finally:
                    self._current_session_id = None
                    self._current_request_id = None
            self._sync_legacy_aliases(s)
            state = result.get("state") or {}
            self._cics_trace(
                s,
                event="term.response",
                request_id=request_id,
                trans_id=trans_id,
                resp=state.get("resp"),
                resp2=state.get("resp2"),
                abend=state.get("abend"),
                next_trans=state.get("next_trans"),
                last_sent_map=state.get("last_sent_map"),
                last_sent_mapset=state.get("last_sent_mapset"),
                error=result.get("error"),
            )
            return {"ok": True, "session_id": session_id, "request_id": request_id, **result}

        if action == "state":
            trans_id = (req.get("trans_id") or s.next_transaction or s.active_transaction or "").upper()
            self._sync_legacy_aliases(s)
            return {"ok": True, "session_id": session_id, "request_id": request_id, "state": self._session_state_payload(s, trans_id)}

        return {"ok": False, "error": "unsupported_action", "action": action, "request_id": request_id}

    def _session_state_payload(self, s: CicsSessionState, trans_id: str = "") -> Dict[str, Any]:
        return {
            "trans_id": (trans_id or s.active_transaction or s.next_transaction or "").upper(),
            "next_trans": (s.next_transaction or "").upper(),
            "last_sent_map": s.last_sent_map or "",
            "last_sent_mapset": s.last_sent_mapset or "",
            "last_sent_data_hex": (s.last_sent_data or b"").hex().upper(),
            "last_sent_dataonly": bool(s.last_sent_send_flags & FLAG_SEND_DATAONLY),
            "last_sent_erase": bool(s.last_sent_send_flags & FLAG_SEND_ERASE),
            "last_sent_frset": bool(s.last_sent_send_flags & FLAG_SEND_FRSET),
            "last_sent_text": s.last_sent_text or "",
            "commarea_hex": (s.commarea or b"").hex().upper(),
            "resp": s.last_resp,
            "resp2": s.last_resp2,
            "abend": s.last_abend or "",
            "message": s.last_message or "",
            "input_map": s.input_state.map_name or "",
            "input_mapset": s.input_state.mapset_name or "",
            "input_consumed": bool(s.input_state.consumed),
            "input_source": s.input_state.source or "",
            "not_run": list(s.not_run),
            "ran_screens": list(s.ran_screens),
            "ran_codes": list(s.ran_codes),
            "ran_records": list(s.ran_records),
        }

    # ---------- execution (host-owned, serialized in M1) ----------
    def execute_transaction_for_session(self, session_id: str, trans_id: str, aid: bytes = b"\x7d") -> Dict[str, Any]:
        s = self._get_or_create_session(session_id)
        trans_id = (trans_id or s.next_transaction or "").upper()
        tx_info = self.air.transactions.get(trans_id)
        if not tx_info:
            s.last_abend = "PGMIDERR"
            s.last_message = f"TRANSACTION '{trans_id}' NOT FOUND IN CICS CSD"
            s.next_transaction = None
            return {"state": self._session_state_payload(s, trans_id), "error": s.last_message}

        pgm_name = (tx_info.program_name or "").upper()
        mod_file = self._resolve_program_module(pgm_name)
        if not mod_file or not mod_file.is_file():
            s.last_abend = "PGMIDERR"
            s.last_message = f"PROGRAM '{pgm_name}' NOT COMPILED IN {self.build_dir}"
            s.next_transaction = None
            return {"state": self._session_state_payload(s, trans_id), "error": s.last_message}

        s.active_transaction = trans_id
        s.next_transaction = None
        s.last_abend = None
        s.last_message = ""

        # Prepare DFHEIBLK and COMMAREA (layout matches runtime/copybooks/DFHEIBLK.cpy)
        # EIBTIME(4)+EIBDATE(4)+EIBTRNID(4)+EIBTASKN(4)+EIBTRMID(4)+DFHEIGDI(2)+
        # EIBCPOSN(2)+EIBCALEN(2)+EIBAID(1)...
        eib = bytearray(85)
        if aid:
            eib[26] = aid[0]
        calen = len(s.commarea)
        eib[24] = (calen >> 8) & 0xFF
        eib[25] = calen & 0xFF
        # EIBTRNID at offset 8
        tid = trans_id.encode("latin-1", errors="ignore")[:4].ljust(4, b" ")
        eib[8:12] = tid
        # Legacy write retained for binaries compiled against older offset assumptions
        eib[14:18] = tid
        # EIBTRMID at offset 16 — stable 4-char terminal id (session-derived)
        term_id = self._terminal_id_for_session(s)
        eib[16:20] = term_id.encode("latin-1", errors="ignore")[:4].ljust(4, b" ")

        import ctypes

        eib_buf = ctypes.create_string_buffer(bytes(eib), 85)
        comm_len = max(len(s.commarea), 500)
        comm_buf = ctypes.create_string_buffer(s.commarea.ljust(comm_len, b"\x00"), comm_len)

        try:
            # Ensure bridge points to this host instance
            self._ensure_native_bridge_for_process()
            mod = self._load_program_module(mod_file)
            fn = getattr(mod, pgm_name, None)
            if fn is None:
                # try lowercase
                fn = getattr(mod, pgm_name.lower(), None)
            if fn is None:
                raise RuntimeError(f"Entry point '{pgm_name}' not found in module")
            prev_commarea = s.commarea
            self._invoke_with_fresh_storage(mod, pgm_name, fn, eib_buf, comm_buf)
            if s.commarea is prev_commarea:
                s.commarea = bytes(comm_buf.raw).rstrip(b"\x00")
        except Exception as e:
            s.last_abend = "ABEND"
            s.last_message = f"ABEND/EXCEPTION IN {pgm_name}: {str(e)[:120]}"
            self._invalidate_input_state(s, reason="abend")
            return {"state": self._session_state_payload(s, trans_id), "error": s.last_message}

        drained = self.drain_program_transfers(session_id)
        if drained.get("error"):
            return drained
        return {"state": self._session_state_payload(s, s.next_transaction or trans_id)}

    def drain_program_transfers(self, session_id: str) -> Dict[str, Any]:
        """Invoke XCTL targets by program module. Does not look up a transaction id."""
        s = self._get_or_create_session(session_id)
        while s.pending_xctl:
            target = s.pending_xctl
            s.pending_xctl = None
            if s.program_depth >= 32:
                self._note_not_run(s, "cics", f"XCTL {target}", "program control depth exceeded 32")
                s.last_resp, s.last_resp2 = 16, 0
                s.last_abend = "PGMIDERR"
                self._invalidate_input_state(s, reason="xctl_depth")
                return {"state": self._session_state_payload(s, s.active_transaction or ""), "error": "program control depth exceeded"}
            mod = self._resolve_program_module(target)
            if not mod:
                self._note_not_run(s, "cics", f"XCTL {target}", "PGMIDERR")
                s.last_abend = "PGMIDERR"
                s.last_resp, s.last_resp2 = 27, 0
                s.last_message = f"PROGRAM '{target}' NOT COMPILED IN {self.build_dir}"
                self._invalidate_input_state(s, reason="xctl_pgmiderr")
                return {"state": self._session_state_payload(s, s.active_transaction or ""), "error": s.last_message}
            s.program_depth += 1
            try:
                self._call_program_module(target, mod, s)
            except Exception as exc:
                s.last_abend = "ABEND"
                s.last_message = f"ABEND/EXCEPTION IN {target}: {str(exc)[:120]}"
                self._note_not_run(s, "cics", target, s.last_message)
                self._invalidate_input_state(s, reason="xctl_abend")
                return {"state": self._session_state_payload(s, s.active_transaction or ""), "error": s.last_message}
            finally:
                s.program_depth -= 1
        return {"state": self._session_state_payload(s, s.next_transaction or s.active_transaction or "")}

    def _call_program_module(self, pgm_name: str, mod_file: Path, session: CicsSessionState) -> None:
        import ctypes

        prev_commarea = session.commarea
        eib = bytearray(85)
        calen = len(session.commarea)
        eib[24] = (calen >> 8) & 0xFF
        eib[25] = calen & 0xFF
        eib_buf = ctypes.create_string_buffer(bytes(eib), 85)
        comm_len = max(len(session.commarea), 500)
        comm_buf = ctypes.create_string_buffer(session.commarea.ljust(comm_len, b"\x00"), comm_len)
        self._ensure_native_bridge_for_process()
        mod = self._load_program_module(mod_file)
        fn = getattr(mod, pgm_name, None) or getattr(mod, pgm_name.lower(), None)
        if fn is None:
            raise RuntimeError(f"Entry point '{pgm_name}' not found in module")
        self._invoke_with_fresh_storage(mod, pgm_name, fn, eib_buf, comm_buf)
        # If RETURN/XCTL/LINK command handlers already updated commarea, trust them.
        # Clobbering here breaks pseudo-conversational programs that RETURN a WS
        # commarea different from DFHCOMMAREA (EF-4 double-enter).
        if session.commarea is prev_commarea:
            session.commarea = bytes(comm_buf.raw).rstrip(b"\x00")

    def _container_key(self, name: str, channel: str) -> str:
        container = (name or "").strip().upper()
        chan = (channel or "").strip().upper()
        if chan:
            return f"{chan}/{container}"
        return container

    def _prepare_program_transfer(self, session: CicsSessionState, program: str) -> Tuple[int, int]:
        name = (program or "").strip().upper()
        if not name:
            self._note_not_run(session, "cics", "LINK/XCTL", "missing program name")
            session.last_abend = "PGMIDERR"
            return 27, 0
        if session.program_depth >= 32:
            self._note_not_run(session, "cics", f"LINK/XCTL {name}", "program control depth exceeded 32")
            return 16, 0
        mod = self._resolve_program_module(name)
        if not mod:
            self._note_not_run(session, "cics", f"LINK/XCTL {name}", "PGMIDERR")
            session.last_abend = "PGMIDERR"
            session.last_message = f"PROGRAM '{name}' NOT COMPILED IN {self.build_dir}"
            return 27, 0
        return 0, 0

    def _resolve_program_module(self, pgm_name: str) -> Optional[Path]:
        name = (pgm_name or "").upper()
        candidates = [self.build_dir / f"{name}.so", self.build_dir / f"{name}.dylib", self.build_dir / name]
        for c in candidates:
            if c.is_file():
                return c
        return None

    def _invoke_with_fresh_storage(self, mod: Any, pgm_name: str, fn: Any, eib_buf: Any, comm_buf: Any) -> None:
        """Run a program entry with CICS task semantics for WORKING-STORAGE.

        CICS gives every task (and every LINK/XCTL) a fresh copy of WORKING-STORAGE.
        Modules are cached per process, so without a CANCEL a pseudo-conversational
        program would see switches left over from its previous task. ``cob_cancel``
        makes GnuCOBOL re-initialise WORKING-STORAGE on the next entry. A program
        already on the call stack (recursive LINK) is not cancelled.
        """
        key = (pgm_name or "").upper()
        if not self._active_programs.get(key):
            cancel = getattr(mod, "cob_cancel", None)
            if cancel is not None:
                try:
                    import ctypes

                    cancel.argtypes = [ctypes.c_char_p]
                    cancel.restype = None
                    cancel(key.encode("latin-1"))
                except Exception:
                    pass
        self._active_programs[key] = self._active_programs.get(key, 0) + 1
        try:
            fn(eib_buf, comm_buf)
        finally:
            self._active_programs[key] -= 1
            if self._active_programs[key] <= 0:
                self._active_programs.pop(key, None)

    def _load_program_module(self, mod_file: Path) -> Any:
        """Load a GnuCOBOL program module once per process; reuse the CDLL handle."""
        import ctypes

        key = str(Path(mod_file).resolve())
        cached = self._cobol_modules.get(key)
        if cached is not None:
            return cached
        mod = ctypes.CDLL(key, mode=getattr(ctypes, "RTLD_GLOBAL", 0))
        self._cobol_modules[key] = mod
        return mod

    def _ensure_native_bridge_for_process(self) -> None:
        """Best-effort: initialize bridge in current process to target this host."""
        try:
            bdir = str(self.build_dir)
            cur = os.environ.get("COB_LIBRARY_PATH", "")
            parts = [p for p in cur.split(os.pathsep) if p]
            if bdir not in parts:
                os.environ["COB_LIBRARY_PATH"] = os.pathsep.join([bdir] + parts) if parts else bdir
            self._ensure_darwin_module_aliases()
        except Exception:
            pass

    def _ensure_darwin_module_aliases(self) -> None:
        """Best-effort .so/.dylib compatibility for GnuCOBOL dynamic CALL on macOS."""
        if platform.system().lower() != "darwin":
            return
        try:
            for p in self.build_dir.glob("*.so"):
                if not p.is_file():
                    continue
                alt = p.with_suffix(".dylib")
                if not alt.exists():
                    shutil.copy2(p, alt)
        except Exception:
            pass
        try:
            import ctypes
            # init libcob if available
            import glob
            for pattern in ("/opt/homebrew/**/libcob.dylib", "/usr/local/lib/libcob*", "/usr/lib/libcob*", "/usr/lib/*/libcob*"):
                for cand in glob.glob(pattern, recursive=True):
                    try:
                        libcob = ctypes.CDLL(cand, mode=getattr(ctypes, "RTLD_GLOBAL", 0))
                        getattr(libcob, "cob_init", lambda x, y: None)(0, None)
                        raise StopIteration
                    except StopIteration:
                        raise
                    except Exception:
                        continue
        except StopIteration:
            pass
        except Exception:
            pass

        try:
            import ctypes
            ext = "dylib" if platform.system().lower() == "darwin" else ("dll" if platform.system().lower() == "windows" else "so")
            libname = f"libomfbridge.{ext}" if ext != "dll" else "omfbridge.dll"
            bridge_path = self.build_dir / libname
            if not bridge_path.exists():
                # fallback to legacy names/locations
                alt = self.build_dir / f"libomfbridge.{ 'so' if ext=='dll' else ext }"
                if alt.exists():
                    bridge_path = alt
            if bridge_path.exists():
                bridge = ctypes.CDLL(str(bridge_path), mode=getattr(ctypes, "RTLD_GLOBAL", 0))
                init_fn = getattr(bridge, "omf_bridge_init", None)
                if init_fn:
                    init_fn(str(self.host).encode("utf-8"), int(self.port))
        except Exception:
            pass

    # ---------- bridge command handling ----------
    def process_command(
        self,
        cmd: str,
        arg1: str,
        arg2: str,
        flags: int,
        length: int,
        data: bytes,
        key: bytes,
        session_id: Optional[str] = None,
    ) -> Tuple[int, int, int, bytes, bytes]:
        """Dispatches CICS command and returns (resp, resp2, ret_len, out_data, out_key)."""
        s = self._get_or_create_session(session_id or self._current_session_id or "default")
        cmd_u = (cmd or "").upper()

        # SEND TEXT
        if "SEND" in cmd_u and "TEXT" in cmd_u:
            s.last_sent_map = None
            s.last_sent_mapset = None
            s.last_sent_text = data.decode("latin-1", errors="replace")
            s.last_sent_data = data
            # Text screen is not a BMS map receive context; invalidate map-based input.
            if s.input_state.source == "map" and not s.input_state.consumed:
                self._invalidate_input_state(s, reason="send_text")
            s.last_resp, s.last_resp2 = 0, 0
            self._cics_trace(s, event="send_text", resp=0)
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # SEND MAP
        if "SEND" in cmd_u and "MAP" in cmd_u:
            s.last_sent_map = arg1
            s.last_sent_mapset = arg2
            s.last_sent_text = ""
            s.last_sent_data = data
            s.last_sent_send_flags = int(flags or 0) & 7
            if arg1:
                s.ran_screens.append(arg1.strip().upper())
            # Screen context changed; compatibility check will reject stale wrong-map input.
            # Do not destroy unconsumed input here - a program may RECEIVE MAP in the same task.
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._cics_trace(s, event="send_map", map=self._norm_map_name(arg1), mapset=self._norm_map_name(arg2), resp=0)
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # RECEIVE MAP returns the packed input buffer, never the last sent map.
        if "RECEIVE" in cmd_u and "MAP" in cmd_u:
            compatible = self._receive_map_compatible(s, arg1, arg2)
            self._cics_trace(
                s,
                event="receive_map",
                req_map=self._norm_map_name(arg1),
                req_mapset=self._norm_map_name(arg2),
                compatible=compatible,
            )
            if not compatible:
                s.last_resp, s.last_resp2 = 36, 0  # MAPFAIL
                self._note_code(s, "36")
                self._note_not_run(
                    s,
                    "cics",
                    f"RECEIVE MAP {self._norm_map_name(arg1)} {self._norm_map_name(arg2)}".strip(),
                    "MAPFAIL: no compatible terminal input for active map context",
                )
                # Clear INTO buffer deterministically; do not leave stale bytes for programs that ignore RESP.
                clear_len = length if length and length > 0 else 0
                cleared = (b" " * clear_len) if clear_len else b""
                self._sync_legacy_aliases(s)
                return (36, 0, clear_len, cleared, b"")
            ret_data = s.input_state.data or b""
            if length and len(ret_data) < length:
                ret_data = ret_data.ljust(length, b" ")
            if length and len(ret_data) > length:
                ret_data = ret_data[:length]
            self._mark_input_consumed(s)
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(ret_data), ret_data, b"")

        # VSAM READ
        if cmd_u == "READ":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._normalize_vsam_key(dsn, key)
            # An exact READ leaves RIDFLD as it was. The bridge writes the key
            # it gets back over the RIDFLD storage, so echo only the key-length
            # bytes RIDFLD already holds: the 32 bytes the bridge read can run
            # past a short RIDFLD into the INTO record (a program may
            # READ with RIDFLD = the first bytes of the INTO record) and would
            # overwrite the record just read.
            key = (key or b"")[:len(key_str)]
            record = self._read_record_with_key_fallback(dsn, key_str)
            if record is None and flags & FLAG_READ_GTEQ:
                # READ GTEQ: first record whose key >= RIDFLD; RIDFLD gets the actual key.
                try:
                    rows = self.dataset_manager.browse_records(dsn, key_str, gteq=True)
                except Exception:
                    rows = []
                if rows:
                    key_str, record = rows[0][0], rows[0][1]
                    key = key_str.encode("latin-1", errors="replace")
            if record is not None:
                if flags & FLAG_READ_UPDATE:
                    s.file_records[dsn] = {"key": key_str, "for_update": True}
                else:
                    s.file_records.pop(dsn, None)
                s.last_resp, s.last_resp2 = 0, 0
                self._cics_trace(s, event="cics.command", cmd="READ", file=arg1, dsn=dsn, key=key_str, key_len=len(key_str), resp=0, resp2=0, ret_len=len(record))
                self._sync_legacy_aliases(s)
                return (0, 0, len(record), record, key)
            s.file_records.pop(dsn, None)
            s.last_resp, s.last_resp2 = 13, 0
            self._cics_trace(s, event="cics.command", cmd="READ", file=arg1, dsn=dsn, key=key_str, key_len=len(key_str), resp=13, resp2=0, ret_len=0)
            self._sync_legacy_aliases(s)
            return (13, 0, 0, b"", b"")

        # VSAM WRITE
        if cmd_u == "WRITE":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._normalize_vsam_key(dsn, key) if key else None
            self.dataset_manager.write_record(dsn, data, primary_key=key_str)
            s.file_records.pop(dsn, None)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # VSAM REWRITE
        if cmd_u == "REWRITE":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._resolve_implicit_or_wire_key(s, dsn, key, flags)
            if not key_str:
                s.last_resp, s.last_resp2 = 13, 0
                self._sync_legacy_aliases(s)
                return (13, 0, 0, b"", b"")
            self.dataset_manager.write_record(dsn, data, primary_key=key_str)
            s.file_records.pop(dsn, None)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # VSAM DELETE
        if cmd_u == "DELETE":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._resolve_implicit_or_wire_key(s, dsn, key, flags)
            deleted = False
            if key_str:
                deleted = self.dataset_manager.delete_record(dsn, key_str)
                if not deleted:
                    deleted = self.dataset_manager.delete_record(dsn, key_str.rstrip(" "))
            resp = 0 if deleted else 13
            if deleted:
                s.file_records.pop(dsn, None)
            s.last_resp, s.last_resp2 = resp, 0
            self._cics_trace(
                s,
                event="cics.command",
                cmd="DELETE",
                file=arg1,
                dsn=dsn,
                key=key_str or "",
                key_len=len(key_str or ""),
                resp=resp,
                resp2=0,
            )
            self._sync_legacy_aliases(s)
            return (resp, 0, 0, b"", b"")

        # VSAM STARTBR — full ordered list + GTEQ index (supports READPREV page-up).
        if cmd_u == "STARTBR":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._normalize_vsam_key(dsn, key)
            items = self.dataset_manager.browse_records(dsn)
            # GENERIC KEYLENGTH(n) arrives in LENGTH: compare only n bytes.
            glen = length if length and 0 < length < len(key_str) else len(key_str)
            prefix = key_str[:glen]
            idx = len(items)
            for i, (k, _payload) in enumerate(items):
                if k[:glen] >= prefix:
                    idx = i
                    break
            if flags & FLAG_BROWSE_EQUAL and (idx >= len(items) or items[idx][0][:glen] != prefix):
                s.browse_cursors.pop(dsn, None)
                s.last_resp, s.last_resp2 = 13, 0
                self._cics_trace(s, event="cics.command", cmd="STARTBR", file=arg1, dsn=dsn, key=key_str, key_len=glen, resp=13, resp2=0, count=len(items))
                self._sync_legacy_aliases(s)
                return (13, 0, 0, b"", b"")
            s.browse_cursors[dsn] = (idx, items)
            s.last_resp, s.last_resp2 = 0, 0
            self._cics_trace(
                s,
                event="cics.command",
                cmd="STARTBR",
                file=arg1,
                dsn=dsn,
                key=key_str,
                key_len=len(key_str),
                resp=0,
                resp2=0,
                count=len(items),
                browse_idx=idx,
            )
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # VSAM READNEXT
        if cmd_u == "READNEXT":
            dsn = self._resolve_cics_file_dsn(arg1)
            cursor = s.browse_cursors.get(dsn)
            if cursor:
                idx, items = cursor
                if idx < len(items):
                    k_str, payload = items[idx]
                    s.browse_cursors[dsn] = (idx + 1, items)
                    s.last_resp, s.last_resp2 = 0, 0
                    self._cics_trace(s, event="cics.command", cmd="READNEXT", file=arg1, dsn=dsn, resp=0, resp2=0, ret_len=len(payload), key=k_str)
                    self._sync_legacy_aliases(s)
                    return (0, 0, len(payload), payload, k_str.encode("latin-1"))
            s.last_resp, s.last_resp2 = 20, 0
            self._cics_trace(s, event="cics.command", cmd="READNEXT", file=arg1, dsn=dsn, resp=20, resp2=0, ret_len=0)
            self._sync_legacy_aliases(s)
            return (20, 0, 0, b"", b"")

        # VSAM READPREV
        if cmd_u == "READPREV":
            dsn = self._resolve_cics_file_dsn(arg1)
            cursor = s.browse_cursors.get(dsn)
            if cursor:
                idx, items = cursor
                if idx > 0 and idx - 1 < len(items):
                    k_str, payload = items[idx - 1]
                    s.browse_cursors[dsn] = (idx - 1, items)
                    s.last_resp, s.last_resp2 = 0, 0
                    self._cics_trace(s, event="cics.command", cmd="READPREV", file=arg1, dsn=dsn, resp=0, resp2=0, ret_len=len(payload), key=k_str)
                    self._sync_legacy_aliases(s)
                    return (0, 0, len(payload), payload, k_str.encode("latin-1"))
            s.last_resp, s.last_resp2 = 20, 0
            self._cics_trace(s, event="cics.command", cmd="READPREV", file=arg1, dsn=dsn, resp=20, resp2=0, ret_len=0)
            self._sync_legacy_aliases(s)
            return (20, 0, 0, b"", b"")

        # VSAM ENDBR
        if cmd_u == "ENDBR":
            dsn = self._resolve_cics_file_dsn(arg1)
            s.browse_cursors.pop(dsn, None)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # WRITEQ TD
        if "WRITEQ" in cmd_u and "TD" in cmd_u:
            qname = arg1.upper()
            record_text = data.decode("latin-1", errors="replace")
            tdq_res = self.air.cics_tdqueues.get(qname)
            is_inrdr = (tdq_res and getattr(tdq_res, "is_internal_reader", False)) or qname in ("JOBS", "INREADER")
            if is_inrdr:
                # Buffer 80-byte cards until /*EOF, then submit full JCL once.
                line = record_text.rstrip("\r\n")
                if len(line) > 80:
                    line = line[:80]
                s.intrdr_buffer.append(line)
                if line.strip().upper().startswith("/*EOF"):
                    jcl_text = "\n".join(s.intrdr_buffer) + "\n"
                    s.intrdr_buffer.clear()
                    if self.jes_submit_callback:
                        self.jes_submit_callback(jcl_text)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # RETURN TRANSID
        if "RETURN" in cmd_u:
            if arg1:
                s.next_transaction = arg1.strip().upper()
            if length > 0:
                s.commarea = data[:length]
            else:
                s.commarea = b""
            if not s.input_state.consumed and s.input_state.data:
                self._invalidate_input_state(s, reason="return")
            s.last_resp, s.last_resp2 = 0, 0
            self._cics_trace(s, event="cics.command", cmd="RETURN", transid=s.next_transaction or "", commarea_len=len(s.commarea or b""), resp=0, resp2=0)
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # LINK invokes the program module and returns with COMMAREA. Not a transaction id.
        if cmd_u == "LINK":
            resp, resp2 = self._prepare_program_transfer(s, arg1)
            if resp != 0:
                s.last_resp, s.last_resp2 = resp, resp2
                self._sync_legacy_aliases(s)
                return (resp, resp2, 0, b"", b"")
            if length > 0:
                s.commarea = data[:length]
            else:
                s.commarea = b""
            s.program_depth += 1
            if getattr(self._tls, "inbound", None) is None:
                mod = self._resolve_program_module(arg1)
                try:
                    if mod:
                        self._call_program_module(arg1.strip().upper(), mod, s)
                except Exception as exc:
                    s.program_depth = max(0, s.program_depth - 1)
                    self._note_not_run(s, "cics", f"LINK {arg1}", str(exc)[:120])
                    s.last_resp, s.last_resp2 = 16, 0
                    self._sync_legacy_aliases(s)
                    return (16, 0, 0, b"", b"")
                s.program_depth = max(0, s.program_depth - 1)
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(s.commarea), s.commarea, b"")

        if cmd_u == "LINKEND":
            s.program_depth = max(0, s.program_depth - 1)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, len(s.commarea), s.commarea, b"")

        # XCTL transfers to the program module. The program name is not the next transaction.
        if "XCTL" in cmd_u:
            resp, resp2 = self._prepare_program_transfer(s, arg1)
            if resp != 0:
                s.last_resp, s.last_resp2 = resp, resp2
                self._cics_trace(s, event="cics.command", cmd="XCTL", program=self._norm_map_name(arg1), resp=resp, resp2=resp2)
                self._sync_legacy_aliases(s)
                return (resp, resp2, 0, b"", b"")
            if length > 0:
                s.commarea = data[:length]
            else:
                s.commarea = b""
            s.pending_xctl = arg1.strip().upper()
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._cics_trace(s, event="cics.command", cmd="XCTL", program=s.pending_xctl, commarea_len=len(s.commarea or b""), resp=0, resp2=0)
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        if "CONTAINER" in cmd_u and ("PUT" in cmd_u or "GET" in cmd_u):
            key = self._container_key(arg1, arg2)
            if "PUT" in cmd_u:
                s.containers[key] = data or b""
                s.last_resp, s.last_resp2 = 0, 0
                self._note_code(s, "0")
                self._sync_legacy_aliases(s)
                return (0, 0, 0, b"", b"")
            payload = s.containers.get(key)
            if payload is None:
                self._note_not_run(s, "cics", f"GET CONTAINER {key}", "container not found")
                s.last_resp, s.last_resp2 = 16, 0
                self._sync_legacy_aliases(s)
                return (16, 0, 0, b"", b"")
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(payload), payload, b"")

        # RUN TRANSID: resolve CSD TRANSID→PROGRAM; return program name in BUF for
        # COBOL dynamic CALL (mirrors LINK). RUN_END then mints CHILD token.
        if cmd_u in ("RUN_TRANSID", "RUN"):
            trans_id = (arg1 or "").strip().upper()
            channel = (arg2 or "").strip().upper()
            tx_info = (self.air.transactions or {}).get(trans_id)
            if not tx_info:
                self._note_not_run(s, "cics", f"RUN TRANSID {trans_id}", "TRANSIDERR")
                s.last_resp, s.last_resp2 = 28, 0
                self._sync_legacy_aliases(s)
                return (28, 0, 0, b"", b"")
            pgm_name = (tx_info.program_name or "").strip().upper()
            resp, resp2 = self._prepare_program_transfer(s, pgm_name)
            if resp != 0:
                s.last_resp, s.last_resp2 = resp, resp2
                self._sync_legacy_aliases(s)
                return (resp, resp2, 0, b"", b"")
            s.pending_run = {"trans_id": trans_id, "program": pgm_name, "channel": channel}
            # CHILD buffer receives the program name so COBOL can CALL it dynamically.
            out = pgm_name.encode("latin-1", errors="replace")[:16].ljust(16, b" ")
            tok_len = length if length and length > 0 else 16
            out = out[:tok_len].ljust(tok_len, b" ")
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, b"")

        if cmd_u in ("RUN_END", "RUNEND"):
            pending = s.pending_run
            s.pending_run = None
            if not pending:
                self._note_not_run(s, "cics", "RUN_END", "no pending RUN TRANSID")
                s.last_resp, s.last_resp2 = 16, 1
                self._sync_legacy_aliases(s)
                return (16, 1, 0, b"", b"")
            s.child_seq += 1
            token = f"C{s.child_seq:015d}"[:16]
            channel = (pending.get("channel") or "").strip().upper()
            s.completed_children.append(
                {
                    "token": token,
                    "channel": channel,
                    "program": pending.get("program") or "",
                    "trans_id": pending.get("trans_id") or "",
                }
            )
            out = token.encode("latin-1", errors="replace")[:16].ljust(16, b" ")
            tok_len = length if length and length > 0 else 16
            out = out[:tok_len].ljust(tok_len, b" ")
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, b"")

        if cmd_u in ("FETCH_ANY", "FETCHANY"):
            if not s.completed_children:
                # NOSUSPEND with no ready child → NOTFINISHED / RESP2=52 (CRECUST path).
                # Never-issued children → INVREQ / RESP2=1.
                if s.child_seq == 0:
                    s.last_resp, s.last_resp2 = 16, 1
                    self._sync_legacy_aliases(s)
                    return (16, 1, 0, b"", b"")
                s.last_resp, s.last_resp2 = 123, 52
                self._sync_legacy_aliases(s)
                return (123, 52, 0, b"", b"")
            child = s.completed_children.pop(0)
            token = (child.get("token") or "")[:16].ljust(16, " ")
            channel = (child.get("channel") or "")[:16].ljust(16, " ")
            out = token.encode("latin-1", errors="replace")
            out_key = channel.encode("latin-1", errors="replace")
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, out_key)

        # ASKTIME / FORMATTIME — populate the caller's buffer with the requested target
        if "ASKTIME" in cmd_u or "FORMATTIME" in cmd_u:
            out = self._format_cics_time_buffer(cmd_u, arg1 or "", arg2 or "", length or 0)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, b"")

        # SYNCPOINT / ROLLBACK
        if "SYNCPOINT" in cmd_u:
            try:
                if "ROLLBACK" in cmd_u or cmd_u.endswith("RB"):
                    self.dataset_manager.db.rollback()
                else:
                    self.dataset_manager.db.commit()
            except Exception:
                pass
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # IGNORE CONDITION - OMF RESP-mode runtime already returns RESP codes instead of abending.
        if cmd_u == "IGNORE":
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # ABEND
        if cmd_u == "ABEND":
            s.last_abend = (arg1 or "ABEND").strip() or "ABEND"
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # DELAY
        if cmd_u == "DELAY":
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # ASSIGN
        if cmd_u == "ASSIGN":
            field = (arg1 or "").upper().strip()
            if field == "APPLID":
                val = b"APPLID  "
            elif field == "PROGRAM":
                val = b"PROGRAM "
            elif field == "USERID":
                val = b"USERID "
            elif field == "SYSID":
                val = b"SYSID"
            elif field == "TRANSID":
                val = (s.active_transaction or "").encode("latin-1", errors="ignore").ljust(4, b" ")[:4]
            elif field == "STARTCODE":
                val = b"TD"
            elif field == "ABCODE":
                val = (s.last_abend or "").encode("latin-1", errors="ignore").ljust(4, b" ")[:4]
            elif field == "FACILITY":
                val = b"FACILITY  "
            else:
                self._note_not_run(s, "cics", f"ASSIGN {field}", "ASSIGN field not supported")
                s.last_resp, s.last_resp2 = 16, 0
                self._sync_legacy_aliases(s)
                return (16, 0, 0, b"", b"")
            if length and len(val) < length:
                val = val.ljust(length, b" ")
            if length:
                val = val[:length]
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, len(val), val, b"")

        # INQUIRE TERMINAL / SET TERMINAL
        if cmd_u in ("INQ_TERMINAL", "SET_TERMINAL"):
            if cmd_u == "SET_TERMINAL":
                try:
                    txt = (data or b"").decode("latin-1", errors="ignore").strip()
                    s.uctranst = int(txt) if txt.lstrip("-+").isdigit() else getattr(s, "uctranst", 0)
                except Exception:
                    pass
                s.last_resp, s.last_resp2 = 0, 0
                self._sync_legacy_aliases(s)
                return (0, 0, 0, b"", b"")
            out = str(getattr(s, "uctranst", 0)).encode("latin-1")
            if length:
                out = out.rjust(length, b"0")[:length]
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, b"")

        # SEND CONTROL
        if cmd_u == "SEND_CONTROL":
            s.last_sent_text = ""
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # DUMP / PUSH HANDLE / POP HANDLE
        if cmd_u in ("DUMP", "PUSH_HANDLE", "POP_HANDLE"):
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # ENQ / DEQ
        if cmd_u in ("ENQ", "DEQ"):
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # RETRIEVE
        if cmd_u == "RETRIEVE":
            s.last_resp, s.last_resp2 = 16, 0
            self._note_not_run(s, "cics", "RETRIEVE", "no START data available")
            self._sync_legacy_aliases(s)
            return (16, 0, 0, b"", b"")

        if cmd_u in ("WRITEQ_TS", "READQ_TS", "DELETEQ_TS"):
            resp, ret_len, out = self._ts_queue_command(cmd_u, arg1, arg2, flags, length, data or b"")
            s.last_resp, s.last_resp2 = resp, 0
            self._cics_trace(s, event="cics.command", cmd=cmd_u, queue=arg1, item=arg2, len=ret_len, resp=resp)
            self._sync_legacy_aliases(s)
            return (resp, 0, ret_len, out, b"")

        # READQ / DELETEQ (minimal TD)
        if cmd_u.startswith("READQ_"):
            s.last_resp, s.last_resp2 = 20, 0
            self._note_not_run(s, "cics", cmd_u, "queue read not available")
            self._sync_legacy_aliases(s)
            return (20, 0, 0, b"", b"")
        if cmd_u.startswith("DELETEQ_"):
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # BIF DEEDIT — strip edit chars; return ASCII digits only (PIC X NUMERIC-safe).
        # Do not preserve high-zone / EBCDIC trailing bytes: those leave the field
        # NOT NUMERIC after DEEDIT and break inquiry paths like ODCS CUSTNOI.
        if cmd_u == "BIF_DEEDIT":
            buf = data or b""
            ln = length if length and length > 0 else len(buf)
            raw = buf[:ln]
            body = raw
            # Treat trailing '-' / CR as sign only for digit extraction; output stays ASCII digits.
            if body.endswith(b"-") or body.endswith(b"\r"):
                body = body[:-1]
            # ASCII digits, plus low-nibble of high-zone bytes (EBCDIC/zoned digit forms).
            digit_chars: list = []
            for ch in body:
                if 48 <= ch <= 57:
                    digit_chars.append(ch)
                else:
                    zone = (ch >> 4) & 0xF
                    dig = ch & 0xF
                    if zone in (0xA, 0xB, 0xC, 0xD, 0xE, 0xF) and dig <= 9:
                        digit_chars.append(48 + dig)
            digits = bytes(digit_chars)
            out = digits.rjust(ln, b"0")[:ln].ljust(ln, b"0")
            self._cics_trace(
                s,
                event="cics.command",
                cmd="BIF_DEEDIT",
                len=ln,
                in_hex=(raw[:16].hex().upper() if raw else ""),
                out_hex=(out[:16].hex().upper() if out else ""),
                resp=0,
                resp2=0,
            )
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, b"")

        self._note_not_run(s, "cics", cmd_u or "UNKNOWN", "unknown CICS command")
        s.last_resp, s.last_resp2 = 16, 0
        self._sync_legacy_aliases(s)
        return (16, 0, 0, b"", b"")

    def _ts_queue_command(
        self, cmd: str, queue: str, item: str, flags: int, length: int, data: bytes
    ) -> Tuple[int, int, bytes]:
        """WRITEQ/READQ/DELETEQ TS. Returns (resp, ret_len, data).

        RESP: 22 LENGERR, 26 ITEMERR, 44 QIDERR. ret_len is the item number
        for WRITEQ and the item's full length for READQ.
        """
        items = self._ts_queues.get(queue)
        number = int(item) if item.strip().isdigit() else 0
        if cmd == "WRITEQ_TS":
            record = data[:length] if length > 0 else data
            if flags & FLAG_TSQ_REWRITE:
                if items is None:
                    return (44, 0, b"")
                if not 1 <= number <= len(items):
                    return (26, 0, b"")
                items[number - 1] = record
                return (0, number, b"")
            items = self._ts_queues.setdefault(queue, [])
            items.append(record)
            return (0, len(items), b"")
        if items is None:
            return (44, 0, b"")
        if cmd == "DELETEQ_TS":
            del self._ts_queues[queue]
            self._ts_next.pop(queue, None)
            return (0, 0, b"")
        if flags & FLAG_TSQ_NEXT:
            number = self._ts_next.get(queue, 0) + 1
        if not 1 <= number <= len(items):
            return (26, 0, b"")
        self._ts_next[queue] = number
        record = items[number - 1]
        if length > 0 and len(record) > length:
            return (22, len(record), record[:length])
        return (0, len(record), record)

    def _resolve_cics_file_dsn(self, file_id: str) -> str:
        fid = (file_id or "").upper().strip()
        fres = self.air.cics_files.get(fid)
        if fres and getattr(fres, "dsname", None):
            return fres.dsname
        return fid

    def _resolve_implicit_or_wire_key(
        self,
        s: CicsSessionState,
        dsn: str,
        key: bytes,
        flags: int,
    ) -> str:
        """Resolve DELETE/REWRITE key: explicit RIDFLD, else READ UPDATE current record."""
        use_implicit = bool(flags & FLAG_IMPLICIT_RID)
        wire = self._normalize_vsam_key(dsn, key) if key else ""
        wire_blank = not wire.strip(" \x00")
        if use_implicit or wire_blank:
            locked = s.file_records.get(dsn) or {}
            if locked.get("for_update") and locked.get("key"):
                return str(locked["key"])
            if use_implicit:
                return ""
        return wire

    def _normalize_vsam_key(self, dsn: str, key: bytes) -> str:
        """Normalize RIDFLD/key bytes to dataset key string for lookups/writes."""
        if key is None:
            return ""
        try:
            key_str = key.decode("latin-1", errors="replace")
        except Exception:
            key_str = str(key)

        raw_key_str = key_str
        # Strip NULs introduced by bridge padding/overreads
        if "\x00" in key_str:
            key_str = key_str.split("\x00", 1)[0]

        # Determine configured key length (catalog first, then AIR dataset defs)
        key_len = 0
        try:
            ds_info = self.dataset_manager.get_dataset(dsn)
            if ds_info and ds_info.get("primary_key_length"):
                key_len = int(ds_info.get("primary_key_length") or 0)
        except Exception:
            key_len = 0
        if key_len <= 0:
            try:
                dsn_u = (dsn or "").upper()
                for ds in getattr(self.air, "datasets", {}).values():
                    if (getattr(ds, "dsn", "") or "").upper() == dsn_u:
                        key_len = int(getattr(ds, "primary_key_length", 0) or 0)
                        if key_len:
                            break
            except Exception:
                pass
        if key_len <= 0:
            try:
                aix = self._resolve_aix_base(dsn)
                if aix:
                    key_len = int(aix[2] or 0)
            except Exception:
                pass

        if key_len > 0 and len(raw_key_str) >= key_len and raw_key_str[:key_len] == "\x00" * key_len:
            # A RIDFLD of LOW-VALUES is a real key, not bridge padding: KSDS files
            # often hold an all-LOW-VALUES control record that programs READ
            # (and REWRITE) by that key.
            key_str = raw_key_str[:key_len]
        elif key_len > 0 and len(raw_key_str) >= key_len and raw_key_str[:key_len].rstrip("\x00") != raw_key_str[:key_len].split("\x00", 1)[0]:
            # A NUL followed by more key data is a binary key byte (packed or
            # COMP fields), not padding: e.g. a key that ends in a COMP-3
            # date and suffix (+001 packs to X'001C').
            key_str = raw_key_str[:key_len]
        elif key_len > 0:
            # Use exact key-length slice; if shorter, pad with spaces (common for character keys)
            key_str = key_str[:key_len].ljust(key_len, " ")
        else:
            # Fallback: trim trailing whitespace/null artifacts from overread
            key_str = key_str.rstrip(" \x00")

        return key_str

    def _read_record_with_key_fallback(self, dsn: str, key_str: str):
        """Read by exact key, then tolerant fallbacks (padding/trim)."""
        rec = self.dataset_manager.read_record(dsn, key_str)
        if rec is not None:
            return rec
        # Try trimmed variant
        trimmed = key_str.rstrip(" ")
        if trimmed != key_str:
            rec = self.dataset_manager.read_record(dsn, trimmed)
            if rec is not None:
                return rec
        # Try padded to dataset key length if known
        try:
            ds_info = self.dataset_manager.get_dataset(dsn)
            klen = int(ds_info.get("primary_key_length") or 0) if ds_info else 0
        except Exception:
            klen = 0
        if klen > 0:
            padded = key_str[:klen].ljust(klen, " ")
            if padded != key_str:
                rec = self.dataset_manager.read_record(dsn, padded)
                if rec is not None:
                    return rec
        return self._read_record_via_aix(dsn, key_str)

    def _resolve_aix_base(self, dsn: str) -> Optional[Tuple[str, int, int]]:
        """Resolve an AIX/PATH DSN to (base_dsn, key_offset, key_length)."""
        dsn_u = (dsn or "").upper().strip()
        if not dsn_u:
            return None
        candidates = {dsn_u}
        if dsn_u.endswith(".PATH"):
            candidates.add(dsn_u[:-5])
        # DB relation (generic runtime-defined AIX/PATH)
        try:
            resolver = getattr(self.dataset_manager, "resolve_aix", None)
            if resolver:
                info = resolver(dsn_u)
                if info and info.get("base_dsn") and info.get("key_length"):
                    return str(info["base_dsn"]), int(info.get("key_offset") or 0), int(info.get("key_length") or 0)
        except Exception:
            pass
        # AIR-discovered AIX metadata
        for ds in getattr(self.air, "datasets", {}).values():
            base_dsn = str(getattr(ds, "dsn", "") or "").upper().strip()
            for aix in (getattr(ds, "alternate_indexes", None) or []):
                aix_dsn = ""
                key_off = 0
                key_len = 0
                if isinstance(aix, dict):
                    aix_dsn = str(aix.get("aix_dsn") or aix.get("name") or "").upper().strip()
                    key_off = int(aix.get("key_offset") or 0)
                    key_len = int(aix.get("key_length") or 0)
                else:
                    aix_dsn = str(getattr(aix, "aix_dsn", "") or getattr(aix, "name", "") or "").upper().strip()
                    key_off = int(getattr(aix, "key_offset", 0) or 0)
                    key_len = int(getattr(aix, "key_length", 0) or 0)
                if not aix_dsn or not key_len:
                    continue
                aix_candidates = {aix_dsn}
                if aix_dsn.endswith(".PATH"):
                    aix_candidates.add(aix_dsn[:-5])
                else:
                    aix_candidates.add(aix_dsn + ".PATH")
                if candidates & aix_candidates:
                    return base_dsn, key_off, key_len
        return None

    def _read_record_via_aix(self, dsn: str, key_str: str):
        """Generic AIX/PATH read: resolve base dataset and read by alternate key."""
        info = self._resolve_aix_base(dsn)
        if not info:
            return None
        base_dsn, _key_off, key_len = info
        k = key_str
        if key_len > 0:
            k = k[:key_len].ljust(key_len, " ")
        recs = self.dataset_manager.read_by_alt_key(base_dsn, k)
        if recs:
            return recs[0]
        # Try trimmed/padded variants
        trimmed = k.rstrip(" ")
        if trimmed != k:
            recs = self.dataset_manager.read_by_alt_key(base_dsn, trimmed)
            if recs:
                return recs[0]
        if key_len > 0:
            recs = self.dataset_manager.read_by_alt_key(base_dsn, trimmed[:key_len].ljust(key_len, " "))
            if recs:
                return recs[0]
        return None

    def _apply_discovered_ddl(self, session: CicsSessionState) -> None:
        if self._ddl_applied:
            return
        self._ddl_applied = True
        from omf.runtime.sql.ddl import apply_discovered_ddl

        applied, skipped = apply_discovered_ddl(self.dataset_manager.db, getattr(self.air, "db2_tables", {}) or {})
        for item in skipped:
            self._note_not_run(session, "sql", item.get("statement", "CREATE TABLE"), item.get("reason", "ambiguous DDL"))
        if applied:
            self._note_code(session, "0")

    # ---------- SQL runtime (M1 scaffold) ----------
    def process_sql_command(
        self,
        op: str,
        stmt: str,
        in_sqlca: bytes,
        session_id: Optional[str] = None,
        hosts: bytes = b"",
    ) -> Tuple[int, int, int, bytes, bytes]:
        """Execute SQL runtime command and return (resp, resp2, ret_len, out_sqlca, out_hosts)."""
        from omf.runtime.sql.engine import SqlRuntime

        s = self._get_or_create_session(session_id or self._current_session_id or "default")
        self._apply_discovered_ddl(s)
        try:
            sqlcode, sqlstate, errmc, rows, out_hosts = SqlRuntime().execute(
                self.dataset_manager.db, s, op, stmt, hosts or b""
            )
        except Exception as exc:
            sqlcode, sqlstate, errmc, rows, out_hosts = -904, "58004", str(exc)[:70], 0, hosts or b""
        out_sqlca = build_sqlca_bytes(sqlcode=sqlcode, sqlstate=sqlstate, sqlerrmc=errmc, rows=rows)
        return (0 if sqlcode == 0 else sqlcode, 0, len(out_sqlca), out_sqlca, out_hosts or b"")

    def _handle_mq_line(self, parts: List[str]) -> str:
        verb = parts[1] if len(parts) > 1 else ""
        try:
            hconn = int(parts[2]) if len(parts) > 2 and parts[2] else 0
        except Exception:
            hconn = 0
        try:
            hobj = int(parts[3]) if len(parts) > 3 and parts[3] else 0
        except Exception:
            hobj = 0
        queue = parts[4] if len(parts) > 4 else ""
        hex_buf = parts[5] if len(parts) > 5 else ""
        try:
            payload = bytes.fromhex(hex_buf) if hex_buf else b""
        except Exception:
            payload = b""
        try:
            # Protocol: OMFMQ|verb|hconn|hobj|queue|hex|buflen|options
            options = int(parts[7]) if len(parts) > 7 and parts[7] else 0
        except Exception:
            options = 0
        cc, reason, out_conn, out_obj, data = self.mq_service.call(
            verb, hconn, hobj, queue, payload, options=options
        )
        return f"{cc}|{reason}|{out_conn}|{out_obj}|{len(data)}|{(data or b'').hex().upper()}\n"

    def _handle_dli_line(self, parts: List[str]) -> str:
        func = parts[1] if len(parts) > 1 else ""
        seg = parts[2] if len(parts) > 2 else ""
        hex_buf = parts[3] if len(parts) > 3 else ""
        try:
            pcb = int(parts[4]) if len(parts) > 4 and parts[4] else 1
        except Exception:
            pcb = 1
        key_hex = parts[5] if len(parts) > 5 else ""
        try:
            buf = bytes.fromhex(hex_buf) if hex_buf else b""
        except Exception:
            buf = b""
        try:
            key = bytes.fromhex(key_hex) if key_hex else buf
        except Exception:
            key = buf
        # Resolve DBD from scheduled PSB / segment membership when available
        self._bind_dli_dbd_for_segment(seg)
        status, out = self.dli_service.call(func, seg, buf, pcb=pcb, key=key)
        status = (status or "II")[:2].ljust(2)
        return f"{status}|{(out or b'').hex().upper()}|{len(out or b'')}\n"

    def _bind_dli_dbd_for_segment(self, seg: str) -> None:
        """Prefer a discovered DBD that contains the named segment (generic, no app hardcoding)."""
        segment = (seg or "").strip().upper()
        if not segment or not self.air:
            return
        databases = getattr(self.air, "ims_databases", None) or {}
        for dbd_name, dbd in databases.items():
            for s in getattr(dbd, "segments", None) or []:
                if getattr(s, "name", "").upper() == segment:
                    self.dli_service.dbd_name = dbd_name
                    return


def re_match_select(text: str) -> bool:
    import re
    return re.match(r"^\s*SELECT\b", text or "", re.IGNORECASE) is not None


def build_sqlca_bytes(sqlcode: int = 0, sqlstate: str = "00000", sqlerrmc: str = "", rows: int = 0) -> bytes:
    """Build a 136-byte SQLCA compatible with OMF copybook layout (big-endian COMP fields)."""
    import struct

    buf = bytearray(b" " * 136)
    # SQLCAID X(8)
    buf[0:8] = b"SQLCA   "
    # SQLCABC S9(9) COMP
    buf[8:12] = struct.pack(">i", 136)
    # SQLCODE S9(9) COMP
    buf[12:16] = struct.pack(">i", int(sqlcode))
    # SQLERRM: SQLERRML S9(4) COMP, SQLERRMC X(70)
    msg = (sqlerrmc or "")[:70]
    msg_bytes = msg.encode("latin-1", errors="replace")
    buf[16:18] = struct.pack(">h", len(msg_bytes))
    buf[18:18 + len(msg_bytes)] = msg_bytes
    # SQLERRP X(8)
    buf[88:96] = b"OMFSQL  "
    # SQLERRD occurs 6 times S9(9) COMP (24 bytes)
    for i in range(6):
        val = rows if i == 2 else 0  # SQLERRD(3) often rows affected
        buf[96 + i * 4:100 + i * 4] = struct.pack(">i", int(val))
    # SQLWARN 8 bytes + SQLEXT (SQLWARN8,9,A,SQLSTATE)
    for i in range(120, 131):
        buf[i] = ord(" ")
    buf[131:136] = (sqlstate or "00000").encode("latin-1", errors="replace")[:5].ljust(5, b"0")
    return bytes(buf)
