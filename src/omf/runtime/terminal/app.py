"""Interactive 3270 Terminal UI implemented with Textual."""

from __future__ import annotations

import json
import socket
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Footer, Header, Input, Label, Static

from omf.config.manager import ConfigManager
from omf.config.schema import OMFConfig
from omf.model.air import AIRModel, BmsMap
from omf.runtime.database.provider import get_database_provider
from omf.runtime.datasets.manager import DatasetManager
from omf.runtime.terminal.keymap import aid_for, is_local_action, legend, lookup_action
from omf.runtime.terminal.screen import ScreenBuffer


def _first_token(value: str) -> str:
    """First whitespace-separated token, or empty when the host sent no name."""
    parts = (value or "").split()
    return parts[0].upper() if parts else ""


class Terminal3270Display(Static):
    """24x80 IBM 3270 Screen Grid Widget."""

    def __init__(self, screen_buf: ScreenBuffer, **kwargs):
        super().__init__(**kwargs)
        self.screen_buf = screen_buf

    def update_screen(self) -> None:
        # Plain 24x80 text — do not wrap in markdown fences (Textual would show ``` literally).
        text = self.screen_buf.render_text()
        # Escape Textual markup so map content like [ or ] is not interpreted.
        safe = text.replace("[", "\\[")
        self.update(safe)


class CicsTerminalClient:
    """Client for host-owned terminal session protocol (server mode) or local embedded host."""

    def __init__(
        self,
        air: AIRModel,
        config: OMFConfig,
        host: str,
        port: int,
        mode: str = "server",
        base_dir: Optional[Path] = None,
    ):
        self.air = air
        self.config = config
        self.host = host
        self.port = port
        self.mode = mode
        self.base_dir = Path(base_dir or Path.cwd()).resolve()
        self.session_id = str(uuid.uuid4())
        self._embedded_host = None

        if mode == "embedded":
            self._start_embedded_host()

    def _start_embedded_host(self) -> None:
        from omf.runtime.cics.host import CicsHost

        app_id = ConfigManager.resolve_application_id(self.config, source_root=self.air.source_root)
        db_path = ConfigManager.resolve_database_path(self.config, base_dir=self.base_dir, app_id=app_id, source_root=self.air.source_root)
        db = get_database_provider(self.config.database, base_dir=self.base_dir, db_path=db_path)
        ds_mgr = DatasetManager(db)
        build_dir = ConfigManager.resolve_path(self.base_dir, self.config.paths.build)
        from omf.discovery.jcl.parser import JclParser
        from omf.runtime.jes.executor import JesJobExecutor
        from omf.runtime.jes.spool import format_job_result_sysout

        spool_dir = ConfigManager.resolve_path(self.base_dir, self.config.paths.spool)
        jes_executor = JesJobExecutor(
            ds_mgr,
            air=self.air,
            base_dir=self.base_dir,
            build_dir=build_dir,
            spool_dir=spool_dir,
        )

        def _submit_intrdr_jcl(jcl_text: str) -> None:
            text = (jcl_text or "").strip("\n")
            if not text.strip():
                return
            jobs, _procs = JclParser.parse_text(text, source_name="<JOBS>")
            for job in jobs:
                res = jes_executor.run_job(job)
                print(format_job_result_sysout(res), flush=True)

        self._embedded_host = CicsHost(
            self.air,
            ds_mgr,
            host=self.host,
            port=self.port,
            build_dir=build_dir,
            base_dir=self.base_dir,
            config=self.config,
            jes_submit_callback=_submit_intrdr_jcl,
        )
        bound = self._embedded_host.start()
        self.port = bound

    def close(self) -> None:
        if self._embedded_host:
            try:
                self._embedded_host.stop()
            except Exception:
                pass

    def run_transaction(self, trans_id: str, aid: bytes = b"\x7d", input_hex: str = "") -> Dict[str, Any]:
        if self.mode == "embedded" and self._embedded_host is not None:
            # Direct in-process call to host session API for dev mode
            req = {
                "type": "term",
                "action": "run",
                "session_id": self.session_id,
                "trans_id": (trans_id or "").upper(),
                "aid": (aid or b"\x7d").hex().upper(),
                "input_hex": input_hex or "",
                "request_id": str(uuid.uuid4()),
            }
            resp = self._embedded_host._handle_terminal_request(json.dumps(req))
            return resp

        payload = {
            "type": "term",
            "action": "run",
            "session_id": self.session_id,
            "trans_id": (trans_id or "").upper(),
            "aid": (aid or b"\x7d").hex().upper(),
            "input_hex": input_hex or "",
            "request_id": str(uuid.uuid4()),
        }
        return self._send(payload)

    def _send(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = (json.dumps(payload) + "\n").encode("utf-8")
        try:
            with socket.create_connection((self.host, self.port), timeout=30) as sock:
                sock.sendall(data)
                sock.shutdown(socket.SHUT_WR)
                chunks = []
                while True:
                    buf = sock.recv(65536)
                    if not buf:
                        break
                    chunks.append(buf)
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            # server may send one json line
            line = raw.splitlines()[0] if raw.splitlines() else raw
            return json.loads(line) if line else {"ok": False, "error": "empty_response"}
        except ConnectionRefusedError:
            return {"ok": False, "error": f"Connection refused to CICS host {self.host}:{self.port}. Is `omf serve` running?"}
        except Exception as e:
            return {"ok": False, "error": f"Terminal client error: {e}"}


class Terminal3270App(App):
    """OpenMainframe Interactive 3270 Full-Screen Terminal Application."""

    TITLE = "OpenMainframe (OMF) 3270 Terminal"
    SUB_TITLE = "IBM 3270 Model 2 (24x80) Online Session"

    CSS = """
    Screen {
        background: #000000;
        color: #00ff66;
    }
    #screen-container {
        border: solid #00aa44;
        height: 26;
        width: 84;
        align: center middle;
        margin: 1 2;
        background: #050d05;
    }
    #status-bar {
        dock: bottom;
        background: #002200;
        color: #00ee66;
        padding: 0 1;
        height: 1;
    }
    #keymap-bar {
        dock: bottom;
        background: #001400;
        color: #b6ffb6;
        padding: 0 1;
        height: 1;
    }
    #input-container {
        height: 3;
        margin: 0 2;
    }
    Input {
        background: #0a1f0a;
        color: #00ff88;
        border: tall #008833;
    }
    """

    # Bindings are installed from [terminal.keymap] in on_mount. Do not hardcode them.
    BINDINGS = []
    # 3270 terminals use Ctrl+P/Enter for app flow; disable Textual command palette interference.
    ENABLE_COMMAND_PALETTE = False

    def __init__(
        self,
        air: AIRModel,
        initial_trans: Optional[str] = None,
        base_dir: Optional[Path] = None,
        config: Optional[OMFConfig] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        mode: Optional[str] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.air = air
        self.config = config or ConfigManager.load()
        self.base_dir = (base_dir or Path.cwd()).resolve()
        default_tx = next(iter(air.transactions.keys())) if getattr(air, "transactions", None) else ""
        self.current_trans = (initial_trans or default_tx or "").upper()
        self.screen_buf = ScreenBuffer(rows=24, cols=80)

        resolved_host, resolved_port = ConfigManager.resolve_cics_endpoint(self.config, host_override=host, port_override=port)
        resolved_mode = (mode or self.config.services.cics.mode or "server").lower()
        if resolved_mode not in ("server", "embedded"):
            resolved_mode = "server"
        # Embedded mode must not steal the configured shared server port.
        if resolved_mode == "embedded" and port is None:
            resolved_port = 0
        self.keymap = dict(self.config.terminal.keymap or {})
        self.keymap_profile = self.config.terminal.keymap_profile or "default"
        self.show_keymap_bar = bool(self.config.terminal.show_keymap_bar)
        self.keymap_bind_errors: List[str] = []
        self.client = CicsTerminalClient(
            self.air,
            self.config,
            host=resolved_host,
            port=resolved_port,
            mode=resolved_mode,
            base_dir=self.base_dir,
        )

        self.current_bms_map: Optional[BmsMap] = None
        self.current_field_index: int = 0
        self.field_input_values: Dict[str, str] = {}
        self.last_sent_map_data: bytes = b""

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Vertical(id="screen-container"):
            yield Terminal3270Display(self.screen_buf, id="display-widget")
        with Horizontal(id="input-container"):
            yield Input(placeholder="COMMAND / INPUT (Enter to submit, F3 to exit)", id="main-input")
        yield Label("STATUS: 3270 ONLINE", id="status-bar")
        yield Static(self._keymap_legend(), id="keymap-bar")
        yield Footer()

    def _reset_field_state(self) -> None:
        self.current_field_index = 0
        self.field_input_values = {}
        self._sync_input_for_current_field()

    def _sync_input_for_current_field(self, update_status: bool = True) -> None:
        try:
            inp_widget = self.query_one("#main-input", Input)
            status = self.query_one("#status-bar", Label)
        except Exception:
            return

        fields = self.screen_buf.editable_fields if self.current_bms_map else []
        if not fields:
            inp_widget.placeholder = "COMMAND / INPUT (Enter to submit, F3 to exit)"
            if update_status:
                status.update(f"STATUS: 3270 ONLINE | TXN {self.current_trans}")
            return

        if self.current_field_index >= len(fields):
            self.current_field_index = len(fields) - 1
        field = fields[self.current_field_index]
        name = field.get("name", f"FIELD{self.current_field_index + 1}")
        inp_widget.placeholder = f"{name} (Enter to advance/submit, F3/F7/F8 to send AID)"
        inp_widget.value = self.field_input_values.get(name, "")
        if update_status:
            status.update(f"STATUS: 3270 ONLINE | TXN {self.current_trans} | FIELD {self.current_field_index + 1}/{len(fields)}: {name}")

    def _build_receive_buffer(self) -> bytes:
        if self.current_bms_map:
            template = getattr(self, "last_sent_map_data", None) or None
            return self.screen_buf.pack_input_buffer(
                self.current_bms_map,
                self.field_input_values,
                template=template,
            )
        return b""

    def _keymap_legend(self) -> str:
        return legend(self.keymap, profile=self.keymap_profile)

    def _bind_keymap(self) -> None:
        self.keymap_bind_errors = []
        for logical, keys in (self.keymap or {}).items():
            for physical in keys or []:
                physical = str(physical)
                action = f"dispatch('{logical}')"
                try:
                    self._bind_key(physical, action, str(logical))
                except Exception as exc:
                    self.keymap_bind_errors.append(f"{physical}->{logical}: {exc}")

    def _bind_key(self, physical: str, action: str, description: str) -> None:
        """Register a dynamic key binding compatible with Textual 8.x."""
        # Feature-detect: newer Textual may accept priority on App.bind().
        try:
            bind = getattr(self, "bind", None)
            if callable(bind):
                bind(physical, action, description=description, priority=True)
                return
        except TypeError:
            pass
        # Textual 8.2.8: App.bind() has no priority; use the bindings object directly.
        bindings = getattr(self, "_bindings", None)
        if bindings is not None and hasattr(bindings, "bind"):
            bindings.bind(
                keys=physical,
                action=action,
                description=description,
                show=False,
                key_display=None,
                priority=True,
            )
            return
        raise RuntimeError("No compatible Textual key binding API available")

    def on_mount(self) -> None:
        self._bind_keymap()
        if not self.show_keymap_bar:
            try:
                self.query_one("#keymap-bar").display = False
            except Exception:
                pass
        else:
            try:
                self.query_one("#keymap-bar", Static).update(self._keymap_legend())
            except Exception:
                pass
        self._execute_transaction(self.current_trans, aid=aid_for("enter") or b"\x7d")
        if self.keymap_bind_errors:
            try:
                msg = "; ".join(self.keymap_bind_errors[:2])
                self.query_one("#status-bar", Label).update(f"STATUS: Keymap bind errors: {msg}")
            except Exception:
                pass

    def on_key(self, event) -> None:
        key = str(getattr(event, "key", "") or "")
        if lookup_action(self.keymap, key):
            if self.keymap_bind_errors:
                try:
                    self.query_one("#status-bar", Label).update(
                        f"STATUS: Key '{key}' mapped but binding failed; check keymap configuration"
                    )
                except Exception:
                    pass
            return
        if len(key) <= 1 or key in ("backspace", "delete", "left", "right", "up", "down", "home", "end"):
            return
        try:
            self.query_one("#status-bar", Label).update(f"STATUS: Unmapped key '{key}'")
        except Exception:
            pass

    def action_dispatch(self, logical: str) -> None:
        action = (logical or "").strip().lower()
        if action == "local_quit":
            self.exit()
            return
        if action == "field_next":
            self.action_next_field()
            return
        if action == "field_prev":
            self.action_prev_field()
            return
        if action == "newline":
            try:
                self.query_one("#status-bar", Label).update("STATUS: NEWLINE is local; it is not sent as an AID")
            except Exception:
                pass
            return
        if action == "enter":
            self.action_submit_enter()
            return
        if is_local_action(action):
            return
        aid = aid_for(action)
        if aid is None:
            try:
                self.query_one("#status-bar", Label).update(f"STATUS: No AID for action '{action}'")
            except Exception:
                pass
            return
        self._submit_with_aid(aid)

    def action_command_palette(self) -> None:
        """Disabled for 3270 terminal - command palette interferes with AID/input flow."""
        try:
            self.query_one("#status-bar", Label).update("STATUS: Command palette disabled in 3270 terminal")
        except Exception:
            pass

    def _write_transaction_report(self, trans_id: str, state: Dict[str, Any]) -> None:
        try:
            from omf.runtime.report import build_run_report, new_run_id, write_run_report

            screens = list(state.get("ran_screens") or [])
            if state.get("last_sent_map") and state.get("last_sent_map") not in screens:
                screens.append(state.get("last_sent_map"))
            codes = list(state.get("ran_codes") or [])
            if state.get("resp") is not None and str(state.get("resp")) not in codes:
                codes.append(str(state.get("resp")))
            report = build_run_report(
                run_id=new_run_id(),
                source_root=self.air.source_root,
                application_id=self.air.application_id,
                screens=screens,
                records=list(state.get("ran_records") or []),
                codes=codes,
                not_run=list(state.get("not_run") or []),
            )
            write_run_report(self.base_dir, report)
        except Exception:
            return

    def _find_map(self, map_name: str, mapset_name: str) -> Optional[BmsMap]:
        map_name = _first_token(map_name)
        mapset_name = _first_token(mapset_name)
        if mapset_name and mapset_name in self.air.mapsets:
            mset = self.air.mapsets[mapset_name]
            for m in mset.maps:
                if not map_name or m.name.upper() == map_name:
                    return m
        # fallback: search by map name across mapsets
        if map_name:
            for mset in self.air.mapsets.values():
                for m in mset.maps:
                    if m.name.upper() == map_name:
                        return m
        return None

    def _execute_transaction(self, trans_id: str, aid: bytes = b"\x7d") -> None:
        input_hex = self._build_receive_buffer().hex().upper() if self.current_bms_map else ""
        resp = self.client.run_transaction(trans_id, aid=aid, input_hex=input_hex)

        display = self.query_one("#display-widget", Terminal3270Display)
        status = self.query_one("#status-bar", Label)

        if not resp.get("ok"):
            err = resp.get("error") or "Unknown terminal/client error"
            self.screen_buf.clear()
            self.screen_buf.set_text(2, 2, f"ERROR: {str(err)[:70]}", color="red")
            self.screen_buf.set_text(4, 2, f"Host: {self.client.host}:{self.client.port} ({self.client.mode})", color="yellow")
            self.current_bms_map = None
            self._reset_field_state()
            display.update_screen()
            status.update(f"STATUS: ERROR | {self.client.host}:{self.client.port}")
            return

        state = resp.get("state") or {}
        self._write_transaction_report(trans_id, state)
        next_trans = (state.get("next_trans") or state.get("trans_id") or trans_id or "").upper()
        if next_trans:
            self.current_trans = next_trans

        sent_map = state.get("last_sent_map") or ""
        sent_mapset = state.get("last_sent_mapset") or ""
        sent_data_hex = state.get("last_sent_data_hex") or ""
        sent_text = state.get("last_sent_text") or ""
        try:
            sent_data = bytes.fromhex(sent_data_hex) if sent_data_hex else b""
        except Exception:
            sent_data = b""

        matched_map = self._find_map(sent_map, sent_mapset)
        if matched_map:
            self.current_bms_map = matched_map
            self.last_sent_map_data = sent_data
            self.screen_buf.load_bms_map(matched_map, sent_data, dataonly=bool(state.get("last_sent_dataonly")),
                erase=bool(state.get("last_sent_erase", True)),
                frset=bool(state.get("last_sent_frset")),
            )
            self._reset_field_state()
            # Seed displayed values so FSET/select chars survive confirm without retype
            for field in self.screen_buf.editable_fields:
                name = field.get("name")
                shown = (field.get("value") or "").rstrip()
                if name and shown and name not in self.field_input_values:
                    self.field_input_values[name] = shown
        else:
            self.current_bms_map = None
            self.last_sent_map_data = b""
            self.screen_buf.clear()
            self.screen_buf.field_state, self.screen_buf._state_map = {}, None  # map no longer on screen
            if sent_text:
                for i, line in enumerate(str(sent_text).splitlines()[:24]):
                    self.screen_buf.set_text(i, 0, line[:80], color="green")
            else:
                msg = state.get("message") or ""
                self.screen_buf.set_text(2, 2, f"TRANSACTION: {trans_id.upper()}", color="green")
                self.screen_buf.set_text(4, 2, f"NEXT: {self.current_trans}", color="cyan")
                if msg:
                    self.screen_buf.set_text(6, 2, str(msg)[:76], color="yellow")
                if state.get("abend"):
                    self.screen_buf.set_text(8, 2, f"ABEND: {state.get('abend')}", color="red")
            self._reset_field_state()

        display.update_screen()
        self._sync_input_for_current_field(update_status=False)
        try:
            status = self.query_one("#status-bar", Label)
            req_id = str(resp.get("request_id") or "")[:8]
            resp_code = state.get("resp")
            resp2 = state.get("resp2")
            abend = state.get("abend") or ""
            msg = state.get("message") or ""
            next_trans = self.current_trans
            map_name = state.get("last_sent_map") or ""
            aid_name = {
                b"\x7d": "ENTER", b"\xf3": "PF3", b"\xf7": "PF7", b"\xf8": "PF8",
                b"\xf1": "PF1", b"\xf2": "PF2", b"\xf4": "PF4", b"\xf5": "PF5", b"\xf6": "PF6",
                b"\xf9": "PF9", b"\x7a": "PF10", b"\x7b": "PF11", b"\x7c": "PF12",
                b"\x6d": "CLEAR", b"\x6c": "PA1", b"\x6e": "PA2", b"\x6b": "PA3",
            }.get(aid, aid.hex().upper())
            parts = [f"STATUS: AID={aid_name}", f"TXN={trans_id.upper()}"]
            if next_trans:
                parts.append(f"NEXT={next_trans}")
            if resp_code is not None:
                parts.append(f"RESP={resp_code}")
            if resp2 not in (None, 0, "0"):
                parts.append(f"RESP2={resp2}")
            if abend:
                parts.append(f"ABEND={abend}")
            if map_name:
                parts.append(f"MAP={map_name}")
            if msg and not abend:
                parts.append(str(msg)[:40])
            if req_id:
                parts.append(f"[{req_id}]")
            status.update(" ".join(parts))
        except Exception:
            pass

    def _fallback_input_field_name(self) -> Optional[str]:
        """BMS name for typed Input when editable_fields is empty (e.g. attr/runtime mismatch).

        Prefer the first named unprotected, non-ASKIP field on the active map.
        """
        if not self.current_bms_map:
            return None
        for f in self.current_bms_map.fields:
            name = getattr(f, "name", None)
            if not name:
                continue
            if bool(getattr(f, "attr_prot", False)) or bool(getattr(f, "attr_skip", False)):
                continue
            return str(name)
        return None

    def _capture_input_widget_to_field(self, val: Optional[str] = None) -> None:
        """Store the Input widget value into field_input_values for the active map field."""
        if not self.current_bms_map:
            return
        if val is None:
            try:
                val = self.query_one("#main-input", Input).value
            except Exception:
                return
        fields = self.screen_buf.editable_fields or []
        name: Optional[str] = None
        if fields:
            idx = self.current_field_index
            if idx < 0 or idx >= len(fields):
                idx = 0
            name = fields[idx].get("name")
        if not name:
            name = self._fallback_input_field_name()
        if name:
            self.field_input_values[name] = val if val is not None else ""

    def action_submit_enter(self) -> None:
        inp_widget = self.query_one("#main-input", Input)
        val = inp_widget.value

        # Allow transaction ID entry when no editable map fields
        if (not self.current_bms_map or not self.screen_buf.editable_fields) and val.strip().upper() in self.air.transactions:
            self.current_trans = val.strip().upper()
            inp_widget.value = ""
            self._execute_transaction(self.current_trans, aid=b"\x7d")
            return

        # Always capture typed Input into the active map field before packing RECEIVE.
        self._capture_input_widget_to_field(val)
        inp_widget.value = ""
        self._execute_transaction(self.current_trans, aid=b"\x7d")
        self._sync_input_for_current_field(update_status=False)

    def action_next_field(self) -> None:
        fields = self.screen_buf.editable_fields if self.current_bms_map else []
        if not fields:
            return
        try:
            inp_widget = self.query_one("#main-input", Input)
            field = fields[self.current_field_index]
            name = field.get("name")
            if name:
                self.field_input_values[name] = inp_widget.value
        except Exception:
            pass
        self.current_field_index = (self.current_field_index + 1) % len(fields)
        self._sync_input_for_current_field()

    def action_prev_field(self) -> None:
        fields = self.screen_buf.editable_fields if self.current_bms_map else []
        if not fields:
            return
        try:
            inp_widget = self.query_one("#main-input", Input)
            field = fields[self.current_field_index]
            name = field.get("name")
            if name:
                self.field_input_values[name] = inp_widget.value
        except Exception:
            pass
        self.current_field_index = (self.current_field_index - 1) % len(fields)
        self._sync_input_for_current_field()

    def _submit_with_aid(self, aid: bytes) -> None:
        self._capture_input_widget_to_field()
        self._execute_transaction(self.current_trans, aid=aid)
        try:
            self.query_one("#main-input", Input).value = ""
        except Exception:
            pass
        self._sync_input_for_current_field(update_status=False)

    def action_submit_f3(self) -> None:
        self._submit_with_aid(b"\xf3")

    def action_submit_f7(self) -> None:
        self._submit_with_aid(b"\xf7")

    def action_submit_f8(self) -> None:
        self._submit_with_aid(b"\xf8")

    def on_unmount(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass
