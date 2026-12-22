"""BMS symbolic-map overlay compatibility regressions (EF-3)."""

from omf.discovery.bms.parser import BmsParser
from omf.model.air import BmsField, BmsMap, BmsMapSet
from omf.runtime.terminal.screen import ScreenBuffer


def _sample_map() -> BmsMap:
    return BmsMap(
        name="MAPA",
        lines=24,
        columns=80,
        fields=[
            BmsField(name="F1", line=1, column=1, length=5, initial_text="AAAAA", attr_prot=True),
            BmsField(name="F2", line=1, column=10, length=6, initial_text="", attr_prot=False),
        ],
    )


def test_generated_symbolic_copybook_has_overlay_compatible_io_fields():
    mset = BmsMapSet(name="SET1", source_file="x.bms", maps=[_sample_map()])
    cpy = BmsParser.generate_symbolic_copybook(mset)
    # Base overlay: L(2)+A(1)+I(n)=3+n, output filler(3)+O(n) overlays I at same offset.
    assert "02  F1L    COMP  PIC  S9(4)." in cpy
    assert "02  F1A    PICTURE X." in cpy
    assert "02  F1I  PIC X(5)." in cpy
    assert "02  F1O  PIC X(5)." in cpy
    # Output uses 3-byte filler overlay for L+A, then O at same I position.
    assert "02  FILLER PICTURE X(3)." in cpy
    # No DSATTS declared on this map => no extended-attr C/H bytes (A14).
    assert "02  F1C    PICTURE X." not in cpy
    assert "02  F1H    PICTURE X." not in cpy


def test_generated_symbolic_copybook_dsatts_adds_ch_without_shifting_io():
    m = _sample_map()
    m.dsatts = ["COLOR", "HILIGHT"]
    m.block_overhead = 5
    m.data_offset = 3
    cpy = BmsParser.generate_symbolic_copybook(BmsMapSet(name="SET1", source_file="x.bms", maps=[m]))
    assert "02  F1I  PIC X(5)." in cpy
    assert "02  F1O  PIC X(5)." in cpy
    assert "02  FILLER PICTURE X(3)." in cpy
    assert "02  F1C    PICTURE X." in cpy
    assert "02  F1H    PICTURE X." in cpy


def test_symbolic_buffer_round_trip_and_overlay_offsets():
    m = _sample_map()
    # Explicit no-DSATTS (A14) layout: 3-byte block overhead.
    m.dsatts = []
    m.block_overhead = 3
    m.data_offset = 3
    for f in m.fields:
        f.block_overhead = 3
        f.data_offset = 3
    sb = ScreenBuffer()
    packed = sb.pack_input_buffer(m, {"F2": "XYZ"})

    # No-DSATTS: 12-byte prefix + 2 fields * (3+n) = 12 + (8) + (9) = 29
    assert len(packed) == 29

    # F1: offset 12, I at 15 len 5; F2: offset 20, I at 23 len 6
    assert packed[15:20] == b"AAAAA"
    assert packed[23:29] == b"XYZ   "

    # Overlay means O data would be read from same offsets as I.
    vals = sb._extract_symbolic_values(m, packed)
    assert vals["F1"] == "AAAAA"
    assert vals["F2"] == "XYZ   "

    # Simulate output buffer with same layout and O at same offsets.
    out_buf = bytearray(b"\x00" * 29)
    out_buf[15:20] = b"HELLO"
    out_buf[23:29] = b"WORLD!"
    vals_out = sb._extract_symbolic_values(m, bytes(out_buf))
    assert vals_out["F1"] == "HELLO"
    assert vals_out["F2"] == "WORLD!"


def test_load_bms_map_renders_named_fields_in_correct_columns():
    m = BmsMap(
        name="LIST",
        lines=24,
        columns=80,
        fields=[
            BmsField(name="TITLE", line=1, column=1, length=5, initial_text="TITLE", attr_prot=True),
            BmsField(name="COL1", line=2, column=1, length=8, initial_text="", attr_prot=True),
            BmsField(name="COL2", line=2, column=20, length=8, initial_text="", attr_prot=True),
        ],
    )
    sb = ScreenBuffer()
    # Build an output-like overlay buffer: prefix + 3 fields * (5+n)
    buf = bytearray(b" " * (12 + 10 + 13 + 13))
    # TITLE at offset 15, COL1 at 25, COL2 at 38
    buf[15:20] = b"TITLE"
    buf[25:33] = b"USER0001"
    buf[38:46] = b"ALICE   "
    sb.load_bms_map(m, bytes(buf))
    rendered = sb.render_text().splitlines()
    assert rendered[0].startswith("TITLE")
    assert rendered[1][0:8] == "USER0001"
    assert rendered[1][19:27] == "ALICE   "
