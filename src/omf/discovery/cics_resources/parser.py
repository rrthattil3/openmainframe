"""Deterministic CICS CSD resource parser for AIR model generation."""

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from omf.transform.format import split_source_lines

from omf.model.air import (
    CicsFileResource,
    CicsTdQueueResource,
    CicsTransaction,
    ConstructStatus,
)


class CsdParser:
    """Parses DFHCSDUP / CSD resource definition files."""

    @classmethod
    def parse_file(
        cls, file_path: str
    ) -> Tuple[
        List[CicsTransaction],
        List[CicsFileResource],
        List[CicsTdQueueResource],
        List[str],  # mapsets
    ]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_content = fp.read()
        except Exception:
            return [], [], [], []

        # Join lines into logical DEFINE statements
        statements: List[str] = []
        current_stmt: List[str] = []

        for line in split_source_lines(raw_content):
            line_str = line.strip()
            if not line_str or line_str.startswith("*"):
                continue

            if line_str.upper().startswith("DEFINE "):
                if current_stmt:
                    statements.append(" ".join(current_stmt))
                current_stmt = [line_str]
            else:
                if current_stmt:
                    current_stmt.append(line_str)

        if current_stmt:
            statements.append(" ".join(current_stmt))

        transactions: List[CicsTransaction] = []
        files: List[CicsFileResource] = []
        tdqueues: List[CicsTdQueueResource] = []
        mapsets: List[str] = []

        for stmt in statements:
            # 1. TRANSACTION
            tx_m = re.search(r"DEFINE\s+TRANSACTION\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if tx_m:
                tx_id = tx_m.group(1).upper()
                pgm_m = re.search(r"\bPROGRAM\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                pgm_id = pgm_m.group(1).upper() if pgm_m else ""
                grp_m = re.search(r"\bGROUP\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                grp = grp_m.group(1).upper() if grp_m else None
                if tx_id and pgm_id:
                    transactions.append(
                        CicsTransaction(
                            trans_id=tx_id,
                            program_name=pgm_id,
                            source_file=str(file_path),
                            group=grp,
                            status=ConstructStatus.DETECTED,
                        )
                    )
                continue

            # 2. FILE
            f_m = re.search(r"DEFINE\s+FILE\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if f_m:
                fid = f_m.group(1).upper()
                dsn_m = re.search(r"\bDSNAME\s*\(\s*([^\s\)]+)\s*\)", stmt, re.IGNORECASE)
                dsn = dsn_m.group(1).upper() if dsn_m else None
                r = not bool(re.search(r"\bREAD\s*\(\s*NO\s*\)", stmt, re.IGNORECASE))
                u = not bool(re.search(r"\bUPDATE\s*\(\s*NO\s*\)", stmt, re.IGNORECASE))
                a = not bool(re.search(r"\bADD\s*\(\s*NO\s*\)", stmt, re.IGNORECASE))
                b = not bool(re.search(r"\bBROWSE\s*\(\s*NO\s*\)", stmt, re.IGNORECASE))
                d = not bool(re.search(r"\bDELETE\s*\(\s*NO\s*\)", stmt, re.IGNORECASE))
                files.append(
                    CicsFileResource(
                        file_name=fid,
                        dsname=dsn,
                        read=r,
                        update=u,
                        add=a,
                        browse=b,
                        delete=d,
                    )
                )
                continue

            # 3. TDQUEUE
            td_m = re.search(r"DEFINE\s+TDQUEUE\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if td_m:
                qid = td_m.group(1).upper()
                qtype_m = re.search(r"\bTYPE\s*\(\s*([A-Z]+)\s*\)", stmt, re.IGNORECASE)
                qtype = qtype_m.group(1).upper() if qtype_m else "EXTRA"
                dd_m = re.search(r"\bDDNAME\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                ddn = dd_m.group(1).upper() if dd_m else None
                is_rdr = (ddn in ("INREADER", "INTRDR")) if ddn else False
                tdqueues.append(
                    CicsTdQueueResource(
                        queue_name=qid,
                        queue_type=qtype,
                        ddname=ddn,
                        is_internal_reader=is_rdr,
                    )
                )
                continue

            # 4. MAPSET
            ms_m = re.search(r"DEFINE\s+MAPSET\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if ms_m:
                mapsets.append(ms_m.group(1).upper())
                continue

        return transactions, files, tdqueues, mapsets
