"""Clean-room v3.0 pipeline tests: immutability, layout independence, provenance."""

import hashlib
from pathlib import Path

from omf.compiler.engine import BuildEngine
from omf.config.schema import OMFConfig
from omf.discovery.engine import DiscoveryEngine
from omf.model.air import AIRModel, CobolProgram
from omf.preproc.gnucobol import detect_preprocess_capability


def _write_program(path: Path, program_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. {program_id}.
       PROCEDURE DIVISION.
           DISPLAY "OK".
           STOP RUN.
""",
        encoding="latin-1",
    )


def test_build_does_not_mutate_app_or_emit_canonical_cbl(tmp_path):
    app = tmp_path / "sources" / "nested"
    src = app / "PAYROLL" / "PAYUPDT.cbl"
    _write_program(src, "PAYUPDT")
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    cfg = OMFConfig()
    cfg.ai.enabled = False
    air = AIRModel(application_id="synth", source_root=str(app))
    air.programs["PAYUPDT"] = CobolProgram(
        program_id="PAYUPDT",
        source_file=str(src),
        entry_point_type="batch_job_step",
    )
    manifest = BuildEngine(air, cfg, base_dir=tmp_path, no_ai=True).build()
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before
    assert manifest["source_immutability"] == "passed"
    assert manifest["abi_version"]
    assert manifest["preprocess_mechanism"] in ("staging", "hook")
    assert not (tmp_path / ".omf" / "generated" / "cbl").exists()
    generated = tmp_path / ".omf" / "generated"
    if generated.exists():
        assert (generated / "COMPILER-INTERMEDIATE").is_file()
    assert manifest["intermediates"]
    assert manifest["intermediates"][0]["artifact_role"] == "compiler-intermediate"
    assert manifest["intermediates"][0]["original_hash"] == before


def test_discovery_is_layout_independent(tmp_path):
    root = tmp_path / "payload"
    _write_program(root / "team-a" / "online" / "SIGNON.cbl", "SIGNON")
    _write_program(root / "batch" / "deep" / "POST.cbl", "POST")
    (root / "defs" / "maps" / "SIGN.bms").parent.mkdir(parents=True, exist_ok=True)
    (root / "defs" / "maps" / "SIGN.bms").write_text(
        "SIGNMAP DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL,TIOAPFX=YES\n"
        "SIGNM DFHMDI SIZE=(24,80)\n"
        "USERID DFHMDF POS=(1,1),LENGTH=8,ATTRB=(UNPROT,FSET)\n"
        " DFHMSD TYPE=FINAL\n",
        encoding="latin-1",
    )
    air = DiscoveryEngine(root, OMFConfig()).discover()
    assert "SIGNON" in air.programs
    assert "POST" in air.programs
    assert air.mapsets
    assert Path(air.programs["SIGNON"].source_file).parent.name != "cbl"


def test_gnucobol_capability_is_reported():
    info = detect_preprocess_capability()
    assert info["mechanism"] in ("staging", "hook")
    assert "detail" in info
