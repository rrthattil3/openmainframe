"""Generic CICS input-state and RECEIVE MAP/XCTL fidelity tests (v3.0.2)."""

from omf.model.air import AIRModel
from omf.runtime.cics.host import CicsHost
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager


def _make_host(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    air = AIRModel(application_id="app", source_root=str(tmp_path))
    return CicsHost(air, ds)


def test_send_map_sets_screen_context(tmp_path):
    host = _make_host(tmp_path)
    resp, resp2, _, _, _ = host.process_command("SEND_MAP", "MAPA", "SETA", 0, 10, b"DATA", b"", session_id="s1")
    s = host.sessions["s1"]
    assert (resp, resp2) == (0, 0)
    assert s.last_sent_map == "MAPA"
    assert s.last_sent_mapset == "SETA"
    assert s.last_sent_data == b"DATA"


def test_receive_map_compatible_input_succeeds_and_consumes(tmp_path):
    host = _make_host(tmp_path)
    host.process_command("SEND_MAP", "MAPA", "SETA", 0, 0, b"", b"", session_id="s1")
    host._set_input_state(host.sessions["s1"], b"USER1   ", map_name="MAPA", mapset_name="SETA", consumed=False, source="map")
    resp, resp2, rlen, data, _ = host.process_command("RECEIVE_MAP", "MAPA", "SETA", 0, 8, b"", b"", session_id="s1")
    assert (resp, resp2) == (0, 0)
    assert data == b"USER1   "
    assert host.sessions["s1"].input_state.consumed is True


def test_receive_map_no_input_returns_mapfail(tmp_path):
    host = _make_host(tmp_path)
    host.process_command("SEND_MAP", "MAPA", "SETA", 0, 0, b"", b"", session_id="s1")
    resp, resp2, rlen, data, _ = host.process_command("RECEIVE_MAP", "MAPA", "SETA", 0, 8, b"", b"", session_id="s1")
    assert (resp, resp2) == (36, 0)
    assert rlen == 8
    assert data == b" " * 8


def test_receive_map_stale_wrong_map_input_returns_mapfail(tmp_path):
    host = _make_host(tmp_path)
    host.process_command("SEND_MAP", "MAPA", "SETA", 0, 0, b"", b"", session_id="s1")
    host._set_input_state(host.sessions["s1"], b"BAD", map_name="OLDM", mapset_name="OLDS", consumed=False, source="map")
    resp, resp2, rlen, data, _ = host.process_command("RECEIVE_MAP", "MAPA", "SETA", 0, 8, b"", b"", session_id="s1")
    assert (resp, resp2) == (36, 0)
    assert rlen == 8
    assert data == b" " * 8


def test_receive_map_after_send_text_returns_mapfail(tmp_path):
    host = _make_host(tmp_path)
    host.process_command("SEND_MAP", "MAPA", "SETA", 0, 0, b"", b"", session_id="s1")
    host._set_input_state(host.sessions["s1"], b"USER1", map_name="MAPA", mapset_name="SETA", consumed=False, source="map")
    host.process_command("SEND_TEXT", "", "", 0, 4, b"TEXT", b"", session_id="s1")
    resp, resp2, rlen, data, _ = host.process_command("RECEIVE_MAP", "MAPA", "SETA", 0, 8, b"", b"", session_id="s1")
    assert (resp, resp2) == (36, 0)
    assert rlen == 8
    assert data == b" " * 8


def test_xctl_does_not_deliver_wrong_map_input_as_normal_success(tmp_path):
    host = _make_host(tmp_path)
    # Simulate screen MAPA shown, user input captured for MAPA.
    host.process_command("SEND_MAP", "MAPA", "SETA", 0, 0, b"", b"", session_id="s1")
    host._set_input_state(host.sessions["s1"], b"USER1", map_name="MAPA", mapset_name="SETA", consumed=False, source="map")
    # Program XCTLs to another program; target expects MAPB.
    host.process_command("XCTL", "PROGB", "", 0, 0, b"COMMAREA", b"", session_id="s1")
    # Target program sends MAPB and then receives MAPB - stale MAPA input must not be accepted.
    host.process_command("SEND_MAP", "MAPB", "SETB", 0, 0, b"", b"", session_id="s1")
    resp, resp2, rlen, data, _ = host.process_command("RECEIVE_MAP", "MAPB", "SETB", 0, 8, b"", b"", session_id="s1")
    assert (resp, resp2) == (36, 0)
    assert rlen == 8
    assert data == b" " * 8


def test_receive_map_consumed_input_cannot_be_reused(tmp_path):
    host = _make_host(tmp_path)
    host.process_command("SEND_MAP", "MAPA", "SETA", 0, 0, b"", b"", session_id="s1")
    host._set_input_state(host.sessions["s1"], b"USER1", map_name="MAPA", mapset_name="SETA", consumed=False, source="map")
    resp1, *_ = host.process_command("RECEIVE_MAP", "MAPA", "SETA", 0, 8, b"", b"", session_id="s1")
    resp2, r2, rlen2, data2, _ = host.process_command("RECEIVE_MAP", "MAPA", "SETA", 0, 8, b"", b"", session_id="s1")
    assert resp1 == 0
    assert (resp2, r2) == (36, 0)
    assert rlen2 == 8
    assert data2 == b" " * 8

def test_key_normalization_uses_dataset_key_length(tmp_path):
    host = _make_host(tmp_path)
    # Create a KSDS-like dataset entry so key length is known.
    host.dataset_manager.define_cluster(
        "AWS.M2.CARDDEMO.USRSEC.VSAM.KSDS",
        organization="KSDS",
        lrecl=80,
        recfm="F",
        key_offset=0,
        key_length=8,
    )
    host.dataset_manager.write_record(
        "AWS.M2.CARDDEMO.USRSEC.VSAM.KSDS",
        b"ADMIN001DATA",
        primary_key="ADMIN001",
    )
    # Bridge may overread/pad; normalization should trim/pad to configured key length.
    resp, resp2, rlen, data, _ = host.process_command(
        "READ", "AWS.M2.CARDDEMO.USRSEC.VSAM.KSDS", "", 0, 0, b"", b"ADMIN001\x00\x00\x00", session_id="s1"
    )
    assert (resp, resp2) == (0, 0)
    assert b"ADMIN001" in data
