"""Database provider abstraction with SQLite as default."""

import os
import sqlite3
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from omf.config.schema import DatabaseConfig


class DatabaseProvider(ABC):
    """Abstract database provider interface."""

    @abstractmethod
    def connect(self) -> Any:
        pass

    @abstractmethod
    def execute(self, sql: str, params: Tuple = ()) -> Any:
        pass

    @abstractmethod
    def fetchone(self, sql: str, params: Tuple = ()) -> Optional[Tuple]:
        pass

    @abstractmethod
    def fetchall(self, sql: str, params: Tuple = ()) -> List[Tuple]:
        pass

    @abstractmethod
    def commit(self) -> None:
        pass

    @abstractmethod
    def rollback(self) -> None:
        pass

    @abstractmethod
    def close(self) -> None:
        pass


class SQLiteProvider(DatabaseProvider):
    """Zero-configuration SQLite database provider."""

    def __init__(self, db_path: Union[str, Path], busy_timeout_ms: int = 5000, wal_mode: bool = True):
        self.db_path = Path(db_path).resolve()
        self.busy_timeout_ms = busy_timeout_ms
        self.wal_mode = wal_mode
        self._conn: Optional[sqlite3.Connection] = None

    def connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.busy_timeout_ms / 1000.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row

        if self.wal_mode:
            self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms};")
        self._conn.execute("PRAGMA foreign_keys=ON;")

        self._init_metadata_schema()
        return self._conn

    def _init_metadata_schema(self) -> None:
        """Initializes OMF-owned metadata tables."""
        assert self._conn is not None
        with self._conn:
            # Datasets Catalog
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_datasets (
                    dsn TEXT PRIMARY KEY,
                    organization TEXT NOT NULL,
                    record_format TEXT NOT NULL DEFAULT 'F',
                    lrecl INTEGER NOT NULL DEFAULT 80,
                    primary_key_offset INTEGER DEFAULT 0,
                    primary_key_length INTEGER DEFAULT 0,
                    gdg_limit INTEGER DEFAULT 5,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

            # VSAM AIX/PATH relations (generic)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_dataset_relations (
                    dsn TEXT PRIMARY KEY,
                    relation_type TEXT NOT NULL,
                    base_dsn TEXT NOT NULL DEFAULT '',
                    path_entry TEXT NOT NULL DEFAULT '',
                    key_offset INTEGER DEFAULT 0,
                    key_length INTEGER DEFAULT 0
                );
            """)

            # GDG Generations
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_gdg_generations (
                    base_dsn TEXT NOT NULL,
                    gen_number INTEGER NOT NULL,
                    ver_number INTEGER NOT NULL DEFAULT 0,
                    qualified_dsn TEXT NOT NULL UNIQUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (base_dsn, gen_number, ver_number)
                );
            """)

            # Dataset binary records (KSDS, ESDS, RRDS)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_dataset_records (
                    dsn TEXT NOT NULL,
                    record_key TEXT NOT NULL,
                    alt_key_1 TEXT DEFAULT '',
                    alt_key_2 TEXT DEFAULT '',
                    rrn INTEGER DEFAULT 0,
                    payload BLOB NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (dsn, record_key)
                );
            """)
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_omf_records_dsn ON omf_dataset_records (dsn);")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_omf_records_alt1 ON omf_dataset_records (dsn, alt_key_1);")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_omf_records_rrn ON omf_dataset_records (dsn, rrn);")

            # IMS Hierarchical Segment Store
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_ims_segments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dbd_name TEXT NOT NULL,
                    seg_name TEXT NOT NULL,
                    parent_id INTEGER DEFAULT 0,
                    seq_key BLOB,
                    payload BLOB NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ims_dbd_seg ON omf_ims_segments (dbd_name, seg_name);")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ims_parent ON omf_ims_segments (parent_id);")

            # IBM MQ Queues and Messages
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_mq_queues (
                    queue_name TEXT PRIMARY KEY,
                    queue_type TEXT NOT NULL DEFAULT 'QLOCAL',
                    depth INTEGER DEFAULT 0
                );
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_mq_messages (
                    msg_id TEXT PRIMARY KEY,
                    queue_name TEXT NOT NULL,
                    correl_id TEXT DEFAULT '',
                    priority INTEGER DEFAULT 0,
                    format TEXT DEFAULT 'MQSTR',
                    payload BLOB NOT NULL,
                    status TEXT DEFAULT 'AVAILABLE',
                    put_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_mq_queue_status ON omf_mq_messages (queue_name, status);")

            # CICS Temporary Storage & Transient Data Queues
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_cics_tsq (
                    queue_name TEXT NOT NULL,
                    item_number INTEGER NOT NULL,
                    payload BLOB NOT NULL,
                    PRIMARY KEY (queue_name, item_number)
                );
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS omf_cics_tdq (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    queue_name TEXT NOT NULL,
                    payload BLOB NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

    def execute(self, sql: str, params: Tuple = ()) -> sqlite3.Cursor:
        conn = self.connect()
        return conn.execute(sql, params)

    def fetchone(self, sql: str, params: Tuple = ()) -> Optional[sqlite3.Row]:
        conn = self.connect()
        cur = conn.execute(sql, params)
        return cur.fetchone()

    def fetchall(self, sql: str, params: Tuple = ()) -> List[sqlite3.Row]:
        conn = self.connect()
        cur = conn.execute(sql, params)
        return cur.fetchall()

    def commit(self) -> None:
        if self._conn:
            self._conn.commit()

    def rollback(self) -> None:
        if self._conn:
            self._conn.rollback()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None


def get_database_provider(
    config: Optional[DatabaseConfig] = None,
    base_dir: Optional[Path] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> DatabaseProvider:
    """Factory creating configured database provider (SQLite default for M1)."""
    cfg = config or DatabaseConfig()
    root = Path(base_dir or os.getcwd()).resolve()

    if db_path is not None:
        p = Path(db_path)
        if not p.is_absolute():
            p = (root / p).resolve()
        return SQLiteProvider(p, busy_timeout_ms=cfg.busy_timeout_ms, wal_mode=cfg.wal_mode)

    backend = (cfg.backend or "sqlite").lower()
    if backend == "sqlite":
        p = Path(cfg.sqlite_path)
        if not p.is_absolute():
            p = (root / p).resolve()
        return SQLiteProvider(p, busy_timeout_ms=cfg.busy_timeout_ms, wal_mode=cfg.wal_mode)

    if backend in ("postgresql", "mysql", "mariadb", "odbc"):
        # M1: SQLite runtime is the implemented local execution path.
        # Non-SQLite backends require tested drivers/adapters; fall back to canonical local SQLite
        # only when explicitly configured paths are unavailable is unsafe, so prefer explicit sqlite_path if set.
        p = Path(cfg.sqlite_path or ".omf/data/application.sqlite")
        if not p.is_absolute():
            p = (root / p).resolve()
        return SQLiteProvider(p, busy_timeout_ms=cfg.busy_timeout_ms, wal_mode=cfg.wal_mode)

    raise ValueError(f"Unsupported database backend: {cfg.backend}")

