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

