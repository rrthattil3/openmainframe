from pathlib import Path

from omf.discovery.bms.parser import BmsParser
from omf.discovery.datasets.parser import DatasetCatalogParser
from omf.runtime.terminal.screen import ScreenBuffer
from omf.transform.cics import CicsTranslator

_BMS_NO_DSATTS = """\
MENU1    DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT,TIOAPFX=YES
MENU1    DFHMDI SIZE=(24,80),MAPATTS=(VALIDN)
SEL1     DFHMDF POS=(14,44),LENGTH=1,ATTRB=(UNPROT,NUM,IC)
ERRMSG   DFHMDF POS=(23,01),LENGTH=10,ATTRB=(ASKIP)
         DFHMSD TYPE=FINAL
"""

_BMS_DSATTS = _BMS_NO_DSATTS.replace(
    "TIOAPFX=YES", "TIOAPFX=YES,DSATTS=(COLOR,HILIGHT)"
)


def _parse(tmp_path: Path, text: str):
    p = tmp_path / "MENU1.bms"
    p.write_text(text)
    return BmsParser.parse_file(str(p))


def test_bms_without_dsatts_uses_standard_three_byte_blocks(tmp_path: Path):
    mset = _parse(tmp_path, _BMS_NO_DSATTS)
    m = mset.maps[0]
    assert (m.data_offset, m.block_overhead) == (3, 3)
    assert all(f.block_overhead == 3 for f in m.fields if f.name)

    # Packed input: 12-byte prefix, then L(2)+A(1)+data per field, no extra bytes.
    buf = ScreenBuffer().pack_input_buffer(m, {"SEL1": "1"})
    assert len(buf) == 12 + (3 + 1) + (3 + 10)
    assert buf[12 + 3:12 + 4] == b"1"

    cpy = BmsParser.generate_symbolic_copybook(mset)
    assert "SEL1C" not in cpy and "SEL1H" not in cpy
    assert "FILLER PICTURE X(3)" in cpy


def test_bms_with_dsatts_keeps_extended_layout(tmp_path: Path):
    m = _parse(tmp_path, _BMS_DSATTS).maps[0]
    assert m.block_overhead == 5


def test_read_gteq_sets_flag_bit():
    src = (
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS READ DATASET('APPCTL') INTO(REC) RIDFLD(K)\n"
        "                GTEQ UPDATE RESP(R) END-EXEC.\n"
    )
    out = CicsTranslator.translate(src)
    assert "MOVE 5 TO OMF-CICS-FLAGS" in out


def test_idcams_define_cluster_with_sequence_numbers():
    text = (
        " DEFINE -                                                               00070000\n"
        "    CLUSTER -                                                           00080000\n"
        "           ( NAME(DEMO.DATABASE.KSDS) INDEXED ) -                       00090000\n"
        "      DATA ( KEYS(18 0) -                                               00100000\n"
        "            RECORDSIZE(42 42) )                                         00110000\n"
    )
    ds = DatasetCatalogParser.parse_idcams_define_text(text)
    d = ds["DEMO.DATABASE.KSDS"]
    assert (d.organization, d.lrecl, d.primary_key_offset, d.primary_key_length) == ("KSDS", 42, 0, 18)


def test_idcams_nonindexed_is_esds():
    ds = DatasetCatalogParser.parse_idcams_define_text(
        "  DEFINE CLUSTER (NAME(A.B.ESDS) NONINDEXED RECORDSIZE(80 120))\n"
    )
    d = ds["A.B.ESDS"]
    assert (d.organization, d.lrecl, d.record_format, d.primary_key_length) == ("ESDS", 120, "V", 0)
