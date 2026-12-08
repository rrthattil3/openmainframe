"""Unit tests for SQLite storage provider and DatasetManager."""

import pytest
from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.datasets.manager import DatasetManager


def test_sqlite_provider_wal(tmp_path):
    db_file = tmp_path / "test.db"
    provider = SQLiteProvider(str(db_file))
    cur = provider.execute("PRAGMA journal_mode;")
    row = cur.fetchone()
    assert row[0].lower() == "wal"


def test_dataset_manager_ksds(tmp_path):
    db_file = tmp_path / "test_ds.db"
    provider = SQLiteProvider(str(db_file))
    mgr = DatasetManager(provider)

    dsn = "TEST.APP.KSDS"
    mgr.define_cluster(dsn, "KSDS", lrecl=50, key_offset=0, key_length=5)

    mgr.write_record(dsn, b"REC01John Doe                 $1000", primary_key="REC01")
    mgr.write_record(dsn, b"REC02Jane Smith               $2000", primary_key="REC02")

    rec = mgr.read_record(dsn, "REC01")
    assert rec is not None
    assert rec.startswith(b"REC01John Doe")

    records = mgr.browse_records(dsn)
    assert len(records) == 2
    assert records[0][0] == "REC01"
    assert records[1][0] == "REC02"

    deleted = mgr.delete_record(dsn, "REC01")
    assert deleted is True
    assert mgr.read_record(dsn, "REC01") is None


def test_dataset_manager_gdg_resolution(tmp_path):
    db_file = tmp_path / "test_gdg.db"
    provider = SQLiteProvider(str(db_file))
    mgr = DatasetManager(provider)

    base = "TEST.APP.BACKUP"
    mgr.define_gdg(base, limit=3)

    g1 = mgr.resolve_dsn(f"{base}(+1)")
    assert g1 == f"{base}.G0001V00"

    g0 = mgr.resolve_dsn(f"{base}(0)")
    assert g0 == f"{base}.G0001V00"

    g2 = mgr.resolve_dsn(f"{base}(+1)")
    assert g2 == f"{base}.G0002V00"

    curr = mgr.resolve_dsn(f"{base}(0)")
    assert curr == f"{base}.G0002V00"

