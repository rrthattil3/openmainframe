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


def test_sql_supports_more_than_eight_host_variables():
    """Bank of Z CUSTOMER SELECT/INSERT need >8 hosts; ABI allows 32 slots."""
    cols = ", ".join(f"C{i}" for i in range(1, 18))
    into = ", ".join(f":HV{i}" for i in range(1, 18))
    sql_src = f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTSQL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL
               SELECT {cols}
               INTO {into}
               FROM CUSTOMER
               WHERE C1 = :HV1 AND C2 = :HV2
           END-EXEC.
           GOBACK."""
    transformed, report = SqlTranslator.translate(sql_src, source_file="TESTSQL.cbl")
    assert "MOVE -904 TO SQLCODE" not in transformed
    assert "CALL 'OMFSQL'" in transformed
    assert "PIC X(1024)" in transformed
    # WHERE hosts reused with INTO must bind as inputs (INQCUST pattern).
    assert "OMFMETA in=2 out=" in transformed
    assert "MOVE HV1 TO OMF-SQL-HOSTS(1:32)" in transformed
    assert "MOVE HV2 TO OMF-SQL-HOSTS(33:32)" in transformed
    # Returned INTO values are packed at slot 0 by SqlRuntime.pack_slots.
    assert "MOVE OMF-SQL-HOSTS(1:32) TO HV1" in transformed
    assert "MOVE OMF-SQL-HOSTS(33:32) TO HV2" in transformed
    assert any(r.get("status") == "supported" for r in report)


def test_sql_into_where_host_name_reuse_are_inputs():
    """INQCUST reuses :HV in INTO and WHERE; WHERE keys must still bind as inputs."""
    stmt = (
        "SELECT CUSTOMER_EYECATCHER, CUSTOMER_SORTCODE, CUSTOMER_NUMBER "
        "INTO :HV-CUSTOMER-EYECATCHER, :HV-CUSTOMER-SORTCODE, :HV-CUSTOMER-NUMBER "
        "FROM CUSTOMER "
        "WHERE CUSTOMER_SORTCODE = :HV-CUSTOMER-SORTCODE "
        "AND CUSTOMER_NUMBER = :HV-CUSTOMER-NUMBER"
    )
    inputs, outputs, exec_text = SqlTranslator._split_host_roles(stmt)
    assert inputs == ["HV-CUSTOMER-SORTCODE", "HV-CUSTOMER-NUMBER"]
    assert outputs == [
        "HV-CUSTOMER-EYECATCHER",
        "HV-CUSTOMER-SORTCODE",
        "HV-CUSTOMER-NUMBER",
    ]
    # INTO hosts stripped; only WHERE placeholders remain for SQLite bind.
    assert exec_text.count("?") == 2
    assert "WHERE CUSTOMER_SORTCODE = ?" in exec_text
    assert "AND CUSTOMER_NUMBER = ?" in exec_text


def test_sql_varchar_dclgen_outputs_move_to_text_and_len():
    """FETCH/SELECT INTO VARCHAR groups must not overlay LEN with text bytes."""
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. VCHAR1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DCLTRANSACTION-TYPE.
           10 DCL-TR-TYPE          PIC X(2).
           10 DCL-TR-DESCRIPTION.
              49 DCL-TR-DESCRIPTION-LEN
                 PIC S9(4) USAGE COMP.
              49 DCL-TR-DESCRIPTION-TEXT
                 PIC X(50).
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL
                SELECT TR_TYPE, TR_DESCRIPTION
                INTO :DCL-TR-TYPE, :DCL-TR-DESCRIPTION
                FROM TRANSACTION_TYPE
                WHERE TR_TYPE = :DCL-TR-TYPE
           END-EXEC.
           GOBACK.
"""
    transformed, report = SqlTranslator.translate(src, source_file="VCHAR1.cbl")
    assert "MOVE OMF-SQL-HOSTS(33:32) TO DCL-TR-DESCRIPTION-TEXT" in transformed
    assert "COMPUTE DCL-TR-DESCRIPTION-LEN =" in transformed
    assert "MOVE OMF-SQL-HOSTS(33:32) TO DCL-TR-DESCRIPTION\n" not in transformed
    assert "MOVE OMF-SQL-HOSTS(1:32) TO DCL-TR-TYPE" in transformed
    assert any(r.get("status") == "supported" for r in report)


def test_sql_varchar_dclgen_inputs_move_text_not_group():
    """UPDATE/INSERT VARCHAR hosts must MOVE -TEXT into the 32-byte slot."""
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. VCHAR2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DCLTRANSACTION-TYPE.
           10 DCL-TR-TYPE          PIC X(2).
           10 DCL-TR-DESCRIPTION.
              49 DCL-TR-DESCRIPTION-LEN
                 PIC S9(4) USAGE COMP.
              49 DCL-TR-DESCRIPTION-TEXT
                 PIC X(50).
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL
                UPDATE TRANSACTION_TYPE
                SET TR_DESCRIPTION = :DCL-TR-DESCRIPTION
                WHERE TR_TYPE = :DCL-TR-TYPE
           END-EXEC.
           GOBACK.
"""
    transformed, report = SqlTranslator.translate(src, source_file="VCHAR2.cbl")
    assert "MOVE DCL-TR-DESCRIPTION-TEXT TO OMF-SQL-HOSTS(1:32)" in transformed
    assert "MOVE DCL-TR-DESCRIPTION TO OMF-SQL-HOSTS(1:32)" not in transformed
    assert "MOVE DCL-TR-TYPE TO OMF-SQL-HOSTS(33:32)" in transformed
    assert any(r.get("status") == "supported" for r in report)


def test_sql_repeated_host_occurrences_keep_bind_slots():
    """CTLI-style OR filters reuse flag hosts; each occurrence needs a ? slot."""
    stmt = (
        "SELECT TR_TYPE, TR_DESCRIPTION "
        "FROM CARDDEMO.TRANSACTION_TYPE "
        "WHERE TR_TYPE >= :WS-START-KEY "
        "AND ((:WS-EDIT-TYPE-FLAG = '1' AND TR_TYPE = :WS-TYPE-CD-FILTER) "
        "OR (:WS-EDIT-TYPE-FLAG <> '1')) "
        "AND ((:WS-EDIT-DESC-FLAG = '1' AND TR_DESCRIPTION LIKE TRIM(:WS-TYPE-DESC-FILTER)) "
        "OR (:WS-EDIT-DESC-FLAG <> '1')) "
        "ORDER BY TR_TYPE"
    )
    inputs, outputs, exec_text = SqlTranslator._split_host_roles(stmt)
    assert outputs == []
    assert inputs == [
        "WS-START-KEY",
        "WS-EDIT-TYPE-FLAG",
        "WS-TYPE-CD-FILTER",
        "WS-EDIT-TYPE-FLAG",
        "WS-EDIT-DESC-FLAG",
        "WS-TYPE-DESC-FILTER",
        "WS-EDIT-DESC-FLAG",
    ]
    assert exec_text.count("?") == 7
    assert len(inputs) == exec_text.count("?")

    # Fixed-format lines (<=72) so _clean_statement does not truncate the DECLARE.
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. COTRTLIC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
           EXEC SQL
                DECLARE C1 CURSOR FOR
                SELECT A FROM T
                WHERE A >= :WS-START-KEY
                AND ((:WS-EDIT-TYPE-FLAG = '1'
                AND A = :WS-TYPE-CD-FILTER)
                OR (:WS-EDIT-TYPE-FLAG <> '1'))
                AND ((:WS-EDIT-DESC-FLAG = '1'
                AND B LIKE TRIM(:WS-TYPE-DESC-FILTER))
                OR (:WS-EDIT-DESC-FLAG <> '1'))
           END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL OPEN C1 END-EXEC.
           GOBACK.
"""
    transformed, report = SqlTranslator.translate(src, source_file="COTRTLIC.cbl")
    assert "OMFMETA in=7 out=0" in transformed
    assert "MOVE WS-EDIT-TYPE-FLAG TO OMF-SQL-HOSTS(33:32)" in transformed
    assert "MOVE WS-EDIT-TYPE-FLAG TO OMF-SQL-HOSTS(97:32)" in transformed
    assert any(r.get("status") == "supported" for r in report)


def test_sql_insert_values_hosts_remain_inputs():
    """INSERT INTO <table> must not treat table INTO as host INTO (BANKDATA seed)."""
    stmt = (
        "INSERT INTO CONTROL (CONTROL_NAME, CONTROL_VALUE_NUM, CONTROL_VALUE_STR) "
        "VALUES (:HV-CONTROL-NAME, :HV-CONTROL-VALUE-NUM, :HV-CONTROL-VALUE-STR)"
    )
    inputs, outputs, exec_text = SqlTranslator._split_host_roles(stmt)
    assert outputs == []
    assert inputs == [
        "HV-CONTROL-NAME",
        "HV-CONTROL-VALUE-NUM",
        "HV-CONTROL-VALUE-STR",
    ]
    assert exec_text.count("?") == 3
    assert "VALUES" in exec_text.upper()


def test_cics_run_transid_and_fetch_any_emit_omfcics():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTRUN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TRANS PIC X(4).
       01  WS-CHAN PIC X(16).
       01  WS-CHILD PIC X(16).
       01  WS-FETCH-TKN PIC X(16).
       01  WS-FETCH-CHAN PIC X(16).
       01  WS-COMP PIC S9(8) COMP.
       01  WS-ABCODE PIC X(4).
       01  WS-RESP PIC S9(8) COMP.
       01  WS-RESP2 PIC S9(8) COMP.
       LINKAGE SECTION.
       01  DFHCOMMAREA PIC X(1).
       PROCEDURE DIVISION.
           EXEC CICS RUN TRANSID(WS-TRANS)
                CHANNEL(WS-CHAN)
                CHILD(WS-CHILD)
                RESP(WS-RESP)
                RESP2(WS-RESP2)
           END-EXEC.
           EXEC CICS FETCH ANY(WS-FETCH-TKN)
                CHANNEL(WS-FETCH-CHAN)
                NOSUSPEND
                COMPSTATUS(WS-COMP)
                ABCODE(WS-ABCODE)
                RESP(WS-RESP)
                RESP2(WS-RESP2)
           END-EXEC.
           GOBACK."""
    out, reports = CicsTranslator.translate_reported(src)
    assert 'MOVE "RUN_TRANSID" TO OMF-CICS-CMD' in out
    assert 'MOVE "RUN_END" TO OMF-CICS-CMD' in out
    assert "CALL WS-CHILD USING DFHEIBLK" in out
    assert 'MOVE "FETCH_ANY" TO OMF-CICS-CMD' in out
    assert "MOVE 276 TO WS-COMP" in out
    assert not any(
        r.get("status") == "unsupported" and "RUN" in (r.get("statement") or "")
        for r in reports
    )


def test_cics_dfhresp_notfinished_maps_to_123():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTNF.
       PROCEDURE DIVISION.
           IF WS-RESP = DFHRESP(NOTFINISHED) CONTINUE.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "DFHRESP(NOTFINISHED)" not in out
    assert "= 123" in out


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


def test_cics_return_without_commarea_uses_zero_length():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTRET.
       PROCEDURE DIVISION.
           EXEC CICS RETURN
                TRANSID('OMEN')
                IMMEDIATE
           END-EXEC.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "MOVE \"RETURN\" TO OMF-CICS-CMD" in out
    assert "MOVE 0 TO OMF-CICS-LEN" in out
    assert "LENGTH OF OMF-CICS-DUMMY-BUF" not in out.split("GOBACK")[0]


def test_cics_return_with_commarea_uses_commarea_length():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTRET.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-COMM PIC X(10).
       PROCEDURE DIVISION.
           EXEC CICS RETURN
                TRANSID('OMEN')
                COMMAREA(WS-COMM)
           END-EXEC.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "MOVE \"RETURN\" TO OMF-CICS-CMD" in out
    assert "MOVE LENGTH OF WS-COMM TO OMF-CICS-LEN" in out


def test_cics_xctl_without_commarea_uses_zero_length():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTXCTL.
       PROCEDURE DIVISION.
           EXEC CICS XCTL PROGRAM('PROG2') END-EXEC.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "MOVE \"XCTL\" TO OMF-CICS-CMD" in out
    assert "MOVE 0 TO OMF-CICS-LEN" in out


def test_cics_link_without_commarea_uses_zero_length():
    src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTLNK.
       PROCEDURE DIVISION.
           EXEC CICS LINK PROGRAM('PROG2') END-EXEC.
           GOBACK."""
    out = CicsTranslator.translate(src)
    assert "MOVE \"LINK\" TO OMF-CICS-CMD" in out
    assert "MOVE 0 TO OMF-CICS-LEN" in out
