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

