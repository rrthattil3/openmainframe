"""Unit tests for Application Intermediate Representation (AIR) schema."""

import pytest
from omf.model.air import (
    AIRModel,
    CobolProgram,
    JclJob,
    JclStep,
    JclDdStatement,
    CicsTransaction,
    DatasetDefinition,
)


def test_air_model_creation():
    model = AIRModel(
        application_id="synth-app",
        source_root="/tmp/app",
        target_os="posix",
    )
    assert model.application_id == "synth-app"
    assert len(model.programs) == 0

    prog = CobolProgram(
        program_id="TEST01",
        source_file="/tmp/app/TEST01.cbl",
        is_cics=False,
    )
    model.programs["TEST01"] = prog
    assert "TEST01" in model.programs
    assert model.programs["TEST01"].is_cics is False


def test_air_json_roundtrip():
    model = AIRModel(
        application_id="test-app",
        source_root="/tmp",
        target_os="posix",
    )
    job = JclJob(
        job_name="TESTJOB",
        source_file="/tmp/TESTJOB.jcl",
        steps=[
            JclStep(
                step_name="STEP1",
                exec_pgm="IDCAMS",
                is_utility=True,
                dds=[
                    JclDdStatement(name="SYSPRINT", sysout="*"),
                ],
            )
        ],
    )
    model.jobs["TESTJOB"] = job

    json_str = model.model_dump_json()
    loaded = AIRModel.model_validate_json(json_str)
    assert loaded.application_id == "test-app"
    assert "TESTJOB" in loaded.jobs
    assert loaded.jobs["TESTJOB"].steps[0].exec_pgm == "IDCAMS"

