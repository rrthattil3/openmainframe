import re

from omf.compiler.engine import BuildEngine
from omf.runtime.easytrieve.interpreter import EasytrieveInterpreter
from omf.transform.cics import CicsTranslator
from omf.transform.format import wrap_fixed_format_line


def test_a19_integer_compute_division_truncates_like_ibm():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  A PIC 9(9).
       01  B PIC 9(9).
       01  R PIC 9(9).
       PROCEDURE DIVISION.
           COMPUTE R = (A / B) * B.
           GOBACK.
"""
    fixed = BuildEngine._fix_integer_division(src)
    assert "FUNCTION INTEGER-PART(A / B)" in fixed


def test_b2_using_redefines_rewritten_to_base():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       LINKAGE SECTION.
       01  BASE-AREA PIC X(10).
       01  MY-AREA REDEFINES BASE-AREA PIC X(10).
       PROCEDURE DIVISION USING MY-AREA.
           GOBACK.
"""
    fixed = BuildEngine._fix_using_redefines(src)
    assert "PROCEDURE DIVISION USING BASE-AREA" in fixed


def test_b1_wrap_fixed_format_line_continues_long_line():
    line = "           CALL 'OMFCICS' USING BY REFERENCE OMF-CICS-CMD BY REFERENCE OMF-CICS-ARG1 BY REFERENCE OMF-CICS-ARG2"
    wrapped = wrap_fixed_format_line(line, 72)
    assert len(wrapped) >= 2
    assert all(len(l) <= 72 for l in wrapped)
    assert wrapped[1][6] == '-'


def test_b1_cics_translate_handles_long_call_line():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       PROCEDURE DIVISION.
           EXEC CICS LINK PROGRAM('VERYLONGPROGRAMNAME') COMMAREA(WS-VERY-LONG-COMMAREA-NAME-FIELD) LENGTH(100) END-EXEC.
           GOBACK.
"""
    out = CicsTranslator.translate(src)
    for line in out.splitlines():
        if line.startswith('      *'):
            continue
        assert len(line) <= 72


def test_a17_formattime_extra_formats():
    from omf.runtime.cics.host import CicsHost
    host = CicsHost.__new__(CicsHost)
    # DDMMYYYY/MMDDYYYY/YYDDMM/FULLDATE/DATESTRING/SECONDS/DAYCOUNT/MILLISECONDS
    out = host._format_cics_time_buffer('FORMATTIME', 'DDMMYYYY', '', 8)
    assert len(out) == 8 and out[:2].isdigit()
    out = host._format_cics_time_buffer('FORMATTIME', 'MMDDYYYY', '/', 10)
    assert b'/' in out
    out = host._format_cics_time_buffer('FORMATTIME', 'FULLDATE', '', 8)
    assert len(out) == 8 and out.startswith(b'20')
    out = host._format_cics_time_buffer('FORMATTIME', 'SECONDS', '', 5)
    assert out.strip().isdigit()
    out = host._format_cics_time_buffer('FORMATTIME', 'DAYCOUNT', '', 8)
    assert out.strip().isdigit()
    out = host._format_cics_time_buffer('FORMATTIME', 'MILLISECONDS', '', 8)
    assert out.strip().isdigit()


def test_b9_easytrieve_do_while_and_display():
    prog = """
DEFINE X W 4 N 0 VALUE 0
JOB INPUT NULL
  DO WHILE X < 3
    DISPLAY X
    X = X + 1
  END-DO
  STOP
"""
    interp = EasytrieveInterpreter(prog, {})
    out = interp.run()
    assert '0' in out
    assert '1' in out
    assert '2' in out

def test_a16_read_rba_rejected_not_wrong_read():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       PROCEDURE DIVISION.
           EXEC CICS READ FILE('X') RIDFLD(K) RBA INTO(REC) END-EXEC.
           GOBACK.
"""
    out = CicsTranslator.translate(src)
    assert 'MOVE 16 TO OMF-CICS-RESP' in out
    assert "MOVE \"READ\" TO OMF-CICS-CMD" in out


def test_a16_read_generic_sets_flag_and_keylength():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       PROCEDURE DIVISION.
           EXEC CICS READ FILE('X') RIDFLD(K) KEYLENGTH(KL) GENERIC INTO(REC) END-EXEC.
           GOBACK.
"""
    out = CicsTranslator.translate(src)
    assert 'MOVE 8 TO OMF-CICS-FLAGS' in out or 'MOVE 8' in out
    assert 'KL' in out.upper()

def test_b1_sql_translate_wraps_long_lines():
    from omf.transform.sql import SqlTranslator
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-LONG-VAR-NAME PIC X(100).
       PROCEDURE DIVISION.
           EXEC SQL
             SELECT VERY_LONG_COLUMN_NAME INTO :WS-LONG-VAR-NAME FROM SOME_TABLE WHERE KEY = :WS-LONG-VAR-NAME
           END-EXEC.
           GOBACK.
"""
    out, _ = SqlTranslator.translate(src, "T.cbl")
    for line in out.splitlines():
        if len(line) > 72 and not (len(line) > 6 and line[6] == '*'):
            # continuation/comment-safe; allow no overflow
            raise AssertionError(f"line too long ({len(line)}): {line!r}")
