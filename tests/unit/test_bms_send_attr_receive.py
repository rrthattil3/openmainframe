"""SEND MAP attribute + RECEIVE template packing (CTLI select U/D)."""

from omf.model.air import BmsField, BmsMap
from omf.runtime.terminal.screen import ScreenBuffer


def _ctli_like_map() -> BmsMap:
    return BmsMap(
        name="CTRTLIA",
        mapset="COTRTLI",
        data_offset=7,
        block_overhead=7,
        fields=[
            BmsField(
                name="TRTSEL1",
                line=10,
                column=2,
                length=1,
                attr_prot=True,
                data_offset=7,
                block_overhead=7,
            ),
            BmsField(
                name="TRTDESC1",
                line=10,
                column=5,
                length=10,
                attr_prot=True,
                data_offset=7,
                block_overhead=7,
            ),
        ],
    )


def _build_send_buffer(map_: BmsMap, values: dict, attrs: dict) -> bytes:
    sb = ScreenBuffer()
    named = [f for f in map_.fields if f.name]
    total = 12 + sum(7 + (f.length or 1) for f in named)
    buf = bytearray(b" " * total)
    offset = 12
    for f in named:
        flen = f.length or 1
        # L=entered len, A=attr, filler, data at +7
        val = values.get(f.name, "")
        buf[offset : offset + 2] = len(val.rstrip()).to_bytes(2, "big")
        buf[offset + 2] = attrs.get(f.name, 0x60)  # default PROT
        data = val.encode("latin-1").ljust(flen, b" ")[:flen]
        buf[offset + 7 : offset + 7 + flen] = data
        offset += 7 + flen
    return bytes(buf)


def test_load_bms_map_honors_send_map_unprot_attr():
    m = _ctli_like_map()
    # COBOL MOVE DFHBMFSE (0x01) to TRTSELA before SEND
    raw = _build_send_buffer(m, {"TRTSEL1": " ", "TRTDESC1": "PURCHASE"}, {"TRTSEL1": 0x01, "TRTDESC1": 0x60})
    sb = ScreenBuffer()
    sb.load_bms_map(m, raw)
    editable = {f["name"] for f in sb.editable_fields}
    assert "TRTSEL1" in editable
    assert "TRTDESC1" not in editable


def test_pack_input_buffer_keeps_template_for_unmodified_fields():
    m = _ctli_like_map()
    raw = _build_send_buffer(m, {"TRTSEL1": "U", "TRTDESC1": "PURCHASE"}, {"TRTSEL1": 0x01, "TRTDESC1": 0x60})
    sb = ScreenBuffer()
    packed = sb.pack_input_buffer(m, {}, template=raw)
    # Unmodified: keep 'U' from template (confirm F10 path)
    offset = 12
    assert packed[offset + 7 : offset + 8] == b"U"
    # User edit overlays only that field
    packed2 = sb.pack_input_buffer(m, {"TRTSEL1": "D"}, template=raw)
    assert packed2[offset + 7 : offset + 8] == b"D"
