"""Regression tests for OMF v3.0.1 spec fixes."""

from omf.preproc.engine import PreprocessorEngine
from omf.preproc.signature import clean_exec_statement, first_verb
from omf.transform.dli import DliTranslator
from omf.transform.sql import SqlTranslator


def test_fixed_format_sequence_numbers_do_not_pollute_exec_verb():
    stmt = "061700 SYNCPOINT 061800"
    assert first_verb(stmt) == "SYNCPOINT"
    assert clean_exec_statement(stmt) == "SYNCPOINT"


def test_preprocessor_does_not_mark_sequence_numbered_known_constructs_unknown():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       PROCEDURE DIVISION.
061700     EXEC CICS SYNCPOINT 061800
061900     END-EXEC.
035500     EXEC SQL DECLARE C-TR-TYPE-BACKWARD CURSOR FOR 035600
035600     SELECT A FROM B 035700
035700     END-EXEC.
           GOBACK.
"""
    engine = PreprocessorEngine(resolver=None)
    result = engine.preprocess(src, source_path="T.cbl")
    verbs = [u.get("verb") for u in result.unresolved]
    assert "061700" not in verbs
    assert "035500" not in verbs
    # Known constructs should be handled deterministically (no AI required).
    assert not any(u.get("verb", "").isdigit() for u in result.unresolved)


def test_sql_declare_cursor_in_working_storage_is_not_procedural():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. COTRTLIC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE C-TR-TYPE-FORWARD CURSOR FOR
               SELECT ACCT FROM ACCTTAB
           END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL OPEN C-TR-TYPE-FORWARD END-EXEC.
           GOBACK.
"""
    out, reports = SqlTranslator.translate(src, source_file="COTRTLIC.cbl")
    # Declarative comment is fine in DATA DIVISION; procedural OMFSQL call is not.
    ws_section = out.split("PROCEDURE DIVISION.")[0]
    assert "CALL 'OMFSQL'" not in ws_section
    assert "MOVE \"DECLARE\" TO OMF-SQL-OP" not in ws_section
    assert "OMF SQL DECLARATIVE" in ws_section
    # Cursor OPEN in PROCEDURE DIVISION should still dispatch.
    proc_section = out.split("PROCEDURE DIVISION.")[1]
    assert "CALL 'OMFSQL'" in proc_section
    assert any(r.get("status") == "supported" for r in reports)


def test_dli_plain_segment_name_emitted_as_literal():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. COPAUA0C.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 DIB.
          05 DIBSTAT PIC XX.
       PROCEDURE DIVISION.
           EXEC DLI GU SEGMENT(PAUTSUM0) INTO(PENDING-AUTH-SUMMARY) END-EXEC.
           GOBACK.
"""
    out, reports = DliTranslator.translate_reported(src)
    assert 'MOVE "PAUTSUM0" TO OMF-DLI-SEG' in out
    assert "MOVE PAUTSUM0 TO OMF-DLI-SEG" not in out
    assert any(r.get("status") == "supported" for r in reports)


def test_sequence_numbered_sql_cics_constructs_recognized_as_known():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
035500     EXEC SQL DECLARE C1 CURSOR FOR 035600
035600     SELECT A FROM B 035700
035700     END-EXEC.
       PROCEDURE DIVISION.
035800     EXEC SQL INCLUDE SQLCA 035900
036000     END-EXEC.
036100     EXEC SQL OPEN C1 036200
036300     END-EXEC.
036400     EXEC SQL FETCH C1 INTO :WS-A 036500
036600     END-EXEC.
036700     EXEC SQL CLOSE C1 036800
036900     END-EXEC.
037000     EXEC SQL SELECT A INTO :WS-A FROM B 037100
037200     END-EXEC.
037300     EXEC SQL INSERT INTO T (A) VALUES (:WS-A) 037400
037500     END-EXEC.
037600     EXEC SQL UPDATE T SET A = :WS-A 037700
037800     END-EXEC.
037900     EXEC SQL DELETE FROM T WHERE A = :WS-A 038000
038100     END-EXEC.
061700     EXEC CICS SYNCPOINT 061800
061900     END-EXEC.
           GOBACK.
"""
    engine = PreprocessorEngine(resolver=None)
    result = engine.preprocess(src, source_path="T.cbl")
    assert not any((u.get("verb") or "").isdigit() for u in result.unresolved)
    assert not any(u.get("verb") == "061700" for u in result.unresolved)
    assert not any(u.get("verb") == "035500" for u in result.unresolved)
