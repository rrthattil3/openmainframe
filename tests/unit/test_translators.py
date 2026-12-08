"""Unit tests for deterministic source code translators."""

import pytest
from omf.transform.cics import CicsTranslator
from omf.transform.sql import SqlTranslator
from omf.transform.dli import DliTranslator
from omf.transform.format import FormatNormalizer


def test_format_normalizer_tabs():
    cobol_tabbed = "000100\tIDENTIFICATION DIVISION."
    norm = FormatNormalizer.normalize_fixed_format(cobol_tabbed)
    assert "\t" not in norm
    assert "IDENTIFICATION DIVISION." in norm


def test_cics_translator_exec_cics():
    cics_src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCICS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-VAR PIC X.
       PROCEDURE DIVISION.
           EXEC CICS SEND
                MAP('MYMAP')
                MAPSET('MYMAPSET')
           END-EXEC.
           GOBACK."""

    transformed = CicsTranslator.translate(cics_src)
    assert "EXEC CICS" not in transformed
    assert "CALL 'OMFCICS'" in transformed
    assert "COPY DFHEIBLK." in transformed
    assert "DFHCOMMAREA" in transformed


def test_sql_translator_exec_sql():
    sql_src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTSQL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL
               INCLUDE SQLCA
           END-EXEC.
           EXEC SQL DECLARE C1 CURSOR FOR SELECT A FROM B END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL OPEN C1 END-EXEC.
           EXEC SQL FETCH C1 INTO :WS-VAR END-EXEC.
           GOBACK."""

    transformed, report = SqlTranslator.translate(sql_src, source_file="TESTSQL.cbl")
    assert "EXEC SQL" not in transformed
    assert "COPY SQLCA." in transformed
    # Declaratives may be retained as comments in M1 scaffolding
    assert "DECLARE" in transformed and "*" in transformed
    # M1: no silent fabricated success stubs; runtime dispatch/reporting is used
    assert "MOVE 0 TO SQLCODE" not in transformed
    assert "CALL 'OMFSQL'" in transformed
    assert isinstance(report, list) and len(report) >= 1
    statuses = {item.get("status") for item in report}
    assert "unsupported" not in statuses or all(i.get("status") != "unsupported" for i in report if "INCLUDE" in i.get("statement","") or "OPEN" in i.get("statement","") or "FETCH" in i.get("statement",""))


def test_cics_apostrophe_in_name_does_not_hide_commands():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       AUTHOR. James O'Grady.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       PROCEDURE DIVISION.
           EXEC CICS RETURN END-EXEC.
           GOBACK.
"""
    out = CicsTranslator.translate(src)
    assert "CALL 'OMFCICS'" in out
    assert "EXEC CICS RETURN" not in out


def test_cics_translator_does_not_match_exec_cics_inside_strings():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 MSG PIC X(40).
       PROCEDURE DIVISION.
           DISPLAY 'EXEC CICS FETCH ANY failed. RESP='
                   MSG
           EXEC CICS SEND TEXT FROM(MSG) LENGTH(3) END-EXEC.
       WRITE-CUSTOMER-DB2 SECTION.
           GOBACK.
"""
    out = CicsTranslator.translate(src)
    assert "WRITE-CUSTOMER-DB2 SECTION" in out
    assert "DISPLAY 'EXEC CICS FETCH ANY failed. RESP='" in out
    assert "DISPLAY '           CONTINUE" not in out


def test_cics_maponly_does_not_invent_symbolic_area():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       PROCEDURE DIVISION.
           EXEC CICS SEND MAP('BNK1CCM') MAPONLY END-EXEC.
           GOBACK.
"""
    out = CicsTranslator.translate(src)
    assert "BNK1CCMO" not in out
    assert "OMF-CICS-DUMMY-BUF" in out


def test_cics_dfhvalue_rewritten_to_cvda():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-UCTRANS PIC S9(8) COMP.
       PROCEDURE DIVISION.
           IF WS-UCTRANS = DFHVALUE(UCTRAN)
              MOVE DFHVALUE(NOUCTRAN) TO WS-UCTRANS
           END-IF.
           GOBACK.
"""
    out = CicsTranslator.translate(src)
    assert "DFHVALUE" not in out
    assert "353" in out
    assert "354" in out


def test_bms_occurs_emitted_on_symbolic_field():
    from omf.discovery.bms.parser import BmsParser
    from omf.model.air import BmsField, BmsMap, BmsMapSet

    mset = BmsMapSet(
        name="BNK1ACC",
        source_file="BNK1ACC.bms",
        maps=[
            BmsMap(
                name="BNK1ACC",
                fields=[
                    BmsField(name="ACCOUNT", line=9, column=1, length=79, occurs=10),
                ],
            )
        ],
    )
    cpy = BmsParser.generate_symbolic_copybook(mset)
    assert "ACCOUNTO  PIC X(79) OCCURS 10 TIMES." in cpy
    assert "ACCOUNTI  PIC X(79) OCCURS 10 TIMES." in cpy


def test_sql_generated_lines_fit_fixed_format_col72():
    sql_src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTSQL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL
               INCLUDE SQLCA
           END-EXEC.
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT ACCOUNT_NUMBER, ACCOUNT_TYPE, BALANCE
               FROM ACCOUNTS WHERE CUSTOMER_ID = :WS-CUST
           END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL OPEN C1 END-EXEC.
           EXEC SQL FETCH C1 INTO :WS-ACCT, :WS-TYPE, :WS-BAL END-EXEC.
           EXEC SQL CLOSE C1 END-EXEC.
           GOBACK."""
    transformed, _ = SqlTranslator.translate(sql_src, source_file="TESTSQL.cbl")
    for i, line in enumerate(transformed.splitlines(), 1):
        assert len(line) <= 72, f"line {i} exceeds col 72 ({len(line)}): {line!r}"
    assert "CALL 'OMFSQL'" in transformed


def test_sql_declarative_comment_wraps_fixed_format_col72():
    sql_src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTSQL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL
               INCLUDE SQLCA
           END-EXEC.
           EXEC SQL DECLARE VERY-LONG-CURSOR-NAME CURSOR FOR
               SELECT A_VERY_LONG_COLUMN_NAME, ANOTHER_LONG_COLUMN
               FROM SOME_TABLE WHERE KEY = :WS-KEY
           END-EXEC.
       PROCEDURE DIVISION.
           GOBACK."""
    transformed, _ = SqlTranslator.translate(sql_src, source_file="TESTSQL.cbl")
    for i, line in enumerate(transformed.splitlines(), 1):
        assert len(line) <= 72, f"line {i} exceeds col 72 ({len(line)}): {line!r}"


def test_cics_deep_indent_generated_lines_fit_fixed_format_col72():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCICS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CHAN PIC X(16).
       01 WS-CONT PIC X(16).
       01 WS-DATA PIC X(100).
       PROCEDURE DIVISION.
           IF WS-CHAN NOT = SPACES
              IF WS-CONT NOT = SPACES
                 IF WS-DATA NOT = SPACES
                    EXEC CICS GET CONTAINER(WS-CONT)
                         CHANNEL(WS-CHAN)
                         INTO(WS-DATA)
                         RESP(WS-DATA)
                    END-EXEC
                 END-IF
              END-IF
           END-IF.
           GOBACK."""
    out = CicsTranslator.translate(src)
    for i, line in enumerate(out.splitlines(), 1):
        assert len(line) <= 72, f"line {i} exceeds col 72 ({len(line)}): {line!r}"
    assert "CALL 'OMFCICS'" in out
    assert "OMF-CICS-CMD" in out

