"""DB2 DDL discovery (.sql, DCLGEN, JCL) and apply-ddl path."""

from pathlib import Path

from omf.discovery.engine import DiscoveryEngine
from omf.discovery.sql.parser import DdlParser
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.sql.db2_admin import run_ikjeft01_db2_admin
from omf.runtime.sql.ddl import apply_discovered_ddl


def test_parse_sql_create_table_file(tmp_path: Path):
    p = tmp_path / "USERID.sql"
    p.write_text(
        "-- Evidenced mapping\n"
        "CREATE TABLE USERID (\n"
        "    PREFIX CHAR(5) NOT NULL,\n"
        "    USER_ID CHAR(32) NOT NULL,\n"
        "    AMOUNT DECIMAL(10, 2)\n"
        ");\n",
        encoding="utf-8",
    )
    tables = DdlParser.parse_file(str(p))
    assert len(tables) == 1
    assert tables[0].table_name == "USERID"
    cols = {c["name"]: c for c in tables[0].columns}
    assert "PREFIX" in cols
    assert cols["PREFIX"]["type"].startswith("CHAR")
    assert cols["AMOUNT"]["type"].startswith("DECIMAL")


def test_parse_dclgen_declare_table():
    text = """
           EXEC SQL DECLARE CUSTOMER TABLE
              ( CUSTOMER_EYECATCHER            CHAR(4),
                CUSTOMER_SORTCODE              CHAR(6) NOT NULL,
                CUSTOMER_NUMBER                CHAR(10) NOT NULL )
           END-EXEC.
"""
    tables = DdlParser.parse_dclgen_text(text, source="CUSTDB2.cpy")
    assert len(tables) == 1
    assert tables[0].table_name == "CUSTOMER"
    assert len(tables[0].columns) == 3
    assert tables[0].columns[1]["not_null"] is True


def test_parse_jcl_create_with_trailing_zos_clauses(tmp_path: Path):
    jcl = tmp_path / "CRETB01.jcl"
    jcl.write_text(
        "//CRETB01 JOB\n"
        "//SYSIN DD *\n"
        "CREATE TABLE IBMUSER.ACCOUNT (\n"
        "  ACCOUNT_NUMBER CHAR(8) NOT NULL,\n"
        "  ACCOUNT_BALANCE DECIMAL(12, 2)\n"
        ")\n"
        "IN CBSA.ACCOUNT NOT VOLATILE;\n"
        "CREATE UNIQUE INDEX IBMUSER.ACCTINDX ON IBMUSER.ACCOUNT(ACCOUNT_NUMBER);\n"
        "/*\n",
        encoding="utf-8",
    )
    tables = DdlParser.parse_jcl_or_template(str(jcl))
    by_name = {t.table_name: t for t in tables}
    assert "ACCOUNT" in by_name
    assert by_name["ACCOUNT"].schema_name == "IBMUSER"
    assert len(by_name["ACCOUNT"].columns) == 2
    assert by_name["ACCOUNT"].indexes


def test_discovery_sql_and_dclgen(tmp_path: Path):
    app = tmp_path / "app"
    (app / "ddl").mkdir(parents=True)
    (app / "cpy").mkdir(parents=True)
    (app / "ddl" / "ITEM.sql").write_text(
        "CREATE TABLE ITEM (NUMBER CHAR(32) NOT NULL, NAME CHAR(50));\n",
        encoding="utf-8",
    )
    (app / "cpy" / "CUSTDB2.cpy").write_text(
        "           EXEC SQL DECLARE CUSTOMER TABLE\n"
        "              ( CUSTOMER_NUMBER CHAR(10) NOT NULL )\n"
        "           END-EXEC.\n",
        encoding="utf-8",
    )
    (app / "PROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    air = DiscoveryEngine(app).discover()
    assert "ITEM" in air.db2_tables
    assert "CUSTOMER" in air.db2_tables
    assert air.db2_tables["ITEM"].columns
    assert air.db2_tables["CUSTOMER"].columns


def test_apply_discovered_ddl_creates_tables_and_indexes(tmp_path: Path):
    from omf.model.air import Db2Table

    db = SQLiteProvider(tmp_path / "t.sqlite")
    tables = {
        "ACCOUNT": Db2Table(
            table_name="ACCOUNT",
            columns=[
                {"name": "ACCOUNT_NUMBER", "type": "CHAR(8)", "not_null": True},
                {"name": "BALANCE", "type": "DECIMAL(12,2)", "not_null": False},
            ],
            primary_keys=["ACCOUNT_NUMBER"],
            indexes=[{"index_name": "ACCTCUST", "unique": False, "columns": ["BALANCE"]}],
        )
    }
    applied, skipped = apply_discovered_ddl(db, tables)
    assert "ACCOUNT" in applied
    row = db.fetchone("SELECT name FROM sqlite_master WHERE type='table' AND name='ACCOUNT'")
    assert row is not None
    idx = db.fetchone("SELECT name FROM sqlite_master WHERE type='index' AND name='ACCTCUST'")
    assert idx is not None


def test_dsntep2_sqlite_runtime_applies_sysin_like_dsntiad(tmp_path: Path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    systsin = " DSN SYSTEM(DBCG)\n RUN  PROGRAM(DSNTEP2) PLAN(DSNTEP12) -\n      LIB('DSNC10.RUNLIB.LOAD')\n"
    sysin = """
    SET CURRENT SQLID='IBMUSER';
    CREATE TABLE IBMUSER.CONTROL (
      CONTROL_NAME CHAR(32),
      CONTROL_VALUE_NUM INTEGER
    );
    CREATE UNIQUE INDEX IBMUSER.CONTINDX ON IBMUSER.CONTROL(CONTROL_NAME);
    """
    res = run_ikjeft01_db2_admin(systsin, sysin, db, db2_backend="sqlite-runtime")
    assert res is not None
    assert res.cc <= 4
    assert "DSNTEP2" in res.stdout or "OK:" in res.stdout
    db.connect().execute("INSERT INTO CONTROL(CONTROL_NAME, CONTROL_VALUE_NUM) VALUES ('X', 1)")
    assert db.fetchone("SELECT CONTROL_NAME FROM CONTROL") is not None


def test_dsntep2_non_sqlite_remains_unsupported(tmp_path: Path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    systsin = " DSN SYSTEM(DBCG)\n RUN PROGRAM(DSNTEP2) PLAN(X)\n"
    res = run_ikjeft01_db2_admin(systsin, "CREATE TABLE T(A CHAR(1));", db, db2_backend="gixsql")
    assert res is not None
    assert res.cc >= 8
    assert res.not_run
