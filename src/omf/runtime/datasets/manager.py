"""Dataset Manager handling catalog, VSAM (KSDS/ESDS/RRDS), GDG, and sequential records."""

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from omf.model.air import DatasetDefinition
from omf.runtime.database.provider import DatabaseProvider


class DatasetManager:
    """Manages dataset lifecycle, VSAM key indexation, GDG generations, and records."""

    def __init__(self, db_provider: DatabaseProvider):
        self.db = db_provider

    def define_cluster(
        self,
        dsn: str,
        organization: str = "KSDS",
        lrecl: int = 80,
        recfm: str = "F",
        key_offset: int = 0,
        key_length: int = 0,
    ) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO omf_datasets
            (dsn, organization, record_format, lrecl, primary_key_offset, primary_key_length)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (dsn.upper(), organization.upper(), recfm.upper(), lrecl, key_offset, key_length),
        )
        self.db.commit()

    def define_gdg(self, base_dsn: str, limit: int = 5) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO omf_datasets
            (dsn, organization, gdg_limit)
            VALUES (?, 'GDG_BASE', ?);
            """,
            (base_dsn.upper(), limit),
        )
        self.db.commit()

    def get_dataset(self, dsn: str) -> Optional[Dict[str, Any]]:
        row = self.db.fetchone("SELECT * FROM omf_datasets WHERE dsn = ?;", (dsn.upper(),))
        if row:
            return dict(row)
        return None

    def resolve_dsn(self, requested_dsn: str) -> str:
        """Resolves relative GDG references such as BASE(+1), BASE(0), BASE(-1)."""
        clean_dsn = requested_dsn.strip().upper()
        if not ("(" in clean_dsn and clean_dsn.endswith(")")):
            return clean_dsn

        base_part, rel_part = clean_dsn[:-1].split("(", 1)
        rel_part = rel_part.strip()

        # Check if GDG relative generation
        if not (rel_part.startswith("+") or rel_part.startswith("-") or rel_part == "0"):
            return clean_dsn

        rel_num = int(rel_part)
        base_dsn = base_part.strip()

        # Fetch existing generations ordered by generation number descending
        rows = self.db.fetchall(
            """
            SELECT gen_number, ver_number, qualified_dsn
            FROM omf_gdg_generations
            WHERE base_dsn = ?
            ORDER BY gen_number DESC, ver_number DESC;
            """,
            (base_dsn,),
        )

        if rel_num == 0:
            if rows:
                return rows[0]["qualified_dsn"]
            # No generation exists yet, default to G0001V00
            return f"{base_dsn}.G0001V00"

        elif rel_num > 0:
            latest_gen = rows[0]["gen_number"] if rows else 0
            new_gen = latest_gen + rel_num
            qualified = f"{base_dsn}.G{new_gen:04d}V00"
            self.db.execute(
                """
                INSERT OR REPLACE INTO omf_gdg_generations
                (base_dsn, gen_number, ver_number, qualified_dsn)
                VALUES (?, ?, 0, ?);
                """,
                (base_dsn, new_gen, qualified),
            )
            # Check limit
            ds_info = self.get_dataset(base_dsn)
            limit = ds_info.get("gdg_limit", 5) if ds_info else 5
            all_gens = self.db.fetchall(
                "SELECT qualified_dsn FROM omf_gdg_generations WHERE base_dsn = ? ORDER BY gen_number ASC;",
                (base_dsn,),
            )
            if len(all_gens) > limit:
                to_delete = all_gens[: len(all_gens) - limit]
                for d in to_delete:
                    self.db.execute("DELETE FROM omf_gdg_generations WHERE qualified_dsn = ?;", (d["qualified_dsn"],))
            self.db.commit()
            return qualified

        else:
            # rel_num < 0
            idx = abs(rel_num)
            if idx < len(rows):
                return rows[idx]["qualified_dsn"]
            elif rows:
                return rows[-1]["qualified_dsn"]
            return f"{base_dsn}.G0001V00"

    def write_record(
        self,
        dsn: str,
        payload: Union[bytes, str],
        primary_key: Optional[str] = None,
        alt_key_1: Optional[str] = None,
        alt_key_2: Optional[str] = None,
    ) -> None:
        """Writes or updates a record in the dataset."""
        resolved_dsn = self.resolve_dsn(dsn)
        raw_bytes = payload.encode("latin-1") if isinstance(payload, str) else payload

        ds_info = self.get_dataset(resolved_dsn)
        if not primary_key:
            if ds_info and ds_info["primary_key_length"] > 0:
                off = ds_info["primary_key_offset"]
                l = ds_info["primary_key_length"]
                primary_key = raw_bytes[off : off + l].decode("latin-1", errors="replace")
            else:
                # Auto RRN for sequential/relative
                row_cnt = self.db.fetchone("SELECT COUNT(*) as cnt FROM omf_dataset_records WHERE dsn = ?;", (resolved_dsn,))
                cnt = row_cnt["cnt"] if row_cnt else 0
                primary_key = f"{cnt + 1:010d}"

        self.db.execute(
            """
            INSERT OR REPLACE INTO omf_dataset_records
            (dsn, record_key, alt_key_1, alt_key_2, payload)
            VALUES (?, ?, ?, ?, ?);
            """,
            (resolved_dsn, primary_key, alt_key_1 or "", alt_key_2 or "", raw_bytes),
        )
        self.db.commit()

    def read_record(self, dsn: str, key: str) -> Optional[bytes]:
        """Reads a record by primary key."""
        resolved_dsn = self.resolve_dsn(dsn)
        row = self.db.fetchone(
            "SELECT payload FROM omf_dataset_records WHERE dsn = ? AND record_key = ?;",
            (resolved_dsn, key),
        )
        if row:
            return bytes(row["payload"])
        return None

    def read_by_alt_key(self, dsn: str, alt_key: str) -> List[bytes]:
        """Reads records matching an alternate key (supporting duplicate keys)."""
        resolved_dsn = self.resolve_dsn(dsn)
        rows = self.db.fetchall(
            """
            SELECT payload FROM omf_dataset_records
            WHERE dsn = ? AND (alt_key_1 = ? OR alt_key_2 = ?)
            ORDER BY record_key ASC;
            """,
            (resolved_dsn, alt_key, alt_key),
        )
        return [bytes(r["payload"]) for r in rows]

    def delete_record(self, dsn: str, key: str) -> bool:
        resolved_dsn = self.resolve_dsn(dsn)
        cur = self.db.execute(
            "DELETE FROM omf_dataset_records WHERE dsn = ? AND record_key = ?;",
            (resolved_dsn, key),
        )
        self.db.commit()
        return cur.rowcount > 0

    def browse_records(
        self, dsn: str, start_key: Optional[str] = None, gteq: bool = True
    ) -> List[Tuple[str, bytes]]:
        """Returns ordered list of (record_key, payload) starting from start_key."""
        resolved_dsn = self.resolve_dsn(dsn)
        if start_key:
            op = ">=" if gteq else "="
            rows = self.db.fetchall(
                f"""
                SELECT record_key, payload FROM omf_dataset_records
                WHERE dsn = ? AND record_key {op} ?
                ORDER BY record_key ASC;
                """,
                (resolved_dsn, start_key),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT record_key, payload FROM omf_dataset_records
                WHERE dsn = ?
                ORDER BY record_key ASC;
                """,
                (resolved_dsn,),
            )
        return [(r["record_key"], bytes(r["payload"])) for r in rows]

    def load_from_file(self, dsn: str, file_path: Union[str, Path], record_length: int = 80) -> int:
        """Loads fixed-length records from a text or binary file into a dataset (REPRO emulation)."""
        path = Path(file_path).resolve()
        if not path.is_file():
            return 0

        count = 0
        ds_info = self.get_dataset(dsn)
        lrecl = ds_info["lrecl"] if ds_info else record_length

        # Check if text lines or raw binary
        with open(path, "rb") as fp:
            data = fp.read()

        # If data contains newlines and lines match lrecl approximately
        if b"\n" in data:
            lines = data.splitlines()
            for line in lines:
                # Pad or truncate to lrecl
                padded = line.ljust(lrecl, b" ")[:lrecl]
                self.write_record(dsn, padded)
                count += 1
        else:
            # Fixed binary chunks
            for offset in range(0, len(data), lrecl):
                chunk = data[offset : offset + lrecl]
                if len(chunk) < lrecl:
                    chunk = chunk.ljust(lrecl, b" ")
                self.write_record(dsn, chunk)
                count += 1

        return count

