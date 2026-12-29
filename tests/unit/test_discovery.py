"""Unit tests for discovery engine scanning synthetic and actual application assets."""

from pathlib import Path
import pytest
from omf.config.manager import ConfigManager
from omf.discovery.engine import DiscoveryEngine
from omf.discovery.jcl.parser import JclParser
from omf.discovery.bms.parser import BmsParser
from omf.discovery.cics_resources.parser import CsdParser


def test_jcl_parser_on_synthetic():
    fixture_jcl = Path("tests/fixtures/app_synth/jcl/SYNJOB01.jcl")
    jobs, procs = JclParser.parse_file(str(fixture_jcl))
    assert len(jobs) == 1
    job = jobs[0]
    assert job.job_name == "SYNJOB01"
    assert len(job.steps) == 3
    assert job.steps[0].step_name == "STEP01"
    assert job.steps[0].exec_pgm == "IEFBR14"
    assert job.steps[1].exec_pgm == "IDCAMS"
    assert job.steps[2].exec_pgm == "SYNTH01C"


def test_bms_parser_on_synthetic():
    fixture_bms = Path("tests/fixtures/app_synth/bms/SYNTMAP.bms")
    mset = BmsParser.parse_file(str(fixture_bms))
    assert mset.name == "SYNTMAP"
    assert len(mset.maps) == 1
    m = mset.maps[0]
    assert m.name == "SYNTP01"
    field_names = [f.name for f in m.fields if f.name]
    assert "INPUTID" in field_names
    assert "TITLE01" in field_names


def test_csd_parser_on_synthetic():
    fixture_csd = Path("tests/fixtures/app_synth/csd/SYNTH.csd")
    txs, files, tdqs, mapsets = CsdParser.parse_file(str(fixture_csd))
    tx_dict = {t.trans_id: t for t in txs}
    file_dict = {f.file_name: f for f in files}
    assert "SY01" in tx_dict
    assert tx_dict["SY01"].program_name == "SYNTHC01"
    assert "SYNFILE" in file_dict
    assert file_dict["SYNFILE"].dsname == "SYNTH.DATA.VSAM.KSDS"


def test_csd_parser_program_db2entry_db2tran_library(tmp_path):
    # Evidenced by real app-a CSD files (CRDDEMO2/CRDDEMOD/CRDDEMOM).
    csd = tmp_path / "R.csd"
    csd.write_text(
        "DEFINE PROGRAM(P1) GROUP(G1) LANGUAGE(COBOL) TRANSID(T1)\n"
        "DEFINE DB2ENTRY(E1) GROUP(G1) PLAN(PLAN1)\n"
        "DEFINE DB2TRAN(X1) GROUP(G1) ENTRY(E1) TRANSID(T1)\n"
        "DEFINE LIBRARY(L1) GROUP(G1) DSNAME01(MY.LOADLIB)\n",
        encoding="utf-8",
    )
    r = CsdParser.parse_file_full(str(csd))
    assert [p.name for p in r.programs] == ["P1"]
    assert r.programs[0].language == "COBOL"
    assert r.programs[0].transid == "T1"
    assert r.db2entries[0].name == "E1"
    assert r.db2entries[0].plan == "PLAN1"
    assert r.db2trans[0].name == "X1"
    assert r.db2trans[0].entry == "E1"
    assert r.db2trans[0].transid == "T1"
    assert r.libraries[0].name == "L1"
    assert r.libraries[0].dsname01 == "MY.LOADLIB"


def test_csd_parser_captures_unknown_define_types_generically(tmp_path):
    # Generic DFHCSDUP syntax: DEFINE <TYPE>(name) GROUP(group) ...
    # OMF must not drop unknown resource types just because no app sample existed.
    csd = tmp_path / "GEN.csd"
    csd.write_text(
        "DEFINE PROFILE(MYPROF) GROUP(G1)\n"
        "DEFINE TRANCLASS(MYTC) GROUP(G1)\n"
        "DEFINE PROGRAM(P1) GROUP(G1) LANGUAGE(COBOL)\n",
        encoding="utf-8",
    )
    r = CsdParser.parse_file_full(str(csd))
    by_key = {f"{x.resource_type}:{x.name}": x for x in r.resources}
    assert "PROFILE:MYPROF" in by_key
    assert by_key["PROFILE:MYPROF"].group == "G1"
    assert "TRANCLASS:MYTC" in by_key
    # typed capture still works
    assert [p.name for p in r.programs] == ["P1"]
