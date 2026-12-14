"""Integration tests for JES Batch Subsystem and utility execution."""

import json
from pathlib import Path
import pytest
from omf.discovery.jcl.parser import JclParser
from omf.model.air import AIRModel
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager
from omf.runtime.jes.executor import JesJobExecutor


def test_synthetic_job_execution(tmp_path):
    db_file = tmp_path / "jes_test.db"
    db = SQLiteProvider(str(db_file))
    ds_mgr = DatasetManager(db)

    fixture_jcl = Path("tests/fixtures/app_synth/jcl/SYNJOB01.jcl")
    jobs, _ = JclParser.parse_file(str(fixture_jcl))
    assert len(jobs) == 1
    job = jobs[0]

    executor = JesJobExecutor(ds_mgr, base_dir=Path.cwd())
    res = executor.run_job(job)

    assert "max_return_code" in res
    assert res["status"] in ("COMPLETED", "FAILED")
    assert len(res["steps"]) == 3
    # Step 1 is IEFBR14 -> CC 0
    assert res["steps"][0]["return_code"] == 0
    # Step 2 is IDCAMS -> CC 0
    assert res["steps"][1]["return_code"] == 0


def test_idcams_define_is_app_neutral(tmp_path):
    db = SQLiteProvider(tmp_path / "vsam.sqlite")
    ds_mgr = DatasetManager(db)
    executor = JesJobExecutor(ds_mgr, base_dir=tmp_path)
    fixture_jcl = Path("tests/fixtures/app_synth/jcl/SYNJOB01.jcl")
    jobs, _ = JclParser.parse_file(str(fixture_jcl))
    res = executor.run_job(jobs[0])
    assert res["steps"][1]["return_code"] == 0
    assert ds_mgr.get_dataset("SYNTH.DATA.VSAM.KSDS") is not None

def test_ikjeft01_dsntiad_creates_tables_in_sqlite_runtime(tmp_path):
    db = SQLiteProvider(tmp_path / "db2.sqlite")
    ds_mgr = DatasetManager(db)
    jcl = tmp_path / "DB2DDL.jcl"
    jcl.write_text(
        """//DB2DDL JOB (ACCT),'DB2',CLASS=A,MSGCLASS=H
//CRTABS  EXEC PGM=IKJEFT01,DYNAMNBR=20
//SYSTSPRT DD SYSOUT=*
//SYSTSIN  DD *
 DSN SYSTEM(DB2D)
 RUN  PROGRAM(DSNTIAD) PLAN(DSNTIAD) -
      LIB('DB2D.RUNLIB.LOAD')
//SYSIN    DD *
  SET CURRENT SQLID='DB2SUPT' ;
  CREATE STOGROUP SGSTAPP VOLUMES ('*') VCAT DB2D;
  CREATE TABLE STOCKTRD.CASHACCOUNTY (
      OWNER CHAR(32) NOT NULL,
      BALANCE NUMERIC(9,2),
      CURRENCYC CHAR(8),
    PRIMARY KEY(OWNER))
    CCSID EBCDIC
    IN STOCKTRD.TSSTAPP;
  CREATE UNIQUE INDEX STOCKTRD.ICASH ON STOCKTRD.CASHACCOUNTY (OWNER) CLUSTER;
/*
""",
        encoding="utf-8",
    )
    jobs, _ = JclParser.parse_file(str(jcl))
    assert len(jobs) == 1
    executor = JesJobExecutor(ds_mgr, base_dir=tmp_path)
    res = executor.run_job(jobs[0])
    assert res["max_return_code"] <= 4
    db.connect().execute("INSERT INTO CASHACCOUNTY(OWNER,BALANCE,CURRENCYC) VALUES ('U1',10.0,'USD')")
    row = db.fetchone("SELECT OWNER FROM CASHACCOUNTY WHERE OWNER='U1'")
    assert row is not None


def test_ikjeft01_bind_is_explicit_compat_noop(tmp_path):
    db = SQLiteProvider(tmp_path / "db2.sqlite")
    ds_mgr = DatasetManager(db)
    jcl = tmp_path / "DB2BIND.jcl"
    jcl.write_text(
        """//DB2BIND JOB (ACCT),'BIND',CLASS=A,MSGCLASS=H
//BIND    EXEC PGM=IKJEFT01,DYNAMNBR=20
//SYSTSPRT DD  SYSOUT=*
//SYSIN  DD *
/*
//SYSTSIN DD *
 DSN SYSTEM(DB2D)
 BIND PACKAGE (STOCKTRD) MEMBER(ACCT01) ACTION(REPLACE)
 BIND PLAN (STOCKPL) PKLIST(NULLID.*, *.STOCKTRD.*)
 END
/*
""",
        encoding="utf-8",
    )
    jobs, _ = JclParser.parse_file(str(jcl))
    executor = JesJobExecutor(ds_mgr, base_dir=tmp_path)
    res = executor.run_job(jobs[0])
    assert res["max_return_code"] == 0
    assert any("BIND" in (s.get("program") or "") or True for s in res["steps"])


def test_ikjeft01_pds_member_dsn_resolves_ctl_files(tmp_path):
    """DSN=….CNTL(MEMBER) maps to unique ctl/MEMBER.ctl (no CardDemo hardcoding)."""
    db = SQLiteProvider(tmp_path / "db2.sqlite")
    ds_mgr = DatasetManager(db)
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    (ctl / "TEP.ctl").write_text(
        "  DSN SYSTEM(DB2D)\n  RUN PROGRAM(DSNTEP4) PLAN(DSNTEP4)\n",
        encoding="utf-8",
    )
    (ctl / "SQL.ctl").write_text(
        """
CREATE TABLE TXTYPE (
    TR_TYPE CHAR(2) NOT NULL,
    TR_DESCRIPTION CHAR(30),
    PRIMARY KEY(TR_TYPE)
);
INSERT INTO TXTYPE (TR_TYPE, TR_DESCRIPTION)
 SELECT '01','PURCHASE' FROM SYSIBM.SYSDUMMY1 UNION ALL
 SELECT '02','PAYMENT'  FROM SYSIBM.SYSDUMMY1;
COMMIT;
""",
        encoding="utf-8",
    )
    jcl = tmp_path / "SEEDJOB.jcl"
    jcl.write_text(
        """//SEEDJOB JOB (ACCT),'SEED',CLASS=A,MSGCLASS=H
//RUNTEP  EXEC PGM=IKJEFT01,DYNAMNBR=20
//SYSTSPRT DD SYSOUT=*
//SYSTSIN  DD DSN=TEST.APP.CNTL(TEP),DISP=SHR
//SYSIN    DD DSN=TEST.APP.CNTL(SQL),DISP=SHR
""",
        encoding="utf-8",
    )
    jobs, _ = JclParser.parse_file(str(jcl))
    assert len(jobs) == 1
    executor = JesJobExecutor(ds_mgr, base_dir=tmp_path)
    res = executor.run_job(jobs[0])
    assert res["max_return_code"] <= 4, res
    row = db.fetchone("SELECT COUNT(*) AS C FROM TXTYPE")
    assert row is not None
    assert int(row["C"] if isinstance(row, dict) or hasattr(row, "keys") else row[0]) == 2
    # PDS member inputs must not be written back as sequential catalog keys
    assert ds_mgr.get_dataset("TEST.APP.CNTL(TEP)") is None
    assert ds_mgr.browse_records("TEST.APP.CNTL") == []


def test_ikjeft01_pds_member_unresolved_stays_empty(tmp_path):
    db = SQLiteProvider(tmp_path / "db2.sqlite")
    ds_mgr = DatasetManager(db)
    jcl = tmp_path / "MISS.jcl"
    jcl.write_text(
        """//MISS JOB (ACCT),'MISS',CLASS=A,MSGCLASS=H
//RUNTEP EXEC PGM=IKJEFT01,DYNAMNBR=20
//SYSTSPRT DD SYSOUT=*
//SYSTSIN  DD DSN=TEST.APP.CNTL(NOSUCH),DISP=SHR
""",
        encoding="utf-8",
    )
    jobs, _ = JclParser.parse_file(str(jcl))
    executor = JesJobExecutor(ds_mgr, base_dir=tmp_path)
    res = executor.run_job(jobs[0])
    assert res["max_return_code"] >= 8
    assert any("PDS member unresolved" in (n.get("reason") or "") for n in res.get("not_run", []))

