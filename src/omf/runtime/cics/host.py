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
    last_sent_text: str = ""
    last_received_data: bytes = b""
    input_state: CicsInputState = field(default_factory=CicsInputState)
    browse_cursors: Dict[str, Tuple[int, List[Tuple[str, bytes]]]] = field(default_factory=dict)
    sql_cursors: Dict[str, Any] = field(default_factory=dict)
    last_resp: int = 0
    last_resp2: int = 0
    last_abend: Optional[str] = None
    last_message: str = ""
    containers: Dict[str, bytes] = field(default_factory=dict)
    program_depth: int = 0
    pending_xctl: Optional[str] = None
    not_run: List[Dict[str, str]] = field(default_factory=list)
    ran_screens: List[str] = field(default_factory=list)
    ran_codes: List[str] = field(default_factory=list)
    ran_records: List[str] = field(default_factory=list)
    enq_resources: Dict[str, str] = field(default_factory=dict)
    child_tasks: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    last_consumed_fingerprint: str = ""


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
        self._tls = threading.local()
        self._ddl_applied = False
        self._default_session = self._get_or_create_session("default")
        # Shared channel containers for async child tasks (generic best-effort).
        self.shared_containers: Dict[str, bytes] = {}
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

                    # Native CICS/SQL bridge protocol (pipe-delimited)
                    parts = line.split("|")
                    if len(parts) < 7:
                        cmd0 = parts[0].upper().strip() if parts else ""
                        if cmd0 == "OMFSQL":
                            err_sqlca = build_sqlca_bytes(sqlcode=-904, sqlstate="58004", sqlerrmc="MALFORMED OMFSQL REQUEST")
                            reply = f"-904|0|{len(err_sqlca)}|{err_sqlca.hex().upper()}|\n"
                            try:
                                sock.sendall(reply.encode("latin-1"))
                            except Exception:
                                pass
                        continue

                    cmd = parts[0].upper().strip()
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

                    if cmd == "OMFDLI":
                        reply = self._handle_dli_line(parts)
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

    def _input_fingerprint(self, data: bytes, map_name: str = "", mapset_name: str = "") -> str:
        return f"{self._norm_map_name(mapset_name)}:{self._norm_map_name(map_name)}:{len(data or b'')}:{(data or b'')[:64].hex()}"

    def _mark_input_consumed(self, session: CicsSessionState) -> None:
        session.input_state.consumed = True
        session.last_received_data = session.input_state.data
        session.last_consumed_fingerprint = self._input_fingerprint(
            session.input_state.data,
            session.input_state.map_name,
            session.input_state.mapset_name,
        )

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

            # Generic pseudo-conversational handoff: RETURN TRANSID sets next_trans.
            # The follow-up request must not replay stale previous-screen input into
            # the new transaction. Run the target as a clean first entry so it can
            # SEND its initial map. Only for cross-transaction handoffs (not same-transid).
            handoff = (
                bool(s.next_transaction)
                and trans_id == self._norm_map_name(s.next_transaction)
                and self._norm_map_name(s.active_transaction) != trans_id
            )
            if handoff:
                s.active_transaction = trans_id
                s.next_transaction = ""
                input_data = b""
                sent_map = ""
                sent_mapset = ""
                source = "none"
                aid = b"\x7d"
                aid_hex = "7D"
                self._cics_trace(s, event="handoff_prime", request_id=request_id, trans_id=trans_id)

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

        # Prepare DFHEIBLK and COMMAREA
        eib = bytearray(85)
        if aid:
            eib[26] = aid[0]
        calen = len(s.commarea)
        eib[24] = (calen >> 8) & 0xFF
        eib[25] = calen & 0xFF
        # EIBTRNID
        tid = trans_id.encode("latin-1", errors="ignore")[:4].ljust(4, b" ")
        eib[14:18] = tid

        import ctypes

        eib_buf = ctypes.create_string_buffer(bytes(eib), 85)
        comm_len = max(len(s.commarea), 500)
        comm_buf = ctypes.create_string_buffer(s.commarea.ljust(comm_len, b"\x00"), comm_len)

        try:
            # Ensure bridge points to this host instance
            self._ensure_native_bridge_for_process()
            mod = ctypes.CDLL(str(mod_file), mode=getattr(ctypes, "RTLD_GLOBAL", 0))
            fn = getattr(mod, pgm_name, None)
            if fn is None:
                # try lowercase
                fn = getattr(mod, pgm_name.lower(), None)
            if fn is None:
                raise RuntimeError(f"Entry point '{pgm_name}' not found in module")
            prev_commarea = s.commarea
            fn(eib_buf, comm_buf)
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
        mod = ctypes.CDLL(str(mod_file), mode=getattr(ctypes, "RTLD_GLOBAL", 0))
        fn = getattr(mod, pgm_name, None) or getattr(mod, pgm_name.lower(), None)
        if fn is None:
            raise RuntimeError(f"Entry point '{pgm_name}' not found in module")
        fn(eib_buf, comm_buf)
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
            record = self._read_record_with_key_fallback(dsn, key_str)
            if record is not None:
                s.last_resp, s.last_resp2 = 0, 0
                self._cics_trace(s, event="cics.command", cmd="READ", file=arg1, dsn=dsn, key=key_str, key_len=len(key_str), resp=0, resp2=0, ret_len=len(record))
                self._sync_legacy_aliases(s)
                return (0, 0, len(record), record, key)
            s.last_resp, s.last_resp2 = 13, 0
            self._cics_trace(s, event="cics.command", cmd="READ", file=arg1, dsn=dsn, key=key_str, key_len=len(key_str), resp=13, resp2=0, ret_len=0)
            self._sync_legacy_aliases(s)
            return (13, 0, 0, b"", b"")

        # VSAM WRITE
        if cmd_u == "WRITE":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._normalize_vsam_key(dsn, key) if key else None
            self.dataset_manager.write_record(dsn, data, primary_key=key_str)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # VSAM REWRITE
        if cmd_u == "REWRITE":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._normalize_vsam_key(dsn, key) if key else None
            self.dataset_manager.write_record(dsn, data, primary_key=key_str)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # VSAM DELETE
        if cmd_u == "DELETE":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._normalize_vsam_key(dsn, key)
            deleted = self.dataset_manager.delete_record(dsn, key_str)
            if not deleted:
                # tolerant fallback by trimmed key
                deleted = self.dataset_manager.delete_record(dsn, key_str.rstrip(" "))
            resp = 0 if deleted else 13
            s.last_resp, s.last_resp2 = resp, 0
            self._sync_legacy_aliases(s)
            return (resp, 0, 0, b"", b"")

        # VSAM STARTBR
        if cmd_u == "STARTBR":
            dsn = self._resolve_cics_file_dsn(arg1)
            key_str = self._normalize_vsam_key(dsn, key)
            items = self.dataset_manager.browse_records(dsn, start_key=key_str, gteq=True)
            s.browse_cursors[dsn] = (0, items)
            s.last_resp, s.last_resp2 = 0, 0
            self._cics_trace(s, event="cics.command", cmd="STARTBR", file=arg1, dsn=dsn, key=key_str, key_len=len(key_str), resp=0, resp2=0, count=len(items))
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
            if is_inrdr and self.jes_submit_callback:
                self.jes_submit_callback(record_text)
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # RETURN TRANSID
        if "RETURN" in cmd_u:
            if arg1:
                s.next_transaction = arg1.strip().upper()
            if data:
                s.commarea = data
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
            if data:
                s.commarea = data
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
            if data:
                s.commarea = data
            s.pending_xctl = arg1.strip().upper()
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._cics_trace(s, event="cics.command", cmd="XCTL", program=s.pending_xctl, commarea_len=len(s.commarea or b""), resp=0, resp2=0)
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        if "CONTAINER" in cmd_u and ("PUT" in cmd_u or "GET" in cmd_u):
            chan = (arg2 or "").strip()
            if not chan and "GET" in cmd_u:
                chan = (getattr(s, "last_fetch_channel", "") or "").strip()
            key = self._container_key(arg1, chan or arg2)
            if "PUT" in cmd_u:
                s.containers[key] = data or b""
                self.shared_containers[key] = data or b""
                s.last_resp, s.last_resp2 = 0, 0
                self._note_code(s, "0")
                self._sync_legacy_aliases(s)
                return (0, 0, 0, b"", b"")
            payload = s.containers.get(key)
            if payload is None:
                payload = self.shared_containers.get(key)
            # Fallback: if channel was blank, try any container with same name.
            if payload is None and not (arg2 or "").strip():
                want = (arg1 or "").strip().upper()
                for k, v in s.containers.items():
                    if k.endswith("::" + want) or k.upper() == want:
                        payload = v
                        break
                if payload is None:
                    for k, v in self.shared_containers.items():
                        if k.endswith("::" + want) or k.upper() == want:
                            payload = v
                            break
            if payload is None:
                self._note_not_run(s, "cics", f"GET CONTAINER {key}", "container not found")
                s.last_resp, s.last_resp2 = 16, 0
                self._sync_legacy_aliases(s)
                return (16, 0, 0, b"", b"")
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(payload), payload, b"")

        # ASKTIME / FORMATTIME
        if "ASKTIME" in cmd_u or "FORMATTIME" in cmd_u:
            now = time.localtime()
            val = time.strftime("%Y%m%d%H%M%S", now).encode("latin-1")
            out = val[:length] if length else b""
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, b"")

        # SYNCPOINT
        if "SYNCPOINT" in cmd_u:
            try:
                self.dataset_manager.db.commit()
            except Exception:
                pass
            s.last_resp, s.last_resp2 = 0, 0
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # BIF DEEDIT (generic numeric de-edit)
        if cmd_u in ("BIF_DEEDIT", "BIF"):
            raw = (data or b"").decode("latin-1", errors="replace")
            digits = "".join(ch for ch in raw if ch.isdigit())
            sign = "-" if raw[:1] == "-" or raw.lstrip()[:1] == "-" else ""
            cleaned = (sign + digits) if digits else ""
            if length and length > 0:
                if cleaned:
                    num = digits[-(length - (1 if sign else 0)):] if digits else ""
                    out_str = (sign + num).rjust(length, "0") if num else ("0" * length)
                    out = out_str[-length:].encode("latin-1", errors="replace")
                else:
                    out = (b"0" * length)
            else:
                out = cleaned.encode("latin-1", errors="replace")
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(out), out, b"")

        # ENQ/DEQ resource (generic named serialization)
        if cmd_u in ("ENQ_RESOURCE", "DEQ_RESOURCE", "ENQ", "DEQ"):
            res_name = (data or b"").decode("latin-1", errors="replace")
            if length and length > 0:
                res_name = res_name[: int(length)]
            res_name = res_name.strip() or (arg1 or "").strip() or "_"
            if cmd_u.startswith("ENQ"):
                s.enq_resources[res_name] = s.session_id
            else:
                s.enq_resources.pop(res_name, None)
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        # RUN TRANSID (generic child task dispatch - deterministic local completion)
        if cmd_u == "RUN_TRANSID":
            tran = (arg1 or "").strip().upper()
            chan = (arg2 or "").strip()
            child_id = (data or b"").decode("latin-1", errors="replace").strip()
            if not child_id:
                child_id = f"CH{len(s.child_tasks)+1:06d}"
            # Generic best-effort: mark child completed normally.
            # (Full child execution requires async bridge/program orchestration.)
            compstatus = 276  # DFHVALUE(NORMAL)
            abcode = ""
            s.child_tasks[child_id] = {"transid": tran, "channel": chan, "status": "completed", "abcode": abcode, "compstatus": compstatus}
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, len(child_id.encode("latin-1")), child_id.encode("latin-1"), b"")

        # FETCH CHILD / FETCH ANY (generic)
        if cmd_u in ("FETCH_CHILD", "FETCH"):
            child_id = (data or b"").decode("latin-1", errors="replace").strip()
            task = None
            if child_id and child_id in s.child_tasks:
                task = s.child_tasks.pop(child_id)
            elif s.child_tasks:
                k = next(iter(s.child_tasks))
                task = s.child_tasks.pop(k)
                child_id = k
            if task is None:
                s.last_resp, s.last_resp2 = 16, 0
                self._note_not_run(s, "cics", "FETCH CHILD", "no completed child task")
                self._sync_legacy_aliases(s)
                return (16, 0, 0, b"", b"")
            out = (child_id or "").encode("latin-1")
            compstatus = int((task or {}).get("compstatus") or 276)
            s.last_fetch_channel = (task or {}).get("channel", "") or ""
            s.last_resp, s.last_resp2 = 0, compstatus
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, compstatus, len(out), out, b"")

        # INQUIRE/SET TERMINAL (generic no-op)
        if cmd_u in ("INQUIRE_TERMINAL", "SET_TERMINAL"):
            s.last_resp, s.last_resp2 = 0, 0
            self._note_code(s, "0")
            self._sync_legacy_aliases(s)
            return (0, 0, 0, b"", b"")

        self._note_not_run(s, "cics", cmd_u or "UNKNOWN", "unknown CICS command")
        s.last_resp, s.last_resp2 = 16, 0
        self._sync_legacy_aliases(s)
        return (16, 0, 0, b"", b"")

    def _resolve_cics_file_dsn(self, file_id: str) -> str:
        fid = (file_id or "").upper().strip()
        fres = self.air.cics_files.get(fid)
        if fres and getattr(fres, "dsname", None):
            return fres.dsname
        return fid

    def _normalize_vsam_key(self, dsn: str, key: bytes) -> str:
        """Normalize RIDFLD/key bytes to dataset key string for lookups/writes."""
        if key is None:
            return ""
        try:
            key_str = key.decode("latin-1", errors="replace")
        except Exception:
            key_str = str(key)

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

        if key_len > 0:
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
    def _run_child_program_sync(self, transid: str, program: str, channel: str, session: CicsSessionState) -> None:
        """Best-effort synchronous child execution. Runs the mapped program so it can
        read/write shared channel containers. Generic and timeout-bounded."""
        try:
            prog = (program or "").strip().upper()
            if not prog:
                return
            mod = self.build_dir / f"{prog}.so"
            mod2 = self.build_dir / f"{prog}.dylib"
            if not mod.exists() and not mod2.exists():
                return
            cobc = shutil.which("cobc")
            cobcrun = shutil.which("cobcrun") or "cobcrun"
            if not cobc:
                return
            wrapper = (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. OMFCHILD.\n"
                "       DATA DIVISION.\n"
                "       WORKING-STORAGE SECTION.\n"
                "       01  WS-COMM PIC X(1) VALUE SPACE.\n"
                "       LINKAGE SECTION.\n"
                "       01  DFHEIBLK PIC X(1).\n"
                "       01  DFHCOMMAREA PIC X(1).\n"
                "       PROCEDURE DIVISION.\n"
                f"           CALL '{prog}' USING DFHEIBLK DFHCOMMAREA.\n"
                "           GOBACK.\n"
            )
            with __import__("tempfile").TemporaryDirectory(prefix="omf_child_") as td:
                td_path = Path(td)
                src = td_path / "OMFCHILD.cbl"
                src.write_text(wrapper, encoding="utf-8")
                out = td_path / ("OMFCHILD.dylib" if platform.system().lower() == "darwin" else "OMFCHILD.so")
                build = subprocess.run([cobc, "-m", "-O2", "-o", str(out), str(src)], capture_output=True)
                if build.returncode != 0:
                    return
                alt = out.with_suffix(".so" if out.suffix == ".dylib" else ".dylib")
                try:
                    if not alt.exists():
                        shutil.copy2(out, alt)
                except Exception:
                    pass
                env = dict(os.environ)
                env["COB_LIBRARY_PATH"] = str(td_path) + os.pathsep + str(self.build_dir) + os.pathsep + env.get("COB_LIBRARY_PATH", "")
                env["OMF_CICS_PORT"] = str(self.port)
                try:
                    subprocess.run([cobcrun, "OMFCHILD"], env=env, capture_output=True, timeout=5)
                except Exception:
                    pass
        except Exception:
            return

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
        cc, reason, out_conn, out_obj, data = self.mq_service.call(verb, hconn, hobj, queue, payload)
        return f"{cc}|{reason}|{out_conn}|{out_obj}|{len(data)}|{(data or b'').hex().upper()}\n"

    def _handle_dli_line(self, parts: List[str]) -> str:
        func = parts[1] if len(parts) > 1 else ""
        seg = parts[2] if len(parts) > 2 else ""
        hex_buf = parts[3] if len(parts) > 3 else ""
        try:
            buf = bytes.fromhex(hex_buf) if hex_buf else b""
        except Exception:
            buf = b""
        status, out = self.dli_service.call(func, seg, buf, key=buf)
        status = (status or "II")[:2].ljust(2)
        return f"{status}|{(out or b'').hex().upper()}|{len(out or b'')}\n"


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
