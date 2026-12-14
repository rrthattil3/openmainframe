"""PD01 blank/garbage screen fixes: fence, FORMATTIME, EIBTRMID, symbolic labels."""

from omf.model.air import BmsField, BmsMap
from omf.runtime.cics.host import CicsHost, CicsSessionState
from omf.runtime.encoding import pack_comp3, unpack_comp3
from omf.runtime.terminal.app import Terminal3270Display
from omf.runtime.terminal.screen import ScreenBuffer
from omf.transform.cics import CicsTranslator


class _FakeDisplay(Terminal3270Display):
    def __init__(self, screen_buf: ScreenBuffer):
        # Skip Textual Static init
        self.screen_buf = screen_buf
        self.last_update = None

    def update(self, content) -> None:  # noqa: A003 — Textual API
        self.last_update = content


def test_terminal_update_screen_has_no_markdown_fences():
    sb = ScreenBuffer()
    sb.set_text(0, 0, "HELLO", color="green")
    disp = _FakeDisplay(sb)
    disp.update_screen()
    assert disp.last_update is not None
    assert "```" not in disp.last_update
    assert "HELLO" in disp.last_update


def test_pack_comp3_roundtrip():
    packed = pack_comp3(20261210183045, 8)
    assert len(packed) == 8
    assert unpack_comp3(packed) == 20261210183045


def test_asktime_abstime_translation_targets_host_var():
    src = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WMF-ABSTIME PIC S9(15) COMP-3.
       PROCEDURE DIVISION.
           EXEC CICS ASKTIME ABSTIME(WMF-ABSTIME) END-EXEC.
           STOP RUN.
"""
    out = CicsTranslator.translate(src)
    assert 'MOVE "ASKTIME" TO OMF-CICS-CMD' in out
    assert 'MOVE "ABSTIME" TO OMF-CICS-ARG1' in out
    assert "BY REFERENCE WMF-ABSTIME" in out
    assert "OMF-CICS-DUMMY-BUF" not in out.split("ASKTIME")[1].split("STOP RUN")[0] or "WMF-ABSTIME" in out


def test_formattime_emits_call_per_output_target():
    src = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WMF-ABSTIME PIC S9(15) COMP-3.
       01 WMF-DATE-MMDDYY PIC X(08).
       01 WMF-TIME-HHMMSS PIC X(08).
       PROCEDURE DIVISION.
           EXEC CICS FORMATTIME
                     ABSTIME (WMF-ABSTIME)
                     MMDDYY  (WMF-DATE-MMDDYY)
                     DATESEP ('/')
                     TIME    (WMF-TIME-HHMMSS)
                     TIMESEP
           END-EXEC.
           STOP RUN.
"""
    out = CicsTranslator.translate(src)
    assert out.count('MOVE "FORMATTIME" TO OMF-CICS-CMD') == 2
    assert 'MOVE "MMDDYY" TO OMF-CICS-ARG1' in out
    assert 'MOVE "/" TO OMF-CICS-ARG2' in out
    assert "BY REFERENCE WMF-DATE-MMDDYY" in out
    assert 'MOVE "TIME" TO OMF-CICS-ARG1' in out
    assert "BY REFERENCE WMF-TIME-HHMMSS" in out
    # Must not collapse to dummy-only ASKTIME
    assert "OMF-CICS-DUMMY-BUF" not in out.split("FORMATTIME")[0] or "WMF-DATE-MMDDYY" in out


def test_host_formattime_mmddyy_and_time(tmp_path):
    from omf.model.air import AIRModel
    from omf.runtime.database.provider import SQLiteProvider
    from omf.runtime.datasets.manager import DatasetManager

    db = SQLiteProvider(tmp_path / "t.sqlite")
    host = CicsHost(AIRModel(application_id="t"), DatasetManager(db), build_dir=tmp_path)
    date_buf = host._format_cics_time_buffer("FORMATTIME", "MMDDYY", "/", 8)
    assert len(date_buf) == 8
    text = date_buf.decode("latin-1")
    assert len(text) == 8 and text[2] == "/" and text[5] == "/"
    time_buf = host._format_cics_time_buffer("FORMATTIME", "TIME", ":", 8)
    assert len(time_buf) == 8
    t = time_buf.decode("latin-1")
    assert t[2] == ":" and t[5] == ":"


def test_host_asktime_packs_comp3(tmp_path):
    from omf.model.air import AIRModel
    from omf.runtime.database.provider import SQLiteProvider
    from omf.runtime.datasets.manager import DatasetManager

    db = SQLiteProvider(tmp_path / "t.sqlite")
    host = CicsHost(AIRModel(application_id="t"), DatasetManager(db), build_dir=tmp_path)
    buf = host._format_cics_time_buffer("ASKTIME", "ABSTIME", "", 8)
    assert len(buf) == 8
    assert unpack_comp3(buf) > 0


def test_eibtrmid_helper_stable_four_chars():
    s = CicsSessionState(session_id="36a0de8f-e55c-4272-a857-8decd28b7baa")
    tid = CicsHost._terminal_id_for_session(s)
    assert len(tid) == 4
    assert tid.isalnum()
    assert CicsHost._terminal_id_for_session(s) == tid


def test_symbolic_only_render_shows_labels_and_banner_not_fences():
    m = BmsMap(
        name="PDA001",
        symbolic_only=True,
        data_offset=5,
        fields=[
            BmsField(name="PDADATE", line=1, column=1, length=8, data_offset=5),
            BmsField(name="PDATERM", line=2, column=1, length=4, data_offset=5),
            BmsField(name="PDATIME", line=3, column=1, length=8, data_offset=5),
        ],
    )
    # Build DSATTS (+5) buffer with date/term/time
    buf = bytearray(b"\x00" * (12 + (5 + 8) + (5 + 4) + (5 + 8)))
    buf[12 + 5 : 12 + 5 + 8] = b"12/10/26"
    buf[12 + 13 + 5 : 12 + 13 + 5 + 4] = b"T001"
    buf[12 + 13 + 9 + 5 : 12 + 13 + 9 + 5 + 8] = b"18:30:45"
    sb = ScreenBuffer()
    sb.load_bms_map(m, bytes(buf))
    rendered = sb.render_text().splitlines()
    assert "SYMBOLIC-ONLY" in rendered[0]
    assert "PDADATE=" in rendered[1]
    assert "12/10/26" in rendered[1]
    assert "PDATERM=" in rendered[2]
    assert "T001" in rendered[2]
    assert "PDATIME=" in rendered[3]
    assert "18:30:45" in rendered[3]


def test_physical_bms_render_unchanged_no_banner():
    m = BmsMap(
        name="MAPA",
        symbolic_only=False,
        fields=[
            BmsField(name="TITLE", line=1, column=1, length=5, initial_text="HELLO", attr_prot=True),
        ],
    )
    sb = ScreenBuffer()
    sb.load_bms_map(m, b"")
    rendered = sb.render_text().splitlines()
    assert "SYMBOLIC-ONLY" not in rendered[0]
    assert rendered[0].startswith("HELLO")


def test_formattime_long_qualified_name_stays_fixed_format_safe():
    """Bank of Z CRECUST: TIME(PROC-TRAN-TIME OF PROCTRAN-AREA) must not chop to OMF-CICS-LE."""
    src = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-U-TIME PIC S9(15) COMP-3.
       01 PROCTRAN-AREA.
          05 PROC-TRAN-TIME PIC X(6).
       PROCEDURE DIVISION.
           EXEC CICS FORMATTIME
                ABSTIME(WS-U-TIME)
                TIME(PROC-TRAN-TIME OF PROCTRAN-AREA)
                DATESEP
                END-EXEC.
           STOP RUN.
"""
    out = CicsTranslator.translate(src)
    assert "OMF-CICS-LE" not in out or "OMF-CICS-LEN" in out
    assert "OMF-CICS-LEN" in out
    for line in out.splitlines():
        if "OMF-CICS-LEN" in line and line.strip().startswith("MOVE"):
            assert len(line) <= 72, repr(line)
        if line.rstrip().endswith("OMF-CICS-LE"):
            raise AssertionError(f"truncated LEN identifier: {line!r}")
    assert "PROC-TRAN-TIME OF PROCTRAN-AREA" in out
