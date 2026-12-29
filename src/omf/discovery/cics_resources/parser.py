"""Deterministic CICS CSD resource parser for AIR model generation."""

import re
from dataclasses import dataclass, field
from typing import List, Tuple

from omf.transform.format import split_source_lines

from omf.model.air import (
    CicsDb2EntryResource,
    CicsDb2TranResource,
    CicsLibraryResource,
    CicsGenericResource,
    CicsFileResource,
    CicsProgramResource,
    CicsTdQueueResource,
    CicsTransaction,
    ConstructStatus,
)


@dataclass
class CsdParseResult:
    transactions: List[CicsTransaction] = field(default_factory=list)
    files: List[CicsFileResource] = field(default_factory=list)
    tdqueues: List[CicsTdQueueResource] = field(default_factory=list)
    mapsets: List[str] = field(default_factory=list)
    programs: List[CicsProgramResource] = field(default_factory=list)
    db2entries: List[CicsDb2EntryResource] = field(default_factory=list)
    db2trans: List[CicsDb2TranResource] = field(default_factory=list)
    libraries: List[CicsLibraryResource] = field(default_factory=list)
    resources: List[CicsGenericResource] = field(default_factory=list)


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
        """Backward-compatible 4-tuple parse."""
        r = cls.parse_file_full(file_path)
        return r.transactions, r.files, r.tdqueues, r.mapsets

    @classmethod
    def parse_file_full(cls, file_path: str) -> CsdParseResult:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_content = fp.read()
        except Exception:
            return CsdParseResult()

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

        out = CsdParseResult()

        for stmt in statements:
            # Generic capture: any DFHCSDUP DEFINE <TYPE>(name) ... (no guessing).
            m_def = re.search(r"DEFINE\s+([A-Z0-9]+)\s*\(\s*([A-Z0-9._@#\$-]+)\s*\)", stmt, re.IGNORECASE)
            if m_def:
                rtype = m_def.group(1).upper()
                rname = m_def.group(2).upper()
                grp_m = re.search(r"\bGROUP\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                out.resources.append(CicsGenericResource(
                    resource_type=rtype,
                    name=rname,
                    group=grp_m.group(1).upper() if grp_m else None,
                    source_file=str(file_path),
                ))

            # 1. TRANSACTION
            tx_m = re.search(r"DEFINE\s+TRANSACTION\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if tx_m:
                tx_id = tx_m.group(1).upper()
                pgm_m = re.search(r"\bPROGRAM\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                pgm_id = pgm_m.group(1).upper() if pgm_m else ""
                grp_m = re.search(r"\bGROUP\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                grp = grp_m.group(1).upper() if grp_m else None
                if tx_id and pgm_id:
                    out.transactions.append(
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
                out.files.append(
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
                out.tdqueues.append(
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
                out.mapsets.append(ms_m.group(1).upper())
                continue

            # 5. PROGRAM
            pg_m = re.search(r"DEFINE\s+PROGRAM\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if pg_m:
                name = pg_m.group(1).upper()
                grp_m = re.search(r"\bGROUP\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                lang_m = re.search(r"\bLANGUAGE\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                tx_m = re.search(r"\bTRANSID\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                out.programs.append(
                    CicsProgramResource(
                        name=name,
                        group=grp_m.group(1).upper() if grp_m else None,
                        language=lang_m.group(1).upper() if lang_m else None,
                        transid=tx_m.group(1).upper() if tx_m else None,
                        source_file=str(file_path),
                    )
                )
                continue

            # 6. DB2ENTRY
            dbe_m = re.search(r"DEFINE\s+DB2ENTRY\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if dbe_m:
                name = dbe_m.group(1).upper()
                grp_m = re.search(r"\bGROUP\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                plan_m = re.search(r"\bPLAN\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                out.db2entries.append(
                    CicsDb2EntryResource(
                        name=name,
                        group=grp_m.group(1).upper() if grp_m else None,
                        plan=plan_m.group(1).upper() if plan_m else None,
                        source_file=str(file_path),
                    )
                )
                continue

            # 7. DB2TRAN
            dbt_m = re.search(r"DEFINE\s+DB2TRAN\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if dbt_m:
                name = dbt_m.group(1).upper()
                grp_m = re.search(r"\bGROUP\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                entry_m = re.search(r"\bENTRY\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                tx_m = re.search(r"\bTRANSID\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                out.db2trans.append(
                    CicsDb2TranResource(
                        name=name,
                        group=grp_m.group(1).upper() if grp_m else None,
                        entry=entry_m.group(1).upper() if entry_m else None,
                        transid=tx_m.group(1).upper() if tx_m else None,
                        source_file=str(file_path),
                    )
                )
                continue

            # 8. LIBRARY
            lib_m = re.search(r"DEFINE\s+LIBRARY\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
            if lib_m:
                name = lib_m.group(1).upper()
                grp_m = re.search(r"\bGROUP\s*\(\s*([A-Z0-9]+)\s*\)", stmt, re.IGNORECASE)
                dsn_m = re.search(r"\bDSNAME01\s*\(\s*([^\s\)]+)\s*\)", stmt, re.IGNORECASE)
                out.libraries.append(
                    CicsLibraryResource(
                        name=name,
                        group=grp_m.group(1).upper() if grp_m else None,
                        dsname01=dsn_m.group(1).upper() if dsn_m else None,
                        source_file=str(file_path),
                    )
                )
                continue

        return out
