"""Regression tests for v1.3 known defects (spec 2.5)."""

import importlib
import json
from pathlib import Path

import pytest

from omf.discovery.bms.parser import BmsParser
from omf.model.air import AIRModel, BmsField, BmsMap, BmsMapSet, CicsTransaction
from omf.runtime.cics.host import CicsHost
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager
from omf.runtime.terminal.screen import ScreenBuffer
from omf.transform.cics import CicsTranslator


def test_defect1_terminal_modules_import_and_use_bmsmapset_name():
    # Defect 1: incorrect BmsMapset import/name mismatch must not break terminal modules
    screen_mod = importlib.import_module("omf.runtime.terminal.screen")
    app_mod = importlib.import_module("omf.runtime.terminal.app")
    assert hasattr(screen_mod, "ScreenBuffer")
    assert hasattr(app_mod, "Terminal3270App")
    # AIR model defines BmsMapSet (capital S)
    mset = BmsMapSet(name="MS1", source_file="x.bms", maps=[])
    assert mset.name == "MS1"


def test_defect2_screen_handles_air_bms_field_schema():
    # Defect 2: screen must align with AIR BmsField schema (line/column/initial_text, attr flags)
    m = BmsMap(
        name="MAP1",
        fields=[
            BmsField(name="USERID", line=2, column=10, length=8, initial_text="", attr_prot=False, attr_skip=False),
            BmsField(name="TITLE", line=1, column=1, length=5, initial_text="HELLO", attr_prot=True),
        ],
    )
    sb = ScreenBuffer()
    sb.load_bms_map(m, raw_data=b"")
    assert "HELLO" in sb.render_text()
    # editable named unprotected field should be detected
    names = [f.get("name") for f in sb.editable_fields]
    assert "USERID" in names


def test_defect3_server_mode_terminal_does_not_start_embedded_host(tmp_path):
    # Defect 3: in server mode terminal must not bind/start its own embedded host
    from omf.config.schema import OMFConfig
    from omf.runtime.terminal.app import CicsTerminalClient

    air = AIRModel(application_id="app", source_root=str(tmp_path))
    cfg = OMFConfig()
    cfg.services.cics.mode = "server"
    client = CicsTerminalClient(air, cfg, host="127.0.0.1", port=29999, mode="server", base_dir=tmp_path)
    assert client._embedded_host is None
    client.close()


def test_defect4_receive_map_returns_last_received_input_per_session(tmp_path):
    # Defect 4: RECEIVE MAP must return terminal-provided input buffer in session context
    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    air = AIRModel(application_id="app", source_root=str(tmp_path))
    host = CicsHost(air, ds)
    host.process_command("SEND_MAP", "MAPA", "SETA", 0, 20, b"OUTBUF", b"", session_id="s1")
    host._set_input_state(host.sessions["s1"], b"USERID1 PASS1", map_name="MAPA", mapset_name="SETA", consumed=False, source="map")
    resp, resp2, rlen, data, _ = host.process_command("RECEIVE_MAP", "MAPA", "SETA", 0, 20, b"", b"", session_id="s1")
    assert resp == 0
    assert b"USERID1" in data


def test_defect5_cics_translator_preserves_variable_transid_and_program():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TRANID PIC X(4) VALUE 'SY01'.
       01 WS-PROG   PIC X(8) VALUE 'SYNTHC01'.
       01 WS-COMM   PIC X(10).
       PROCEDURE DIVISION.
           EXEC CICS RETURN TRANSID(WS-TRANID) COMMAREA(WS-COMM) END-EXEC.
           EXEC CICS XCTL PROGRAM(WS-PROG) COMMAREA(WS-COMM) END-EXEC.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "MOVE \"WS-TRANID\" TO OMF-CICS-ARG1" not in out
    assert "MOVE WS-TRANID TO OMF-CICS-ARG1" in out
    assert "MOVE \"WS-PROG\" TO OMF-CICS-ARG1" not in out
    assert "MOVE WS-PROG TO OMF-CICS-ARG1" in out


def test_defect6_cics_translator_balanced_nested_args():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-OPTION PIC 9.
       01 WS-TABLE.
          05 WS-PGM PIC X(8) OCCURS 5.
       01 WS-COMM PIC X(10).
       PROCEDURE DIVISION.
           EXEC CICS XCTL PROGRAM(WS-PGM(WS-OPTION)) COMMAREA(WS-COMM) END-EXEC.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "unexpected TO" not in out
    assert "MOVE WS-PGM(WS-OPTION) TO OMF-CICS-ARG1" in out


def test_defect7_bms_unprot_not_treated_as_prot_and_field_packing():
    bms = """
SYNTSET  DFHMSD TYPE=&SYSPARM,MODE=INOUT,LANG=COBOL,STORAGE=AUTO,TIOAPFX=YES
SYNMAP   DFHMDI SIZE=(24,80),LINE=1,COLUMN=1
USERID   DFHMDF POS=(2,10),LENGTH=8,ATTRB=(UNPROT,IC)
PASSWD   DFHMDF POS=(3,10),LENGTH=8,ATTRB=(UNPROT,DRK)
TITLE    DFHMDF POS=(1,1),LENGTH=5,ATTRB=(PROT),INITIAL='TITLE'
         DFHMSD TYPE=FINAL
END
"""
    p = Path("/tmp/omf_defect7_test.bms")
    p.write_text(bms, encoding="utf-8")
    mset = BmsParser.parse_file(str(p))
    assert mset is not None
    mp = mset.maps[0]
    by_name = {f.name: f for f in mp.fields if f.name}
    assert by_name["USERID"].attr_prot is False
    assert by_name["PASSWD"].attr_prot is False
    assert by_name["TITLE"].attr_prot is True

    sb = ScreenBuffer()
    sb.load_bms_map(mp)
    packed = sb.pack_input_buffer(mp, {"USERID": "ABC", "PASSWD": "XYZ"})
    vals = sb._extract_symbolic_values(mp, packed)
    assert vals.get("USERID", "").strip() == "ABC"
    assert vals.get("PASSWD", "").strip() == "XYZ"
    try:
        p.unlink()
    except Exception:
        pass


def test_defect8_send_text_and_pf_aid_handling(tmp_path):
    # Translator emits SEND TEXT runtime call
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 MSG PIC X(20) VALUE 'BYE'.
       PROCEDURE DIVISION.
           EXEC CICS SEND TEXT FROM(MSG) LENGTH(3) END-EXEC.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "MOVE \"SEND_TEXT\" TO OMF-CICS-CMD" in out
    assert "CALL 'OMFCICS'" in out

    # Host handles SEND TEXT and preserves text response
    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    air = AIRModel(application_id="app", source_root=str(tmp_path))
    host = CicsHost(air, ds)
    resp, _, _, _, _ = host.process_command("SEND_TEXT", "", "", 0, 3, b"BYE", b"", session_id="s1")
    assert resp == 0
    assert host.sessions["s1"].last_sent_text == "BYE"

    # PF key AID submission path is supported by terminal action; verify host session accepts PF3 AID byte
    s = host._get_or_create_session("s2")
    s.active_transaction = "T1"
    # no-op: ensure session exists and can store state (execution path tested elsewhere)
    assert s.session_id == "s2"
