"""SORT / DFSORT utility emulation."""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from omf.runtime.datasets.manager import DatasetManager
from omf.runtime.utilities.base import BaseUtility


class SortUtility(BaseUtility):
    """MVS SORT utility handling SORT FIELDS=(pos,len,format,order,...) and SORT FIELDS=COPY."""

    def execute(
        self,
        step_name: str,
        parm: str,
        dd_map: Dict[str, Any],
        sysin_data: str,
    ) -> int:
        sortin_dd = dd_map.get("SORTIN")
        sortout_dd = dd_map.get("SORTOUT")

        if not sortin_dd or not sortout_dd:
            return 8

        # 1. Read input records
        records: List[bytes] = []
        p_in = getattr(sortin_dd, "path", None)
        p_out = getattr(sortout_dd, "path", None)

        if sortin_dd.dsn:
            ds_records = self.dataset_mgr.browse_records(sortin_dd.dsn)
            records = [r[1] for r in ds_records]
        elif p_in and Path(p_in).is_file():
            with open(p_in, "rb") as fp:
                records = fp.read().splitlines()

        # 2. Parse SORT statement in SYSIN
        sort_fields = self._parse_sort_fields(sysin_data)

        # 3. Sort records if fields are specified
        if sort_fields:
            def sort_key(rec: bytes):
                keys = []
                for pos, length, fmt, order in sort_fields:
                    # 1-based pos to 0-based
                    start = pos - 1
                    end = start + length
                    val = rec[start:end] if len(rec) >= end else rec[start:].ljust(length, b" ")
                    keys.append((val, order == "A"))
                return keys

            # Python sort with custom comparator / tuples
            records.sort(key=lambda r: tuple(v if asc else bytes([255 - b for b in v]) for v, asc in sort_key(r)))

        # 4. Write records to SORTOUT
        if sortout_dd.dsn:
            for rec in records:
                self.dataset_mgr.write_record(sortout_dd.dsn, rec)
        elif sortout_dd.path:
            with open(sortout_dd.path, "wb") as fp:
                for rec in records:
                    fp.write(rec + b"\n")

        return 0

    def _parse_sort_fields(self, sysin: str) -> List[Tuple[int, int, str, str]]:
        """Parses FIELDS=(pos,len,fmt,order,...) from SYSIN."""
        fields = []
        m = re.search(r"SORT\s+FIELDS\s*=\s*\((.*?)\)", sysin, re.IGNORECASE | re.DOTALL)
        if not m:
            return fields

        body = m.group(1).strip()
        if body.upper() == "COPY":
            return fields

        # Tokens separated by commas
        tokens = [t.strip().upper() for t in body.split(",") if t.strip()]
        for i in range(0, len(tokens) - 3, 4):
            try:
                pos = int(tokens[i])
                length = int(tokens[i + 1])
                fmt = tokens[i + 2]
                order = tokens[i + 3]
                fields.append((pos, length, fmt, order))
            except (ValueError, IndexError):
                break

        return fields
