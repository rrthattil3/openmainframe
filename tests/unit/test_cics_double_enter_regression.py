"""Regression for EF-4: pseudo-conversational RETURN commarea must not be clobbered."""

from unittest import mock

from omf.model.air import AIRModel
from omf.runtime.cics.host import CicsHost
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager


def _make_host(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    air = AIRModel(application_id="app", source_root=str(tmp_path))
    return CicsHost(air, ds)


def test_call_program_module_preserves_commarea_saved_by_return(tmp_path):
    """XCTL/LINK module call must not overwrite commarea saved by RETURN handler."""
    host = _make_host(tmp_path)
    s = host._get_or_create_session("s1")
    s.commarea = b"INITIAL-COMMAREA"

    def fake_program(eib_buf, comm_buf):
        # Simulate program issuing RETURN with a different WS commarea.
        host.process_command("RETURN", "MENU", "", 0, 12, b"REENTER-TRUE", b"", session_id="s1")

    fake_mod = mock.MagicMock()
    fake_mod.PROG1 = fake_program
    with mock.patch("ctypes.CDLL", return_value=fake_mod):
        with mock.patch.object(host, "_ensure_native_bridge_for_process"):
            host._call_program_module("PROG1", tmp_path / "PROG1.so", s)

    assert s.commarea == b"REENTER-TRUE"
    assert s.next_transaction == "MENU"
