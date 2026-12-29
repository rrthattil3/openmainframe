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


def test_formattime_without_datesep_has_no_separator():
    """FORMATTIME MMDDYY(x) with no DATESEP must give mmddyy."""
    from omf.transform.cics import CicsTranslator

    stmt = """EXEC CICS FORMATTIME
          ABSTIME(WS-ABSTIME)
          TIME(WS-TIME-AREA)
          MMDDYY(WS-DATE-AREA)
     END-EXEC"""
    out = CicsTranslator._translate_formattime(stmt)
    assert '"/"' not in out and '":"' not in out
    assert out.count("MOVE SPACES TO OMF-CICS-ARG2") == 2

    bare = CicsTranslator._translate_formattime(
        "EXEC CICS FORMATTIME ABSTIME(A) MMDDYY(D) DATESEP TIME(T) TIMESEP END-EXEC"
    )
    assert 'MOVE "/" TO OMF-CICS-ARG2' in bare and 'MOVE ":" TO OMF-CICS-ARG2' in bare
    quoted = CicsTranslator._translate_formattime(
        "EXEC CICS FORMATTIME ABSTIME(A) YYYYMMDD(D) DATESEP('-') END-EXEC"
    )
    assert 'MOVE "-" TO OMF-CICS-ARG2' in quoted


def test_host_formattime_blank_separator_writes_only_formatted_bytes(tmp_path):
    import time

    from omf.model.air import AIRModel
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import SQLiteProvider
    from omf.runtime.datasets.manager import DatasetManager

    host = CicsHost(
        AIRModel(application_id="t"),
        DatasetManager(SQLiteProvider(tmp_path / "t.sqlite")),
        build_dir=tmp_path,
    )
    date_buf = host._format_cics_time_buffer("FORMATTIME", "MMDDYY", "", 8)
    assert date_buf.decode() == time.strftime("%m%d%y")  # 6 bytes, rest untouched
    time_buf = host._format_cics_time_buffer("FORMATTIME", "TIME", "", 8)
    assert len(time_buf) == 6 and time_buf.isdigit()
    assert host._format_cics_time_buffer("FORMATTIME", "MMDDYY", "/", 8).decode()[2] == "/"


def test_file_read_set_address_of_reads_into_linkage_record():
    # Locate mode (SET(ADDRESS OF x)) must give x storage and read into it,
    # not into the dummy buffer (the program SIGSEGVs on its first READNEXT).
    for verb in ("READ", "READNEXT", "READPREV"):
        src = (
            "       PROCEDURE DIVISION.\n"
            f"           EXEC CICS {verb} FILE('CUSTFILE')\n"
            "                SET (ADDRESS OF CUSTFILE-RECORD)\n"
            "                RIDFLD (WS-BFE-KEY) RESP (R) END-EXEC.\n"
        )
        out = CicsTranslator.translate(src)
        assert "IF ADDRESS OF CUSTFILE-RECORD = NULL" in out, verb
        assert "ALLOCATE CUSTFILE-RECORD" in out, verb
        assert "BY REFERENCE CUSTFILE-RECORD" in out, verb
        assert "MOVE LENGTH OF CUSTFILE-RECORD TO OMF-CICS-LEN" in out, verb


def test_file_read_into_is_unchanged():
    src = (
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS READNEXT DATASET('APPBAT') INTO(REC) RIDFLD(K)\n"
        "                RESP(R) END-EXEC.\n"
    )
    out = CicsTranslator.translate(src)
    assert "BY REFERENCE REC" in out and "ALLOCATE" not in out


def test_host_keeps_low_values_ridfld(tmp_path):
    from omf.model.air import AIRModel
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import SQLiteProvider
    from omf.runtime.datasets.manager import DatasetManager

    host = CicsHost(
        AIRModel(application_id="t"),
        DatasetManager(SQLiteProvider(tmp_path / "t.sqlite")),
        build_dir=tmp_path,
    )
    host.dataset_manager.get_dataset = lambda dsn: {"primary_key_length": 30}
    # Bridge sends 32 bytes; a LOW-VALUES RIDFLD is the key, not padding.
    assert host._normalize_vsam_key("D", b"\x00" * 32) == "\x00" * 30
    # Ordinary keys still stop at NUL padding and are space-filled.
    assert host._normalize_vsam_key("D", b"AB12" + b"\x00" * 28) == "AB12".ljust(30)


def _bare_host(tmp_path, key_len):
    from omf.model.air import AIRModel
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import SQLiteProvider
    from omf.runtime.datasets.manager import DatasetManager

    host = CicsHost(
        AIRModel(application_id="t"),
        DatasetManager(SQLiteProvider(tmp_path / "t.sqlite")),
        build_dir=tmp_path,
    )
    host.dataset_manager.get_dataset = lambda dsn: {"primary_key_length": key_len}
    return host


def test_host_keeps_binary_key_bytes_after_nul(tmp_path):
    host = _bare_host(tmp_path, 18)
    # Key layout: X(1) X(10) S9(9) COMP-3 S9(3) COMP-3; +001 packs to X'001C'.
    key = b"LAA01234567" + b"\x07\x98\x79\x68\x4c" + b"\x00\x1c"
    assert host._normalize_vsam_key("D", key + b"XX" * 7) == key.decode("latin-1")


def test_startbr_passes_equal_and_generic_keylength():
    src = (
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS STARTBR DATASET('DOCMAST') RIDFLD(DOC-KEY)\n"
        "                GENERIC KEYLENGTH (11) RESP(R) EQUAL END-EXEC.\n"
        "           EXEC CICS STARTBR DATASET('APPBAT') RIDFLD(K) GTEQ\n"
        "                RESP(R) END-EXEC.\n"
    )
    out = CicsTranslator.translate(src)
    assert "MOVE 8 TO OMF-CICS-FLAGS" in out and "MOVE 11 TO OMF-CICS-LEN" in out
    assert "MOVE 0 TO OMF-CICS-FLAGS" in out and "MOVE 0 TO OMF-CICS-LEN" in out


def test_host_startbr_generic_equal(tmp_path):
    host = _bare_host(tmp_path, 18)
    dm = host.dataset_manager
    k1 = b"LAA01234567\x07\x98\x79\x68\x4c\x00\x1c"
    k2 = b"LBB01234567\x07\x98\x79\x68\x4c\x00\x1c"
    for k in (k1, k2):
        dm.write_record("D", k + b"R" * 24, primary_key=k.decode("latin-1"))
    generic = b"LAA01234567" + b"\x00\x00\x00\x00\x0c\x00\x0c"
    resp = host.process_command("STARTBR", "D", "", 8, 11, b"", generic + b"\x00" * 14)
    assert resp[0] == 0
    nxt = host.process_command("READNEXT", "D", "", 0, 42, b"", generic)
    assert nxt[0] == 0 and nxt[4] == k1
    missing = b"LCC01234567" + b"\x00\x00\x00\x00\x0c\x00\x0c"
    assert host.process_command("STARTBR", "D", "", 8, 11, b"", missing)[0] == 13
    # Without EQUAL a missing key positions at the next record (GTEQ).
    assert host.process_command("STARTBR", "D", "", 0, 11, b"", missing)[0] == 0


def test_bms_column72_continuation_inside_literal(tmp_path):
    def card(text, cont=" ", seq="00000010"):
        return text.ljust(71)[:71] + cont + seq + "\n"

    src = (
        card("M        DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT")
        + card("M        DFHMDI SIZE=(24,80)")
        + card("         DFHMDF POS=(1,1),LENGTH=56,", "*")
        # The literal runs to column 71, then resumes at column 16.
        + card("               INITIAL='" + "DEMONSTRATION ONLINE INDE".rjust(71 - 24), "*")
        + card("               X INQUIRY',ATTRB=(PROT,NO", "*")
        + card("               RM)")
        + card("         DFHMSD TYPE=FINAL")
    )
    p = tmp_path / "m.bms"
    p.write_text(src)
    from omf.discovery.bms.parser import BmsParser

    f = BmsParser.parse_file(str(p)).maps[0].fields[0]
    assert f.initial_text.strip() == "DEMONSTRATION ONLINE INDEX INQUIRY"
    assert "*" not in f.initial_text and f.attr_dark is False


def test_screen_decodes_3270_attribute_characters():
    # Shops define attributes as 3270 characters: under
    # ASCII they must be read as the EBCDIC codes they stand for.
    dec = ScreenBuffer._decode_attr
    assert dec(ord("@"), True) == (True, True)    # ASK dark
    assert dec(ord("%"), True) == (True, True)    # PROT dark
    assert dec(ord("-"), True) == (True, False)   # PROT normal
    assert dec(ord(" "), True) == (False, False)  # UNP normal
    assert dec(ord("H"), True) == (False, False)  # UNP bright
    assert dec(ord("<"), True) == (False, True)   # UNP dark
    assert dec(0, True) == (None, None)           # LOW-VALUES: unchanged
    # OMF DFHBMSCA hex values keep their meaning.
    assert dec(0x40, False) == (False, None)      # DFHBMUNP
    assert dec(0x60, False) == (True, None)       # DFHBMPRO
    assert dec(0x6C, False) == (True, True)       # DFHBMPFD


def test_host_read_does_not_echo_bytes_past_ridfld(tmp_path):
    host = _bare_host(tmp_path, 6)
    rec = b"USERIDSMITHER, JOHN       TOWER A   03SUPPLY ".ljust(60)
    host.dataset_manager.write_record("N", rec, primary_key="USERID")
    # RIDFLD is the first 6 bytes of the INTO record; the bridge sends 32.
    wire_key = b"USERID" + b"\x00" * 26
    resp, _r2, ln, data, key_out = host.process_command("READ", "N", "", 0, 60, b"", wire_key)
    assert resp == 0 and data == rec
    assert key_out == b"USERID"


def test_screen_keeps_initial_text_for_low_value_fields(tmp_path):
    # MOVE LOW-VALUES TO map + SEND MAP: a named label with no data keeps its
    # INITIAL text (such as a named label); a field with data shows the data.
    p = tmp_path / "m.bms"
    p.write_text(
        "M        DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT\n"
        "M        DFHMDI SIZE=(24,80)\n"
        "TBUSID   DFHMDF POS=(10,02),LENGTH=13,INITIAL='BUSINESS ID: ',ATTRB=(PROT,NORM)\n"
        "BUSID    DFHMDF POS=(10,17),LENGTH=2,INITIAL='XX',ATTRB=(UNPROT,NORM)\n"
        "         DFHMSD TYPE=FINAL\n"
    )
    bms_map = BmsParser.parse_file(str(p)).maps[0]
    scr = ScreenBuffer()
    raw = bytearray(scr.pack_input_buffer(bms_map, {}))
    raw[:] = b"\x00" * len(raw)
    blocks = list(scr._iter_symbolic_blocks(bms_map, bytes(raw)))
    _f, off, data_off, flen, _oh, _b = blocks[1]
    raw[off + data_off : off + data_off + flen] = b"L1"
    scr.load_bms_map(bms_map, bytes(raw))
    row = scr.render_text().splitlines()[9]
    assert row[1:14] == "BUSINESS ID: "
    assert row[16:18] == "L1"


def _label_map(tmp_path):
    p = tmp_path / "lab.bms"
    p.write_text(
        "M        DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT\n"
        "M        DFHMDI SIZE=(24,80)\n"
        "TLAB     DFHMDF POS=(05,02),LENGTH=6,INITIAL='LABEL:',ATTRB=(PROT,NORM,FSET)\n"
        "INP      DFHMDF POS=(05,10),LENGTH=2,ATTRB=(UNPROT,NORM)\n"
        "MSG      DFHMDF POS=(20,02),LENGTH=10,ATTRB=(PROT,NORM)\n"
        "         DFHMSD TYPE=FINAL\n"
    )
    return BmsParser.parse_file(str(p)).maps[0]


def _send(scr, bms_map, attrs=None, data=None):
    raw = bytearray(len(scr.pack_input_buffer(bms_map, {})))
    blocks = {f.name: (off, doff, flen) for f, off, doff, flen, _o, _b in scr._iter_symbolic_blocks(bms_map, bytes(raw))}
    for name, a in (attrs or {}).items():
        raw[blocks[name][0] + 2] = ord(a)
    for name, text in (data or {}).items():
        off, doff, flen = blocks[name]
        raw[off + doff : off + doff + flen] = text.encode().ljust(flen)[:flen]
    return bytes(raw), blocks


def test_screen_dataonly_keeps_dark_label_and_receive_resets_attribute(tmp_path):
    m = _label_map(tmp_path)
    scr = ScreenBuffer()
    # Full send hides the label ('%' = protected dark) and shows a message.
    raw, blocks = _send(scr, m, attrs={"TLAB": "%"}, data={"MSG": "BAD INPUT"})
    scr.load_bms_map(m, raw)
    assert "LABEL:" not in scr.render_text()
    # DATAONLY with LOW-VALUE attribute: the label stays dark.
    raw2, _ = _send(scr, m)
    scr.load_bms_map(m, raw2, dataonly=True)
    assert "LABEL:" not in scr.render_text() and "BAD INPUT" in scr.render_text()
    # RECEIVE: A/F byte is X'00'; MSG (no MDT) comes back empty, typed INP does.
    inp = scr.pack_input_buffer(m, {"INP": "L1"}, template=raw2)
    off, doff, flen = blocks["MSG"]
    assert inp[off + 2] == 0 and inp[off + doff : off + doff + flen] == b"\x00" * flen
    off, doff, flen = blocks["TLAB"]
    # '%' (no MDT) replaced the map's FSET, so the label is not sent back either.
    assert inp[off + 2] == 0 and inp[off + doff : off + doff + flen] == b"\x00" * flen
    off, doff, flen = blocks["INP"]
    assert inp[off:off + 2] == b"\x00\x02" and inp[off + 2] == 0 and inp[off + doff : off + doff + flen] == b"L1"
    # Full SEND MAP of what was received: the label gets its map ATTRB again.
    scr.load_bms_map(m, inp, erase=True)
    assert "LABEL:" in scr.render_text() and "BAD INPUT" not in scr.render_text()


def test_screen_send_without_erase_keeps_text_of_low_value_fields(tmp_path):
    m = _label_map(tmp_path)
    scr = ScreenBuffer()
    raw, _ = _send(scr, m, data={"MSG": "SMITHER"})
    scr.load_bms_map(m, raw)
    scr.load_bms_map(m, _send(scr, m)[0], erase=False)
    assert "SMITHER" in scr.render_text()
    scr.load_bms_map(m, _send(scr, m)[0], erase=True)
    assert "SMITHER" not in scr.render_text()


def test_send_map_passes_dataonly_erase_frset_flags():
    src = (
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS SEND MAP('M1') MAPSET('S1') FROM(M1O)\n"
        "                DATAONLY CURSOR FRSET END-EXEC.\n"
        "           EXEC CICS SEND MAP('M2') MAPSET('S2') FROM(M2O)\n"
        "                ERASE CURSOR END-EXEC.\n"
    )
    out = CicsTranslator.translate(src)
    assert "MOVE 5 TO OMF-CICS-FLAGS" in out and "MOVE 2 TO OMF-CICS-FLAGS" in out


def test_bms_initial_keeps_doubled_quotes(tmp_path):
    p = tmp_path / "q.bms"
    p.write_text(
        "M        DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT\n"
        "M        DFHMDI SIZE=(24,80)\n"
        "TINDEL   DFHMDF POS=(10,02),LENGTH=34,INITIAL='PUT A ''Y'' NEXT TO DESIRED FUNCTION',ATTRB=(PROT,NORM)\n"
        "         DFHMSD TYPE=FINAL\n"
    )
    f = BmsParser.parse_file(str(p)).maps[0].fields[0]
    assert f.initial_text == "PUT A 'Y' NEXT TO DESIRED FUNCTION" and f.attr_prot


def test_temporary_storage_queue_translation():
    src = (
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS WRITEQ TS QUEUE(QN) FROM(REC)\n"
        "                LENGTH(LENGTH OF REC) RESP(R) END-EXEC.\n"
        "           EXEC CICS WRITEQ TS QUEUE(QN) FROM(TD-REC)\n"
        "                ITEM(IT) REWRITE RESP(R) END-EXEC.\n"
        "           EXEC CICS READQ TS QUEUE(QN) SET(ADDRESS OF SHAD)\n"
        "                LENGTH(LENGTH OF SHAD) ITEM(IT) RESP(R) END-EXEC.\n"
        "           EXEC CICS READQ TS QUEUE(QN) INTO(REC)\n"
        "                LENGTH(LN) NEXT RESP(R) END-EXEC.\n"
        "           EXEC CICS WRITEQ TD QUEUE('JOBS') FROM(REC) END-EXEC.\n"
    )
    out, reports = CicsTranslator.translate_reported(src)
    assert not [r for r in reports if r["status"] == "unsupported"]
    assert out.count('MOVE "WRITEQ_TS" TO OMF-CICS-CMD') == 2
    assert out.count('MOVE "WRITEQ_TD" TO OMF-CICS-CMD') == 1
    assert "MOVE IT TO OMF-CICS-ARG2" in out
    assert "MOVE 1 TO OMF-CICS-FLAGS" in out
    assert "ALLOCATE SHAD" in out and "BY REFERENCE SHAD" in out
    assert "MOVE OMF-CICS-LEN TO LN" in out


def test_host_temporary_storage_queue(tmp_path):
    host = _bare_host(tmp_path, 8)

    def q(cmd, item="", flags=0, length=0, data=b""):
        r = host.process_command(cmd, "DEMOT001", item, flags, length, data, b"")
        return r[0], r[2], r[3]

    assert q("READQ_TS", "0001", length=9)[0] == 44  # QIDERR
    assert q("WRITEQ_TS", length=3, data=b"\x00A\xff") == (0, 1, b"")
    assert q("WRITEQ_TS", length=2, data=b"BB") == (0, 2, b"")
    assert q("READQ_TS", "0001", length=9) == (0, 3, b"\x00A\xff")
    assert q("READQ_TS", flags=2, length=9) == (0, 2, b"BB")
    assert q("READQ_TS", flags=2, length=9)[0] == 26  # ITEMERR past the end
    assert q("WRITEQ_TS", "0001", 1, 4, b"NEWX") == (0, 1, b"")
    assert q("READQ_TS", "0001", length=2) == (22, 4, b"NE")  # LENGERR
    assert q("WRITEQ_TS", "0009", 1, 1, b"Z")[0] == 26
    assert q("DELETEQ_TS")[0] == 0
    assert q("DELETEQ_TS")[0] == 44


def test_screen_keeps_typed_text_after_dataonly_and_flags_erased_field(tmp_path):
    m = _parse(tmp_path, _BMS_NO_DSATTS).maps[0]
    blank = bytes(12) + bytes(4) + bytes(13)
    buf = ScreenBuffer()
    buf.load_bms_map(m, blank)
    assert buf.pack_input_buffer(m, {"SEL1": "7"}, template=blank)[12:16] == b"\x00\x01\x007"
    # Error message comes back DATAONLY with SEL1 at LOW-VALUES: 7 stays.
    buf.load_bms_map(m, blank[:19] + b"BAD CHOICE", dataonly=True, erase=False, frset=True)
    assert buf.field_state["SEL1"]["value"] == "7"
    assert "BAD CHOICE" in buf.render_text()
    # Erasing it answers L=0 with the X'80' flag byte; untouched blanks do not.
    assert buf.pack_input_buffer(m, {"SEL1": ""}, template=blank)[12:16] == b"\x00\x00\x80\x00"
    assert buf.pack_input_buffer(m, {"SEL1": ""}, template=blank)[12:16] == b"\x00\x00\x00\x00"
