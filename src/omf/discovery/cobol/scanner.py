"""Deterministic COBOL scanner for AIR model generation."""

import hashlib
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from omf.transform.format import split_source_lines
from omf.model.air import (
    CobolCall,
    CobolCopyReference,
    CobolFileSelect,
    CobolProgram,
    ConstructStatus,
    SourceSpan,
)


class CobolScanner:
    """Scans COBOL source files extracting structure, copybooks, calls, files, and embedded blocks."""

    @staticmethod
    def clean_fixed_lines(content: str) -> List[Tuple[int, str]]:
        """Returns list of (line_num_1_based, code_content_cols_8_to_72)."""
        result = []
        for line_num, line in enumerate(split_source_lines(content), start=1):
            if len(line) >= 7:
                ind = line[6]
                if ind in ("*", "/"):
                    continue  # comment line
                # Columns 8 to 72 (index 7 to 72)
                code = line[7:72].rstrip()
                result.append((line_num, code))
            else:
                result.append((line_num, line.rstrip()))
        return result

    @classmethod
    def scan_file(cls, file_path: str) -> Optional[CobolProgram]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_content = fp.read()
        except Exception:
            return None

        cleaned_lines = cls.clean_fixed_lines(raw_content)
        cleaned_text = "\n".join(code for _, code in cleaned_lines)

        # 1. Program ID
        prog_id_m = re.search(r"\bPROGRAM-ID\.\s*([\w\-]+)", cleaned_text, re.IGNORECASE)
        if not prog_id_m:
            return None
        program_id = prog_id_m.group(1).upper()

        # 2. File Selects
        files: List[CobolFileSelect] = []
        select_pat = re.compile(
            r"\bSELECT\s+([A-Z0-9\-]+)\s+ASSIGN\s+(?:TO\s+)?([A-Z0-9\-\x27\x22]+)"
            r"(?:\s+ORGANIZATION\s+(?:IS\s+)?([A-Z]+))?"
            r"(?:\s+ACCESS\s+(?:MODE\s+)?(?:IS\s+)?([A-Z]+))?"
            r"(?:\s+RECORD\s+KEY\s+(?:IS\s+)?([A-Z0-9\-]+))?"
            r"(?:\s+FILE\s+STATUS\s+(?:IS\s+)?([A-Z0-9\-]+))?",
            re.IGNORECASE | re.DOTALL,
        )
        for m in select_pat.finditer(cleaned_text):
            fname = m.group(1).upper()
            target = m.group(2).strip("'\"").upper()
            org = (m.group(3) or "SEQUENTIAL").upper()
            access = (m.group(4) or "SEQUENTIAL").upper()
            rkey = m.group(5).upper() if m.group(5) else None
            fstat = m.group(6).upper() if m.group(6) else None
            files.append(
                CobolFileSelect(
                    file_name=fname,
                    assign_target=target,
                    organization=org,
                    access_mode=access,
                    record_key=rkey,
                    file_status=fstat,
                )
            )

        # 3. Copybooks
        copies: List[CobolCopyReference] = []
        copy_pat = re.compile(
            r"\bCOPY\s+([A-Z0-9\-]+)(?:\s+REPLACING\s+(.*?))?\.",
            re.IGNORECASE | re.DOTALL,
        )
        for m in copy_pat.finditer(cleaned_text):
            cname = m.group(1).upper()
            if cname in ("OF", "IN"):
                continue
            rep_text = m.group(2) or ""
            rep_items = []
            if rep_text:
                rep_pat = re.compile(r"==([^=]+)==\s+BY\s+==([^=]+)==", re.DOTALL)
                for rm in rep_pat.finditer(rep_text):
                    rep_items.append({"pattern": rm.group(1).strip(), "replacement": rm.group(2).strip()})
            copies.append(CobolCopyReference(copybook_name=cname, replacing_items=rep_items))

        # 3b. Librarian includes (Panvalet ++INCLUDE / CA Librarian -INC) -> same as COPY.
        seen_copies = {c.copybook_name.upper() for c in copies}
        for m in re.finditer(r"(?im)^(?:.{6} |\s*)\+\+INCLUDE\s+([^\s.]+)", cleaned_text):
            cname = m.group(1).upper()
            if cname not in seen_copies:
                copies.append(CobolCopyReference(copybook_name=cname))
                seen_copies.add(cname)
        for m in re.finditer(r"(?im)^(?:-INC|.{6} [ ]*-INC)\s+([^\s.]+)", cleaned_text):
            cname = m.group(1).upper()
            if cname not in seen_copies:
                copies.append(CobolCopyReference(copybook_name=cname))
                seen_copies.add(cname)

        # 4. Calls
        calls: List[CobolCall] = []
        static_call_pat = re.compile(r"\bCALL\s+[\x27\x22]([^\x27\x22]+)[\x27\x22]", re.IGNORECASE)
        for m in static_call_pat.finditer(cleaned_text):
            target = m.group(1).strip().upper()
            calls.append(CobolCall(target_program=target, call_type="static"))

        dyn_call_pat = re.compile(r"\bCALL\s+([A-Z0-9\-]+)\s+(?:USING|END-CALL|\.)", re.IGNORECASE)
        for m in dyn_call_pat.finditer(cleaned_text):
            var_name = m.group(1).strip().upper()
            if var_name not in ("USING", "END-CALL", "CBLTDLI", "CEEDAYS"):
                calls.append(
                    CobolCall(
                        target_program=var_name,
                        call_type="dynamic",
                        is_variable=True,
                        variable_name=var_name,
                    )
                )

        # 5. CICS Commands
        has_cics = bool(re.search(r"EXEC\s+CICS", cleaned_text, re.IGNORECASE))
        cics_cmds: Set[str] = set()
        if has_cics:
            for m in re.finditer(r"EXEC\s+CICS\s+([A-Z0-9\-]+)(?:\s+([A-Z0-9\-]+))?", cleaned_text, re.IGNORECASE):
                w1 = m.group(1).upper()
                w2 = m.group(2).upper() if m.group(2) else ""
                cics_cmds.add(f"{w1} {w2}".strip())

        # 6. SQL Statements
        has_sql = bool(re.search(r"EXEC\s+SQL", cleaned_text, re.IGNORECASE))
        sql_stmts: Set[str] = set()
        if has_sql:
            for m in re.finditer(r"EXEC\s+SQL\s+([A-Z0-9\-]+)(?:\s+([A-Z0-9\-]+))?", cleaned_text, re.IGNORECASE):
                w1 = m.group(1).upper()
                w2 = m.group(2).upper() if m.group(2) else ""
                sql_stmts.add(f"{w1} {w2}".strip())

        # 7. DL/I Calls
        dli_calls: Set[str] = set()
        has_dli = bool(re.search(r"CBLTDLI|EXEC\s+DLI", cleaned_text, re.IGNORECASE))
        if has_dli:
            for m in re.finditer(r"EXEC\s+DLI\s+([A-Z0-9\-]+)", cleaned_text, re.IGNORECASE):
                dli_calls.add(m.group(1).upper())
            if "CBLTDLI" in cleaned_text.upper():
                dli_calls.add("CBLTDLI")

        # 8. MQ Calls
        mq_calls: Set[str] = set()
        for mq_fn in ("MQOPEN", "MQGET", "MQPUT", "MQCLOSE", "MQDISC", "MQCONN"):
            if re.search(rf"\bCALL\s+[\x27\x22]{mq_fn}[\x27\x22]", cleaned_text, re.IGNORECASE):
                mq_calls.add(mq_fn)
        has_mq = len(mq_calls) > 0

        return CobolProgram(
            program_id=program_id,
            source_file=file_path,
            is_cics=has_cics,
            is_sql=has_sql,
            is_dli=has_dli,
            is_mq=has_mq,
            calls=calls,
            copies=copies,
            files=files,
            cics_commands=sorted(list(cics_cmds)),
            sql_statements=sorted(list(sql_stmts)),
            dli_calls=sorted(list(dli_calls)),
            mq_calls=sorted(list(mq_calls)),
            status=ConstructStatus.DETECTED,
        )

