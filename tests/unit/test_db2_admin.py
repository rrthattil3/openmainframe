"""Unit tests for z/OS DB2 admin compatibility (DSNTIAD/BIND)."""

from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.sql.db2_admin import (
    run_ikjeft01_db2_admin,
    split_sql_statements,
    translate_db2_ddl,
)


def test_split_sql_statements_ignores_comments_and_splits():
    sql = """
    -- comment
    SET CURRENT SQLID='X';
    CREATE TABLE A.B (C CHAR(1)); /* not a sql comment style, but ; splits */
    CREATE INDEX I ON A.B(C);
    """
    stmts = split_sql_statements(sql)
    assert any("SET CURRENT SQLID" in s.upper() for s in stmts)
    assert any("CREATE TABLE" in s.upper() for s in stmts)
    assert any("CREATE INDEX" in s.upper() for s in stmts)


def test_translate_create_table_strips_zos_physical_clauses(tmp_path):
    stmt = """
    CREATE TABLE STOCKTRD.CASHACCOUNTY (
         OWNER CHAR(32) NOT NULL,
         BALANCE NUMERIC(9,2),
         CURRENCYC CHAR(8),
       PRIMARY KEY(OWNER))
       CCSID EBCDIC
       IN STOCKTRD.TSSTAPP
    """
    translated, reason = translate_db2_ddl(stmt, db2_backend="sqlite-runtime")
    assert reason is None
    assert translated is not None
    u = translated.upper()
    assert "CREATE TABLE IF NOT EXISTS CASHACCOUNTY" in u
    assert "OWNER TEXT NOT NULL" in u
    assert "BALANCE REAL" in u
    assert "PRIMARY KEY (OWNER)" in u
    assert "CCSID" not in u
    assert "TSSTAPP" not in u


def test_translate_create_index_strips_zos_clauses():
    stmt = "CREATE UNIQUE INDEX STOCKTRD.ICASH ON STOCKTRD.CASHACCOUNTY (OWNER) CLUSTER COPY YES"
    translated, reason = translate_db2_ddl(stmt, db2_backend="sqlite-runtime")
    assert reason is None
    assert translated.upper() == "CREATE UNIQUE INDEX IF NOT EXISTS ICASH ON CASHACCOUNTY (OWNER)"


def test_physical_objects_and_grants_are_explicit_compat():
    for stmt in [
        "CREATE STOGROUP SGSTAPP VOLUMES ('*') VCAT DB2D",
        "CREATE DATABASE STOCKTRD STOGROUP SGSTAPP BUFFERPOOL BP1",
        "CREATE TABLESPACE TSSTAPP IN STOCKTRD USING STOGROUP SGSTAPP",
        "GRANT ALL PRIVILEGES ON TABLE STOCKTRD.CASHACCOUNTY TO PUBLIC",
    ]:
        translated, reason = translate_db2_ddl(stmt, db2_backend="sqlite-runtime")
        assert translated is None
        assert reason is not None
        assert reason["level"] == "compat"


def test_unsupported_sql_is_explicit():
    translated, reason = translate_db2_ddl("CREATE ALIAS X FOR Y", db2_backend="sqlite-runtime")
    assert translated is None
    assert reason is not None
    assert reason["level"] == "unsupported"


def test_dsntiad_executes_supported_ddl_and_reports_compat(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    systsin = " DSN SYSTEM(DB2D)\n RUN  PROGRAM(DSNTIAD) PLAN(DSNTIAD) -\n      LIB('DB2D.RUNLIB.LOAD')\n"
    sysin = """
    SET CURRENT SQLID='DB2SUPT' ;
    CREATE   STOGROUP SGSTAPP VOLUMES ('*') VCAT DB2D;
    CREATE TABLE STOCKTRD.CASHACCOUNTY (
      OWNER CHAR(32) NOT NULL,
      BALANCE NUMERIC(9,2),
      CURRENCYC CHAR(8),
      PRIMARY KEY(OWNER))
      CCSID EBCDIC
      IN STOCKTRD.TSSTAPP;
    CREATE UNIQUE INDEX STOCKTRD.ICASH ON STOCKTRD.CASHACCOUNTY (OWNER) CLUSTER;
    GRANT ALL PRIVILEGES ON TABLE STOCKTRD.CASHACCOUNTY TO PUBLIC;
    """
    res = run_ikjeft01_db2_admin(systsin, sysin, db, db2_backend="sqlite-runtime")
    assert res is not None
    assert res.cc <= 4
    assert "OK:" in res.stdout
    assert "COMPAT" in res.stdout.upper() or "SKIP" in res.stdout.upper()
    db.connect().execute("INSERT INTO CASHACCOUNTY(OWNER,BALANCE,CURRENCYC) VALUES ('A',1.0,'USD')")
    row = db.fetchone("SELECT OWNER FROM CASHACCOUNTY")
    assert row is not None


def test_bind_is_explicit_noop_in_sqlite_runtime(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    systsin = """
    DSN SYSTEM(DB2D)
    BIND PACKAGE (STOCKTRD) MEMBER(ACCT01) ACTION(REPLACE)
    BIND PLAN (STOCKPL) PKLIST(NULLID.*, *.STOCKTRD.*)
    END
    """
    res = run_ikjeft01_db2_admin(systsin, "", db, db2_backend="sqlite-runtime")
    assert res is not None
    assert res.cc == 0
    assert "BIND" in res.stdout.upper()
    assert "NO-OP" in res.stdout.upper() or "COMPAT" in res.stdout.upper()
    assert res.not_run == []


def test_unsupported_bind_backend_is_not_fabricated_success(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    res = run_ikjeft01_db2_admin("DSN SYSTEM(X)\nBIND PLAN(P1)\nEND", "", db, db2_backend="gixsql")
    assert res is not None
    assert res.cc >= 8
    assert res.not_run
