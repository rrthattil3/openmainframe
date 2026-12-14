"""OCAC crash hardening: CDLL module cache + BMS cursor L=-1 pack normalize."""

from __future__ import annotations

from pathlib import Path

from omf.model.air import AIRModel, BmsField, BmsMap
from omf.runtime.cics.host import CicsHost
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager
from omf.runtime.terminal.screen import ScreenBuffer


def _make_host(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    return CicsHost(AIRModel(application_id="app", source_root=str(tmp_path)), DatasetManager(db))


def _bnk1ca_like_map() -> BmsMap:
    """COMPANY + CUSTNO + ACCTYP + INTRT + OVERDR (data_offset=3)."""
    return BmsMap(
        name="BNK1CA",
        data_offset=3,
        block_overhead=5,
        fields=[
            BmsField(name="COMPANY", line=1, column=1, length=55, attr_prot=True, data_offset=3, block_overhead=5),
            BmsField(name="CUSTNO", line=5, column=17, length=10, attr_prot=False, data_offset=3, block_overhead=5),
            BmsField(name="ACCTYP", line=7, column=17, length=8, attr_prot=False, data_offset=3, block_overhead=5),
            BmsField(name="INTRT", line=9, column=17, length=7, attr_prot=False, data_offset=3, block_overhead=5),
            BmsField(name="OVERDR", line=11, column=17, length=8, attr_prot=False, data_offset=3, block_overhead=5),
        ],
    )


def test_load_program_module_caches_cdll(tmp_path, monkeypatch):
    host = _make_host(tmp_path)
    fake = tmp_path / "BNK1CAC.dylib"
    fake.write_bytes(b"\x00")

    calls: list[str] = []

    class FakeCDLL:
        def __init__(self, path, mode=0):
            calls.append(str(path))
            self._path = path

    monkeypatch.setattr("ctypes.CDLL", FakeCDLL)
    m1 = host._load_program_module(fake)
    m2 = host._load_program_module(fake)
    assert m1 is m2
    assert len(calls) == 1


def test_pack_normalizes_cursor_sentinel_length_minus_one():
    m = _bnk1ca_like_map()
    sb = ScreenBuffer()
    named = [f for f in m.fields if f.name]
    total = 12 + sum(5 + (f.length or 0) for f in named)
    template = bytearray(b"\x00" * total)
    # CUSTNO at offset 12+60=72: set L=-1 (BMS cursor sentinel after SEND)
    cust_off = 12 + 60
    template[cust_off : cust_off + 2] = (-1).to_bytes(2, "big", signed=True)
    # INTRT after CUSTNO(15)+ACCTYP(13) from cust_off
    intrt_off = cust_off + 15 + 13
    template[intrt_off : intrt_off + 2] = (-1).to_bytes(2, "big", signed=True)

    packed = sb.pack_input_buffer(m, {}, template=bytes(template))
    assert int.from_bytes(packed[cust_off : cust_off + 2], "big", signed=True) == 0
    assert packed[cust_off + 3 : cust_off + 13] == b"\x00" * 10
    assert int.from_bytes(packed[intrt_off : intrt_off + 2], "big", signed=True) == 0
    assert packed[intrt_off + 3 : intrt_off + 10] == b"\x00" * 7


def test_pack_keeps_real_fset_length_from_template():
    m = _bnk1ca_like_map()
    sb = ScreenBuffer()
    named = [f for f in m.fields if f.name]
    total = 12 + sum(5 + (f.length or 0) for f in named)
    template = bytearray(b"\x00" * total)
    cust_off = 12 + 60
    template[cust_off : cust_off + 2] = (10).to_bytes(2, "big")
    template[cust_off + 3 : cust_off + 13] = b"0000010002"
    packed = sb.pack_input_buffer(m, {}, template=bytes(template))
    assert packed[cust_off : cust_off + 2] == (10).to_bytes(2, "big")
    assert packed[cust_off + 3 : cust_off + 13] == b"0000010002"


def test_bif_deedit_is_traced(tmp_path, monkeypatch):
    host = _make_host(tmp_path)
    monkeypatch.setenv("OMF_CICS_TRACE", "1")
    captured: list[str] = []

    def _fake_print(*args, **kwargs):
        captured.append(" ".join(str(a) for a in args))

    monkeypatch.setattr("builtins.print", _fake_print)
    host.process_command("BIF_DEEDIT", "", "", 0, 10, b"0000010002", b"", session_id="s1")
    joined = "\n".join(captured)
    assert "BIF_DEEDIT" in joined
    assert "0000010002".encode().hex().upper() in joined or "30303030303130303032" in joined
