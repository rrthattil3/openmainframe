"""Symbolic-only BMS DSECT discovery and layout-aware buffer I/O."""

from pathlib import Path

from omf.discovery.bms.parser import BmsParser
from omf.discovery.engine import DiscoveryEngine
from omf.model.air import BmsField, BmsMap
from omf.runtime.terminal.screen import ScreenBuffer

# Evidenced DSATTS-style layout (C/H before O; data at +5), modeled on past-app-f PDA001M.
_DSATTS_SYMBOLIC = """\
       01  PDA001I.
           02  FILLER PIC X(12).
           02  PDADATEL    COMP  PIC  S9(4).
           02  PDADATEF    PICTURE X.
           02  FILLER REDEFINES PDADATEF.
             03 PDADATEA    PICTURE X.
           02  FILLER   PICTURE X(2).
           02  PDADATEI  PIC X(8).
           02  PDATERML    COMP  PIC  S9(4).
           02  PDATERMF    PICTURE X.
           02  FILLER REDEFINES PDATERMF.
             03 PDATERMA    PICTURE X.
           02  FILLER   PICTURE X(2).
           02  PDATERMI  PIC X(8).
           02  MENUSELL    COMP  PIC  S9(4).
           02  MENUSELF    PICTURE X.
           02  FILLER REDEFINES MENUSELF.
             03 MENUSELA    PICTURE X.
           02  FILLER   PICTURE X(2).
           02  MENUSELI  PIC X(1).
       01  PDA001O REDEFINES PDA001I.
           02  FILLER PIC X(12).
           02  FILLER PICTURE X(3).
           02  PDADATEC    PICTURE X.
           02  PDADATEH    PICTURE X.
           02  PDADATEO  PIC X(8).
           02  FILLER PICTURE X(3).
           02  PDATERMC    PICTURE X.
           02  PDATERMH    PICTURE X.
           02  PDATERMO  PIC X(8).
           02  FILLER PICTURE X(3).
           02  MENUSELC    PICTURE X.
           02  MENUSELH    PICTURE X.
           02  MENUSELO  PIC X(1).
"""


def test_looks_like_symbolic_map_detects_dsatts():
    assert BmsParser.looks_like_symbolic_map(_DSATTS_SYMBOLIC)
    assert not BmsParser.looks_like_symbolic_map("       01  FOO.\n           02 BAR PIC X.")


def test_parse_symbolic_copybook_dsatts_layout(tmp_path: Path):
    path = tmp_path / "PDA001M.data"
    path.write_text(_DSATTS_SYMBOLIC, encoding="latin-1")
    mset = BmsParser.parse_symbolic_copybook(str(path))
    assert mset is not None
    assert mset.name == "PDA001M"
    assert mset.symbolic_only is True
    assert len(mset.maps) == 1
    m = mset.maps[0]
    assert m.name == "PDA001"
    assert m.symbolic_only is True
    assert m.data_offset == 5
    names = [f.name for f in m.fields]
    assert names == ["PDADATE", "PDATERM", "MENUSEL"]
    assert m.fields[0].length == 8
    assert m.fields[2].length == 1
    assert m.fields[0].data_offset == 5
    # No invented INITIAL literals
    assert all(f.initial_text is None for f in m.fields)


def test_discovery_registers_symbolic_when_no_bms(tmp_path: Path):
    app = tmp_path / "app"
    (app / "maps").mkdir(parents=True)
    (app / "maps" / "PDA001M.data").write_text(_DSATTS_SYMBOLIC, encoding="latin-1")
    # Minimal COBOL so discovery treats this as a single app root with programs.
    (app / "PROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    # CSD so child-root heuristics are satisfied when nested; here we scan app directly.
    air = DiscoveryEngine(app).discover()
    assert "PDA001M" in air.mapsets
    assert air.mapsets["PDA001M"].symbolic_only is True
    assert air.mapsets["PDA001M"].maps[0].data_offset == 5


def test_discovery_bms_macro_wins_over_symbolic(tmp_path: Path):
    app = tmp_path / "app"
    (app / "maps").mkdir(parents=True)
    (app / "maps" / "SET1.bms").write_text(
        "SET1   DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL,CTRL=FREEKB\n"
        "MAPA   DFHMDI SIZE=(24,80)\n"
        "F1     DFHMDF POS=(1,1),LENGTH=5,INITIAL='HELLO',ATTRB=(PROT)\n"
        "       DFHMSD TYPE=FINAL\n",
        encoding="utf-8",
    )
    # Competing symbolic with same mapset stem would be SET1.data — different content
    (app / "maps" / "SET1.data").write_text(
        "       01  MAPAI.\n"
        "           02  FILLER PIC X(12).\n"
        "           02  F1L COMP PIC S9(4).\n"
        "           02  F1A PICTURE X.\n"
        "           02  FILLER PICTURE X(2).\n"
        "           02  F1I PIC X(5).\n"
        "       01  MAPAO REDEFINES MAPAI.\n"
        "           02  FILLER PIC X(12).\n"
        "           02  FILLER PICTURE X(3).\n"
        "           02  F1C PICTURE X.\n"
        "           02  F1H PICTURE X.\n"
        "           02  F1O PIC X(5).\n",
        encoding="latin-1",
    )
    (app / "PROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    air = DiscoveryEngine(app).discover()
    assert "SET1" in air.mapsets
    assert air.mapsets["SET1"].symbolic_only is False
    # Macro INITIAL preserved
    assert air.mapsets["SET1"].maps[0].fields[0].initial_text == "HELLO"
    # Companion symbolic DSECT I/O geometry is merged (FILLER X(2) → data@5)
    assert air.mapsets["SET1"].maps[0].data_offset == 5
    assert air.mapsets["SET1"].maps[0].block_overhead == 5
    assert air.mapsets["SET1"].maps[0].fields[0].data_offset == 5
    assert air.mapsets["SET1"].maps[0].fields[0].block_overhead == 5


def test_dsatts_buffer_round_trip_data_at_plus_5():
    m = BmsMap(
        name="PDA001",
        symbolic_only=True,
        data_offset=5,
        fields=[
            BmsField(name="PDADATE", line=1, column=1, length=8, data_offset=5),
            BmsField(name="MENUSEL", line=2, column=1, length=1, data_offset=5, attr_prot=False),
        ],
    )
    sb = ScreenBuffer()
    packed = sb.pack_input_buffer(m, {"MENUSEL": "1", "PDADATE": "01/01/26"})
    # 12 + (5+8) + (5+1) = 31
    assert len(packed) == 31
    # PDADATE I at offset 12+5=17
    assert packed[17:25] == b"01/01/26"
    # MENUSEL I at offset 12+13+5=30
    assert packed[30:31] == b"1"

    vals = sb._extract_symbolic_values(m, packed)
    assert vals["PDADATE"] == "01/01/26"
    assert vals["MENUSEL"] == "1"

    # Output-style buffer with values at +5
    out_buf = bytearray(b"\x00" * 31)
    out_buf[17:25] = b"12/31/99"
    out_buf[30:31] = b"9"
    sb.load_bms_map(m, bytes(out_buf))
    rendered = sb.render_text().splitlines()
    # Row 0 is symbolic-only banner; fields shifted down with name= labels
    assert "SYMBOLIC-ONLY" in rendered[0]
    assert "12/31/99" in rendered[1]
    assert "9" in rendered[2]


def test_omf_overlay_layout_still_uses_plus_3():
    """Regression: OMF-generated (+3) maps keep prior extract/pack behavior."""
    m = BmsMap(
        name="MAPA",
        fields=[
            BmsField(name="F1", line=1, column=1, length=5, initial_text="AAAAA", attr_prot=True),
            BmsField(name="F2", line=1, column=10, length=6, attr_prot=False),
        ],
    )
    sb = ScreenBuffer()
    packed = sb.pack_input_buffer(m, {"F2": "XYZ"})
    assert len(packed) == 33
    assert packed[15:20] == b"AAAAA"
    assert packed[25:31] == b"XYZ   "
    vals = sb._extract_symbolic_values(m, packed)
    assert vals["F1"] == "AAAAA"
    assert vals["F2"] == "XYZ   "


# CardDemo COSGN-style: L+F+FILLER(4)+I → data@7, block 7+n
_CARDDEMO_COSGN_SYMBOLIC = """\
       01  COSGN0AI.
           02  FILLER PIC X(12).
           02  USERIDL    COMP  PIC  S9(4).
           02  USERIDF    PICTURE X.
           02  FILLER REDEFINES USERIDF.
             03 USERIDA    PICTURE X.
           02  FILLER   PICTURE X(4).
           02  USERIDI  PIC X(8).
           02  PASSWDL    COMP  PIC  S9(4).
           02  PASSWDF    PICTURE X.
           02  FILLER REDEFINES PASSWDF.
             03 PASSWDA    PICTURE X.
           02  FILLER   PICTURE X(4).
           02  PASSWDI  PIC X(8).
       01  COSGN0AO REDEFINES COSGN0AI.
           02  FILLER PIC X(12).
           02  FILLER PICTURE X(3).
           02  USERIDC    PICTURE X.
           02  USERIDP    PICTURE X.
           02  USERIDH    PICTURE X.
           02  USERIDV    PICTURE X.
           02  USERIDO  PIC X(8).
           02  FILLER PICTURE X(3).
           02  PASSWDC    PICTURE X.
           02  PASSWDP    PICTURE X.
           02  PASSWDH    PICTURE X.
           02  PASSWDV    PICTURE X.
           02  PASSWDO  PIC X(8).
"""


def test_carddemo_filler4_layout_data_at_plus_7(tmp_path: Path):
    path = tmp_path / "COSGN00.CPY"
    path.write_text(_CARDDEMO_COSGN_SYMBOLIC, encoding="latin-1")
    mset = BmsParser.parse_symbolic_copybook(str(path))
    assert mset is not None
    m = mset.maps[0]
    assert m.data_offset == 7
    assert m.block_overhead == 7
    assert [f.name for f in m.fields] == ["USERID", "PASSWD"]

    sb = ScreenBuffer()
    packed = sb.pack_input_buffer(m, {"USERID": "ADMIN001", "PASSWD": "PASSWORD"})
    # 12 + (7+8) + (7+8) = 42
    assert len(packed) == 42
    assert packed[12 + 7 : 12 + 7 + 8] == b"ADMIN001"
    assert packed[12 + 15 + 7 : 12 + 15 + 7 + 8] == b"PASSWORD"
    vals = sb._extract_symbolic_values(m, packed)
    assert vals["USERID"].strip() == "ADMIN001"
    assert vals["PASSWD"].strip() == "PASSWORD"


def test_carddemo_physical_bms_merges_cosgn_geometry(tmp_path: Path):
    app = tmp_path / "app"
    (app / "bms").mkdir(parents=True)
    (app / "cpy-bms").mkdir(parents=True)
    (app / "bms" / "COSGN00.bms").write_text(
        "COSGN00  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL,CTRL=FREEKB,DSATTS=(COLOR,HILIGHT),MAPATTS=(COLOR,HILIGHT)\n"
        "COSGN0A  DFHMDI SIZE=(24,80)\n"
        "USERID   DFHMDF POS=(19,43),LENGTH=8,ATTRB=(UNPROT,IC)\n"
        "PASSWD   DFHMDF POS=(20,43),LENGTH=8,ATTRB=(UNPROT,DRK)\n"
        "         DFHMSD TYPE=FINAL\n",
        encoding="utf-8",
    )
    (app / "cpy-bms" / "COSGN00.CPY").write_text(_CARDDEMO_COSGN_SYMBOLIC, encoding="latin-1")
    (app / "PROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    air = DiscoveryEngine(app).discover()
    mset = air.mapsets["COSGN00"]
    assert mset.symbolic_only is False
    m = mset.maps[0]
    assert m.data_offset == 7
    assert m.block_overhead == 7
    by_name = {f.name: f for f in m.fields if f.name}
    assert by_name["USERID"].data_offset == 7
    assert by_name["USERID"].block_overhead == 7
    # Physical POS preserved
    assert by_name["USERID"].line == 19
    assert by_name["USERID"].column == 43

    sb = ScreenBuffer()
    packed = sb.pack_input_buffer(m, {"USERID": "ADMIN001", "PASSWD": "PASSWORD"})
    assert len(packed) == 42
    vals = sb._extract_symbolic_values(m, packed)
    assert vals["USERID"].strip() == "ADMIN001"
    assert vals["PASSWD"].strip() == "PASSWORD"


def test_cobill_carddemo_geometry_paints_balance_and_message():
    """CB00 blank-after-READ: COBIL0A SEND buffer must unpack with FILLER X(4) (7/7)."""
    from omf.model.air import AIRModel

    air_path = Path(__file__).resolve().parents[2] / ".omf" / "application-model.json"
    if not air_path.is_file():
        return
    air = AIRModel.model_validate_json(air_path.read_text())
    m = air.mapsets["COBIL00"].maps[0]
    assert m.data_offset == 7
    assert m.block_overhead == 7
    sb = ScreenBuffer()
    packed = sb.pack_input_buffer(
        m,
        {
            "TRNNAME": "CB00",
            "TITLE01": "AWS Mainframe Modernization",
            "CURDATE": "12/11/26",
            "PGMNAME": "COBIL00C",
            "TITLE02": "CardDemo",
            "CURTIME": "13:55:00",
            "ACTIDIN": "00000000050",
            "CURBAL": "+000000999.99",
            "CONFIRM": " ",
            "ERRMSG": "Confirm to make a bill payment...",
        },
    )
    assert len(packed) == 294
    vals = sb._extract_symbolic_values(m, packed)
    assert vals["CURBAL"].startswith("+000000999.99")
    assert "Confirm to make a bill payment" in vals["ERRMSG"]
    sb.load_bms_map(m, packed)
    text = sb.render_text()
    assert "+000000999.99" in text
    assert "Confirm to make a bill payment" in text
    assert "Bill Payment" in text

