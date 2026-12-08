"""Generic integration smoke for CICS input-state/XCTL flow shape (v3.0.2)."""

import json

from omf.model.air import AIRModel, BmsField, BmsMap, BmsMapSet, CicsTransaction
from omf.runtime.cics.host import CicsHost
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager


def test_signon_menu_userlist_flow_shape_single_enter(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    air = AIRModel(application_id="app", source_root=str(tmp_path))
    # Minimal generic BMS maps for flow shape.
    air.mapsets["SGNSET"] = BmsMapSet(
        name="SGNSET",
        source_file="sgn.bms",
        maps=[BmsMap(name="SGNMAP", fields=[BmsField(name="USER", line=1, column=1, length=8, attr_prot=False)])],
    )
    air.mapsets["MENSET"] = BmsMapSet(
        name="MENSET",
        source_file="men.bms",
        maps=[BmsMap(name="MENMAP", fields=[BmsField(name="OPT", line=1, column=1, length=1, attr_prot=False)])],
    )
    air.mapsets["LSTSET"] = BmsMapSet(
        name="LSTSET",
        source_file="lst.bms",
        maps=[BmsMap(name="LSTMAP", fields=[BmsField(name="SEL", line=1, column=1, length=1, attr_prot=False)])],
    )
    host = CicsHost(air, ds)

    session = "s1"
    # Signon screen sent.
    host.process_command("SEND_MAP", "SGNMAP", "SGNSET", 0, 0, b"", b"", session_id=session)
    # User enters credentials and presses Enter once.
    host._set_input_state(host.sessions[session], b"USER1   ", map_name="SGNMAP", mapset_name="SGNSET", consumed=False, source="map")
    resp, _, _, _, _ = host.process_command("RECEIVE_MAP", "SGNMAP", "SGNSET", 0, 8, b"", b"", session_id=session)
    assert resp == 0
    # Menu sent; stale signon input must not be accepted.
    host.process_command("SEND_MAP", "MENMAP", "MENSET", 0, 0, b"", b"", session_id=session)
    resp_stale, _, _, _, _ = host.process_command("RECEIVE_MAP", "MENMAP", "MENSET", 0, 1, b"", b"", session_id=session)
    assert resp_stale == 36

    # User selects option and presses Enter once.
    host._set_input_state(host.sessions[session], b"1", map_name="MENMAP", mapset_name="MENSET", consumed=False, source="map")
    resp, _, _, data, _ = host.process_command("RECEIVE_MAP", "MENMAP", "MENSET", 0, 1, b"", b"", session_id=session)
    assert resp == 0
    assert data[:1] == b"1"

    # Menu XCTLs to user-list-like program; wrong-map stale input must not be delivered.
    host.process_command("XCTL", "LSTPROG", "", 0, 0, b"COMMAREA", b"", session_id=session)
    host.process_command("SEND_MAP", "LSTMAP", "LSTSET", 0, 0, b"", b"", session_id=session)
    host._set_input_state(host.sessions[session], b"X", map_name="MENMAP", mapset_name="MENSET", consumed=False, source="map")
    resp, _, _, _, _ = host.process_command("RECEIVE_MAP", "LSTMAP", "LSTSET", 0, 1, b"", b"", session_id=session)
    assert resp == 36

    # Correct list input is accepted.
    host._set_input_state(host.sessions[session], b"1", map_name="LSTMAP", mapset_name="LSTSET", consumed=False, source="map")
    resp, _, _, data, _ = host.process_command("RECEIVE_MAP", "LSTMAP", "LSTSET", 0, 1, b"", b"", session_id=session)
    assert resp == 0
    assert data[:1] == b"1"