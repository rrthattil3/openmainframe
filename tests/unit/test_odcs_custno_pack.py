"""ODCS CUSTNO pack / DEEDIT / Enter-capture regressions (Bank of Z display customer)."""

from __future__ import annotations

from omf.model.air import BmsField, BmsMap
from omf.runtime.terminal.app import Terminal3270App
from omf.runtime.terminal.screen import ScreenBuffer


def _bnk1dc_like_map() -> BmsMap:
    """Minimal BNK1DC-shaped map: COMPANY then CUSTNO (data_offset=3, overhead=5)."""
    return BmsMap(
        name="BNK1DC",
        data_offset=3,
        block_overhead=5,
        fields=[
            BmsField(
                name="COMPANY",
                line=1,
                column=16,
                length=55,
                attr_prot=True,
                data_offset=3,
                block_overhead=5,
            ),
            BmsField(
                name="CUSTNO",
                line=5,
                column=17,
                length=10,
                attr_prot=False,
                data_offset=3,
                block_overhead=5,
            ),
            BmsField(
                name="MESSAGE",
                line=23,
                column=1,
                length=79,
                attr_prot=True,
                data_offset=3,
                block_overhead=5,
            ),
        ],
    )


def test_pack_custno_digits_into_symbolic_buffer():
    m = _bnk1dc_like_map()
    sb = ScreenBuffer()
    template = bytearray(b"\x00" * (12 + 60 + 15 + 84))
    template[72:74] = (-1).to_bytes(2, "big", signed=True)
    packed = sb.pack_input_buffer(m, {"CUSTNO": "0000010002"}, template=bytes(template))
    # CUSTNO block starts at offset 12+60=72
    assert packed[72:74] == (10).to_bytes(2, "big")
    assert packed[75:85] == b"0000010002"


def test_pack_empty_custno_is_low_values_not_spaces():
    m = _bnk1dc_like_map()
    sb = ScreenBuffer()
    template = bytearray(b"\x00" * (12 + 60 + 15 + 84))
    template[72:74] = (-1).to_bytes(2, "big", signed=True)
    packed = sb.pack_input_buffer(m, {"CUSTNO": ""}, template=bytes(template))
    assert packed[72:74] == b"\x00\x00"
    assert packed[75:85] == b"\x00" * 10


def test_fallback_input_field_name_prefers_unprot():
    app = object.__new__(Terminal3270App)
    app.current_bms_map = _bnk1dc_like_map()
    assert app._fallback_input_field_name() == "CUSTNO"


def test_capture_uses_fallback_when_editable_fields_empty():
    app = object.__new__(Terminal3270App)
    app.current_bms_map = _bnk1dc_like_map()
    app.screen_buf = ScreenBuffer()
    app.screen_buf.editable_fields = []
    app.current_field_index = 0
    app.field_input_values = {}
    app._capture_input_widget_to_field("0000010002")
    assert app.field_input_values.get("CUSTNO") == "0000010002"


def _make_host(tmp_path):
    from omf.model.air import AIRModel
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import SQLiteProvider
    from omf.runtime.datasets.manager import DatasetManager

    db = SQLiteProvider(tmp_path / "db.sqlite")
    return CicsHost(AIRModel(application_id="app", source_root=str(tmp_path)), DatasetManager(db))


def test_bif_deedit_strips_high_zone_to_ascii_digits(tmp_path):
    host = _make_host(tmp_path)
    raw = b"123456789" + bytes([0xF2])  # EBCDIC-ish trailing digit
    _resp, _r2, rlen, data, _ = host.process_command(
        "BIF_DEEDIT", "", "", 0, 10, raw, b"", session_id="s1"
    )
    assert rlen == 10
    # ASCII 123456789 + low-nibble of 0xF2 → digit-only, NUMERIC-safe
    assert data == b"1234567892"
    assert data.isdigit()


def test_bif_deedit_letters_become_zero_fill(tmp_path):
    host = _make_host(tmp_path)
    _resp, _r2, rlen, data, _ = host.process_command(
        "BIF_DEEDIT", "", "", 0, 10, b"ABCDEFGHIJ", b"", session_id="s1"
    )
    assert data == b"0000000000"
    assert data.isdigit()


def test_cics_trace_includes_input_hex_mid(tmp_path, monkeypatch):
    host = _make_host(tmp_path)
    monkeypatch.setenv("OMF_CICS_TRACE", "1")
    data = b"\x00" * 72 + b"\x00\x0a\x00" + b"0000010002" + b"\x00" * 20
    s = host._get_or_create_session("s1")
    host._set_input_state(s, data, map_name="BNK1DC", mapset_name="BNK1DCM", consumed=False, source="map")
    captured = []

    def _fake_print(*args, **kwargs):
        captured.append(" ".join(str(a) for a in args))

    monkeypatch.setattr("builtins.print", _fake_print)
    host._cics_trace(s, event="term.request")
    joined = "\n".join(captured)
    assert "input_hex_mid" in joined
    assert "000A0030303030303130303032" in joined.upper()
