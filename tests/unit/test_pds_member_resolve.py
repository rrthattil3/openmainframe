"""Unit tests for PDS member DSN parse and local file resolution."""

from pathlib import Path

from omf.discovery.jcl.parser import JclParser
from omf.runtime.datasets.manager import parse_dsn_reference
from omf.runtime.datasets.pds_members import resolve_pds_member_file
from omf.runtime.jes.expand import expand_job


def test_parse_dsn_gdg_vs_member_vs_plain():
    assert parse_dsn_reference("TEST.APP.DATA") == ("TEST.APP.DATA", None)
    assert parse_dsn_reference("TEST.APP.BACKUP(+1)") == ("TEST.APP.BACKUP(+1)", None)
    assert parse_dsn_reference("TEST.APP.BACKUP(0)") == ("TEST.APP.BACKUP(0)", None)
    assert parse_dsn_reference("TEST.APP.BACKUP(-1)") == ("TEST.APP.BACKUP(-1)", None)
    assert parse_dsn_reference("TEST.APP.CNTL(FOO)") == ("TEST.APP.CNTL", "FOO")
    assert parse_dsn_reference("aws.m2.carddemo.cntl(db2tep41)") == (
        "AWS.M2.CARDDEMO.CNTL",
        "DB2TEP41",
    )
    assert parse_dsn_reference("LIB.JCL(MEMBER1)") == ("LIB.JCL", "MEMBER1")


def test_resolve_unique_ctl_member(tmp_path: Path):
    ctl = tmp_path / "app" / "ctl"
    ctl.mkdir(parents=True)
    (ctl / "FOO.ctl").write_text("RUN PROGRAM(DSNTEP4)\n", encoding="utf-8")
    path, reason = resolve_pds_member_file("TEST.APP.CNTL", "FOO", [tmp_path])
    assert reason == ""
    assert path is not None
    assert path.name == "FOO.ctl"


def test_resolve_ambiguous_ctl_member(tmp_path: Path):
    a = tmp_path / "one" / "ctl"
    b = tmp_path / "two" / "ctl"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    (a / "FOO.ctl").write_text("A\n", encoding="utf-8")
    (b / "FOO.ctl").write_text("B\n", encoding="utf-8")
    path, reason = resolve_pds_member_file("TEST.APP.CNTL", "FOO", [tmp_path])
    assert path is None
    assert "ambiguous" in reason


def test_resolve_missing_member(tmp_path: Path):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    path, reason = resolve_pds_member_file("TEST.APP.CNTL", "NOSUCH", [tmp_path])
    assert path is None
    assert "no file" in reason


def test_resolve_unknown_qualifier(tmp_path: Path):
    path, reason = resolve_pds_member_file("TEST.APP.LOAD", "FOO", [tmp_path])
    assert path is None
    assert "no library qualifier" in reason


def test_jcl_symbolic_cntl_member_parses_and_expands(tmp_path: Path):
    jcl = tmp_path / "SEED.jcl"
    jcl.write_text(
        """//SEED JOB (A),'T',CLASS=A
// SET CODER=AWS
// SET LBNM=&CODER..M2.DEMO
//STEP1 EXEC PGM=IKJEFT01
//SYSTSIN DD DISP=SHR,DSN=&LBNM..CNTL(TEP01)
//SYSIN   DD DISP=SHR,DSN=&LBNM..CNTL(SQL01)
""",
        encoding="utf-8",
    )
    jobs, _ = JclParser.parse_file(str(jcl))
    assert jobs[0].steps[0].dds[0].dsn == "&LBNM..CNTL(TEP01)"
    expanded = expand_job(jobs[0], {})
    assert expanded.symbolics["LBNM"] == "AWS.M2.DEMO"
    assert expanded.steps[0].dds[0].dsn == "AWS.M2.DEMO.CNTL(TEP01)"
    assert expanded.steps[0].dds[1].dsn == "AWS.M2.DEMO.CNTL(SQL01)"
    assert expanded.steps[0].not_run_reason is None
