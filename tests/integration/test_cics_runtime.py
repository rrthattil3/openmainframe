"""Integration tests for CICS Online Subsystem and native bridge loopback protocol."""

import json
from pathlib import Path
import pytest
from omf.model.air import AIRModel
from omf.runtime.cics.host import CicsHost
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager


def test_cics_host_lifecycle(tmp_path):
    db_file = tmp_path / "cics_test.db"
    db = SQLiteProvider(str(db_file))
    ds_mgr = DatasetManager(db)

    air = AIRModel(application_id="synth", source_root=str(tmp_path), target_os="posix")
    host = CicsHost(air, ds_mgr, port=0)
    bound_port = host.start()
    assert bound_port > 0
    assert host.is_running is True

    # Test processing command directly
    resp, resp2, ret_len, out_data, out_key = host.process_command(
        cmd="SEND_MAP",
        arg1="TESTMAP",
        arg2="TESTSET",
        flags=0,
        length=10,
        data=b"HELLO CICS",
        key=b"",
    )
    assert resp == 0
    assert host.last_sent_map == "TESTMAP"
    assert host.last_sent_mapset == "TESTSET"

    # Test VSAM WRITE through CICS
    resp, resp2, _, _, _ = host.process_command(
        cmd="WRITE",
        arg1="TEST.DATA.FILE",
        arg2="",
        flags=0,
        length=20,
        data=b"KEY01     DATA_RECORD_01",
        key=b"KEY01",
    )
    assert resp == 0

    # Test VSAM READ through CICS
    resp, resp2, ret_len, read_data, _ = host.process_command(
        cmd="READ",
        arg1="TEST.DATA.FILE",
        arg2="",
        flags=0,
        length=0,
        data=b"",
        key=b"KEY01",
    )
    assert resp == 0
    assert b"KEY01" in read_data

    host.stop()
    assert host.is_running is False


def test_cics_delete_uses_read_update_current_record(tmp_path):
    """DELETE without RIDFLD must use the key from prior READ UPDATE (resp 13 regression)."""
    from omf.runtime.cics.host import FLAG_IMPLICIT_RID, FLAG_READ_UPDATE

    db = SQLiteProvider(str(tmp_path / "del.db"))
    ds_mgr = DatasetManager(db)
    dsn = "TEST.USRSEC.KSDS"
    ds_mgr.define_cluster(dsn, organization="KSDS", lrecl=80, recfm="F", key_offset=0, key_length=8)
    ds_mgr.write_record(dsn, b"USER0004" + b" " * 72, primary_key="USER0004")
    air = AIRModel(application_id="synth", source_root=str(tmp_path), target_os="posix")
    host = CicsHost(air, ds_mgr, port=0)
    sid = "del1"
    resp, *_ = host.process_command(
        "READ", dsn, "", FLAG_READ_UPDATE, 80, b"", b"USER0004", session_id=sid
    )
    assert resp == 0
    resp, *_ = host.process_command(
        "DELETE", dsn, "", FLAG_IMPLICIT_RID, 0, b"", b"\x00", session_id=sid
    )
    assert resp == 0
    resp, *_ = host.process_command(
        "READ", dsn, "", 0, 80, b"", b"USER0004", session_id=sid
    )
    assert resp == 13


def test_cics_startbr_readprev_page_up(tmp_path):
    """STARTBR at mid-file then READPREV must return the previous key (F7)."""
    db = SQLiteProvider(str(tmp_path / "br.db"))
    ds_mgr = DatasetManager(db)
    dsn = "TEST.CARD.KSDS"
    ds_mgr.define_cluster(dsn, organization="KSDS", lrecl=16, recfm="F", key_offset=0, key_length=16)
    for key in ("1111111111111111", "2222222222222222", "3333333333333333"):
        ds_mgr.write_record(dsn, key.encode("latin-1"), primary_key=key)
    air = AIRModel(application_id="synth", source_root=str(tmp_path), target_os="posix")
    host = CicsHost(air, ds_mgr, port=0)
    sid = "br1"
    resp, *_ = host.process_command(
        "STARTBR", dsn, "", 0, 0, b"", b"2222222222222222", session_id=sid
    )
    assert resp == 0
    resp, _, rlen, data, out_key = host.process_command(
        "READPREV", dsn, "", 0, 16, b"", b"", session_id=sid
    )
    assert resp == 0
    assert out_key.decode("latin-1").rstrip() == "1111111111111111"
    resp, *_ = host.process_command(
        "READNEXT", dsn, "", 0, 16, b"", b"", session_id=sid
    )
    # After READPREV cursor is on first key; READNEXT returns that same key again
    assert resp == 0


def test_cics_jobs_tdq_submits_jcl_on_eof(tmp_path):
    """WRITEQ TD JOBS buffers cards and invokes jes_submit_callback on /*EOF."""
    submitted: list[str] = []

    def _cb(jcl: str) -> None:
        submitted.append(jcl)

    db = SQLiteProvider(str(tmp_path / "jobs.db"))
    ds_mgr = DatasetManager(db)
    air = AIRModel(application_id="synth", source_root=str(tmp_path), target_os="posix")
    host = CicsHost(air, ds_mgr, port=0, jes_submit_callback=_cb)
    sid = "jobs1"
    for line in (
        "//TRANREPT JOB CLASS=A",
        "//STEP1 EXEC PGM=IEFBR14",
        "/*EOF",
    ):
        resp, *_ = host.process_command(
            "WRITEQ_TD",
            "JOBS",
            "",
            0,
            len(line),
            line.encode("latin-1"),
            b"",
            session_id=sid,
        )
        assert resp == 0
    assert len(submitted) == 1
    assert "//TRANREPT JOB" in submitted[0]
    assert "/*EOF" in submitted[0]

