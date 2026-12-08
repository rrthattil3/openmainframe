"""Generic VSAM KSDS key offset/length and browse regressions (EF-5)."""

from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager


def test_ksds_browse_returns_keys_by_catalog_offset_and_length(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    ds.define_cluster(
        "APP.DATA.KSDS",
        organization="KSDS",
        lrecl=40,
        recfm="F",
        key_offset=4,
        key_length=8,
    )
    # Key at offset 4, length 8
    ds.write_record("APP.DATA.KSDS", b"AAAA00001234BBBBYYYYYYYYYYYYYYYYYYYYYYYY")
    ds.write_record("APP.DATA.KSDS", b"AAAA00005678CCCCYYYYYYYYYYYYYYYYYYYYYYYY")
    ds.write_record("APP.DATA.KSDS", b"AAAA00003456DDDDYYYYYYYYYYYYYYYYYYYYYYYY")

    rows = ds.browse_records("APP.DATA.KSDS")
    keys = [k for k, _ in rows]
    assert keys == ["00001234", "00003456", "00005678"]

    rows2 = ds.browse_records("APP.DATA.KSDS", start_key="00003456", gteq=True)
    assert [k for k, _ in rows2] == ["00003456", "00005678"]


def test_ksds_read_and_browse_with_padded_character_key(tmp_path):
    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    ds.define_cluster(
        "APP.CUSTOMER.KSDS",
        organization="KSDS",
        lrecl=32,
        recfm="F",
        key_offset=0,
        key_length=10,
    )
    rec1 = b"CUST000001JOHN      SMITH     "
    rec2 = b"CUST000002JANE      DOE       "
    ds.write_record("APP.CUSTOMER.KSDS", rec1)
    ds.write_record("APP.CUSTOMER.KSDS", rec2)

    assert ds.read_record("APP.CUSTOMER.KSDS", "CUST000001") == rec1
    assert ds.read_record("APP.CUSTOMER.KSDS", "CUST000002") == rec2

    browsed = ds.browse_records("APP.CUSTOMER.KSDS", start_key="CUST000001", gteq=True)
    assert [k for k, _ in browsed] == ["CUST000001", "CUST000002"]


def test_cics_startbr_readnext_returns_catalog_keys(tmp_path):
    from omf.model.air import AIRModel
    from omf.runtime.cics.host import CicsHost

    db = SQLiteProvider(tmp_path / "db.sqlite")
    ds = DatasetManager(db)
    air = AIRModel(application_id="app", source_root=str(tmp_path))
    host = CicsHost(air, ds)

    dsn = "AWS.M2.APP.CARD.KSDS"
    ds.define_cluster(dsn, organization="KSDS", lrecl=24, recfm="F", key_offset=0, key_length=16)
    ds.write_record(dsn, b"0000000000000002REC2            ")
    ds.write_record(dsn, b"0000000000000001REC1            ")
    ds.write_record(dsn, b"0000000000000003REC3            ")

    resp, resp2, _, _, _ = host.process_command("STARTBR", dsn, "", 0, 0, b"", b"                ", session_id="s1")
    assert (resp, resp2) == (0, 0)

    keys = []
    for _ in range(3):
        resp, resp2, rlen, data, key = host.process_command("READNEXT", dsn, "", 0, 24, b"", b"", session_id="s1")
        assert (resp, resp2) == (0, 0)
        keys.append(key.decode("latin-1", errors="replace").rstrip("\x00").rstrip())
    resp, resp2, *_ = host.process_command("READNEXT", dsn, "", 0, 24, b"", b"", session_id="s1")
    assert (resp, resp2) == (20, 0)
    assert keys == ["0000000000000001", "0000000000000002", "0000000000000003"]
