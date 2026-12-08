"""IEBGENER utility emulation (sequential dataset copy and generation)."""

from pathlib import Path
from typing import Any, Dict
from omf.runtime.utilities.base import BaseUtility


class IebgenerUtility(BaseUtility):
    """MVS IEBGENER utility - copies sequential records from SYSUT1 to SYSUT2."""

    def execute(
        self,
        step_name: str,
        parm: str,
        dd_map: Dict[str, Any],
        sysin_data: str,
    ) -> int:
        sysut1_dd = dd_map.get("SYSUT1")
        sysut2_dd = dd_map.get("SYSUT2")

        if not sysut1_dd or not sysut2_dd:
            return 8

        # Read source records
        records = []
        p1 = getattr(sysut1_dd, "path", None)
        p2 = getattr(sysut2_dd, "path", None)

        if getattr(sysut1_dd, "is_instream", False) and getattr(sysut1_dd, "instream_data", None):
            data = sysut1_dd.instream_data
            if isinstance(data, bytes):
                records = data.splitlines()
            else:
                records = [line.encode("latin-1") for line in str(data).splitlines()]
        elif p1 and Path(str(p1)).is_file():
            with open(str(p1), "rb") as fp:
                content = fp.read()
            if b"\n" in content or b"\r" in content:
                records = content.splitlines()
            else:
                # treat as fixed blocks if any
                records = [ln for ln in content.splitlines() if ln != b""]
        elif getattr(sysut1_dd, "dsn", None):
            ds_records = self.dataset_mgr.browse_records(sysut1_dd.dsn)
            records = [r[1] for r in ds_records]

        # Write to target
        out_dsn = getattr(sysut2_dd, "dsn", None)
        if out_dsn:
            # If instream/text source, preserve line text as fixed records; dataset manager pads by lrecl if known
            for rec in records:
                self.dataset_mgr.write_record(out_dsn, rec)
        elif p2:
            with open(str(p2), "wb") as fp:
                for rec in records:
                    fp.write(rec + b"\n")

        return 0
