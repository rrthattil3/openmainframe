"""CICS Resource Builder (CRB) YAML transaction discovery."""

from pathlib import Path

from omf.discovery.cics_resources.crb import parse_crb_text, parse_crb_text_full
from omf.discovery.engine import DiscoveryEngine


_CRB = """
resourceDefinitions:
- mapset:
    name: EPSMORT
    group: EPSMTM
- program:
    name: EPSCMORT
    group: EPSMTM
    language: COBOL
- transaction:
    name: EPSP
    group: EPSMTM
    storageclear: NO
    program: EPSCMORT
- transaction:
    name: EPSL
    group: EPSMTM
    program: EPSMLIST
"""


def test_parse_crb_transactions_without_pyyaml_shape():
    txs, files, tdqs, mapsets = parse_crb_text(_CRB, source="cics-resourcesDef.yaml")
    by_id = {t.trans_id: t for t in txs}
    assert "EPSP" in by_id
    assert by_id["EPSP"].program_name == "EPSCMORT"
    assert by_id["EPSP"].group == "EPSMTM"
    assert "EPSL" in by_id
    assert "EPSMORT" in mapsets

    # Evidenced CRB gap: PROGRAM resources must also be discovered.
    r = parse_crb_text_full(_CRB, source="cics-resourcesDef.yaml")
    progs = {p.name: p for p in r.programs}
    assert "EPSCMORT" in progs
    assert progs["EPSCMORT"].language == "COBOL"
    assert progs["EPSCMORT"].group == "EPSMTM"


def test_parse_crb_captures_unknown_resource_kind_generically():
    txt = """
resourceDefinitions:
- profile:
    name: MYPROF
    group: G1
- transaction:
    name: TRN1
    group: G1
    program: P1
"""
    r = parse_crb_text_full(txt, source="x.yaml")
    keys = {f"{x.resource_type}:{x.name}" for x in r.resources}
    assert "PROFILE:MYPROF" in keys
    assert "TRANSACTION:TRN1" in keys



def test_discovery_picks_up_crb_yaml(tmp_path: Path):
    app = tmp_path / "app"
    (app / "crb").mkdir(parents=True)
    (app / "crb" / "cics-resourcesDef.yaml").write_text(_CRB, encoding="utf-8")
    (app / "PROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EPSCMORT.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    air = DiscoveryEngine(app).discover()
    assert "EPSP" in air.transactions
    assert air.transactions["EPSP"].program_name == "EPSCMORT"
    assert "EPSL" in air.transactions
