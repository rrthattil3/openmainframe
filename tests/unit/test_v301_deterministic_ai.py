"""v3.0.1 deterministic-first AI behavior tests."""

from pathlib import Path

from omf.compiler.engine import BuildEngine
from omf.config.schema import OMFConfig
from omf.model.air import AIRModel, CobolProgram


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="latin-1")


def test_ai_disabled_does_not_require_key_for_deterministic_build(tmp_path):
    src = tmp_path / "app" / "PROG.cbl"
    _write(
        src,
        """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG.
       PROCEDURE DIVISION.
           DISPLAY "OK".
           STOP RUN.
""",
    )
    cfg = OMFConfig()
    cfg.ai.enabled = False
    air = AIRModel(application_id="t", source_root=str(tmp_path / "app"))
    air.programs["PROG"] = CobolProgram(
        program_id="PROG",
        source_file=str(src),
        entry_point_type="batch_job_step",
    )
    manifest = BuildEngine(air, cfg, base_dir=tmp_path, no_ai=True).build()
    assert manifest.get("mapping_blocked") is not True
    assert manifest.get("failed_programs") == {}


def test_ai_disabled_unresolved_construct_is_explicit_non_success(tmp_path):
    src = tmp_path / "app" / "PROG.cbl"
    _write(
        src,
        """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG.
       PROCEDURE DIVISION.
           EXEC CICS FOOBAR END-EXEC.
           STOP RUN.
""",
    )
    cfg = OMFConfig()
    cfg.ai.enabled = False
    air = AIRModel(application_id="t", source_root=str(tmp_path / "app"))
    air.programs["PROG"] = CobolProgram(
        program_id="PROG",
        source_file=str(src),
        entry_point_type="batch_job_step",
    )
    manifest = BuildEngine(air, cfg, base_dir=tmp_path, no_ai=True).build()
    assert manifest.get("mapping_blocked") is True
    reason = manifest.get("mapping_blocked_reason", "")
    assert "Configure [ai] and OMF_AI_API_KEY" not in reason
    assert "unsupported/mapping gap" in reason.lower() or "no deterministic rule" in reason.lower()
    assert manifest.get("unresolved_constructs")
    assert manifest.get("ai_requested_for_unresolved") is False


def test_ai_enabled_missing_key_reports_actionable_diagnostics(tmp_path, monkeypatch):
    monkeypatch.delenv("OMF_AI_API_KEY", raising=False)
    src = tmp_path / "app" / "PROG.cbl"
    _write(
        src,
        """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG.
       PROCEDURE DIVISION.
           EXEC CICS FOOBAR END-EXEC.
           STOP RUN.
""",
    )
    cfg = OMFConfig()
    cfg.ai.enabled = True
    cfg.ai.provider = "grok"
    air = AIRModel(application_id="t", source_root=str(tmp_path / "app"))
    air.programs["PROG"] = CobolProgram(
        program_id="PROG",
        source_file=str(src),
        entry_point_type="batch_job_step",
    )
    manifest = BuildEngine(air, cfg, base_dir=tmp_path, no_ai=False).build()
    assert manifest.get("mapping_blocked") is True
    assert manifest.get("ai_requested_for_unresolved") is True
    reason = manifest.get("mapping_blocked_reason", "")
    assert "AI-assisted mapping was requested" in reason
    assert "doctor" in reason.lower()
