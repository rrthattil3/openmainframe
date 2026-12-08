"""Deterministic IMS DBD and PSB parser for AIR model generation."""

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from omf.model.air import ImsDatabase, ImsPsb, ImsSegment


class ImsParser:
    """Parses IMS DBD and PSB macro source files."""

    @classmethod
    def parse_dbd(cls, file_path: str) -> Optional[ImsDatabase]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_lines = fp.readlines()
        except Exception:
            return None

        # Assemble logical macro lines
        statements = cls._assemble_macros(raw_lines)

        dbd_name = os.path.splitext(os.path.basename(file_path))[0].upper()
        access_type = "HIDAM"
        segments: List[ImsSegment] = []
        current_segment: Optional[ImsSegment] = None
        sec_index = None
        saw_dbd = False

        for label, macro, params in statements:
            if macro == "DBD":
                saw_dbd = True
                name_m = re.search(r"\bNAME=([A-Z0-9#@\$]+)", params, re.IGNORECASE)
                if name_m:
                    dbd_name = name_m.group(1).upper()
                acc_m = re.search(r"\bACCESS=(?:\(([^\)]+)\)|([A-Z]+))", params, re.IGNORECASE)
                if acc_m:
                    raw_acc = (acc_m.group(1) or acc_m.group(2) or "").upper()
                    if "GSAM" in raw_acc:
                        access_type = "GSAM"
                    elif "INDEX" in raw_acc:
                        access_type = "INDEX"
                    else:
                        access_type = "HIDAM"

            elif macro == "SEGM":
                sname = (label or "").upper()
                if not sname:
                    name_m = re.search(r"\bNAME=([A-Z0-9#@\$]+)", params, re.IGNORECASE)
                    if name_m:
                        sname = name_m.group(1).upper()

                parent = None
                par_m = re.search(r"\bPARENT=(?:\(\(([^\)]+)\)\)|([A-Z0-9#@\$]+))", params, re.IGNORECASE)
                if par_m:
                    p = (par_m.group(1) or par_m.group(2) or "").strip().rstrip(",")
                    if p != "0":
                        parent = p.upper()

                bytes_len = 80
                bytes_m = re.search(r"\bBYTES=([0-9]+)", params, re.IGNORECASE)
                if bytes_m:
                    bytes_len = int(bytes_m.group(1))

                current_segment = ImsSegment(name=sname, parent_name=parent, bytes_length=bytes_len)
                segments.append(current_segment)

            elif macro == "FIELD" and current_segment is not None:
                fname = None
                fn_m = re.search(r"\bNAME=(?:\(\s*([A-Z0-9#@\$]+)|([A-Z0-9#@\$]+))", params, re.IGNORECASE)
                if fn_m:
                    fname = (fn_m.group(1) or fn_m.group(2) or "").upper()

                start = None
                st_m = re.search(r"\bSTART=([0-9]+)", params, re.IGNORECASE)
                if st_m:
                    start = int(st_m.group(1))

                flen = None
                fl_m = re.search(r"\bBYTES=([0-9]+)", params, re.IGNORECASE)
                if fl_m:
                    flen = int(fl_m.group(1))

                ftype = "C"
                ft_m = re.search(r"\bTYPE=([A-Z])", params, re.IGNORECASE)
                if ft_m:
                    ftype = ft_m.group(1).upper()

                if "SEQ" in params.upper():
                    current_segment.seq_field_name = fname
                    current_segment.seq_field_start = start
                    current_segment.seq_field_bytes = flen
                    current_segment.seq_field_type = ftype

            elif macro == "LCHILD":
                idx_m = re.search(r"\bNAME=\(\s*[A-Z0-9#@\$]+\s*,\s*([A-Z0-9#@\$]+)\s*\)", params, re.IGNORECASE)
                if idx_m:
                    sec_index = idx_m.group(1).upper()

        if not saw_dbd:
            return None
        return ImsDatabase(
            dbd_name=dbd_name,
            source_file=file_path,
            access_type=access_type,
            segments=segments,
            secondary_index_dbd=sec_index,
        )

    @classmethod
    def parse_psb(cls, file_path: str) -> Optional[ImsPsb]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_lines = fp.readlines()
        except Exception:
            return None

        statements = cls._assemble_macros(raw_lines)
        psb_name = os.path.splitext(os.path.basename(file_path))[0].upper()
        pcbs: List[Dict[str, str]] = []
        saw_psb = False

        for label, macro, params in statements:
            if macro == "PCB":
                saw_psb = True
                dbd_m = re.search(r"\bDBDNAME=([A-Z0-9#@\$]+)", params, re.IGNORECASE)
                dbd = dbd_m.group(1).upper() if dbd_m else ""
                opt_m = re.search(r"\bPROCOPT=([A-Z]+)", params, re.IGNORECASE)
                opt = opt_m.group(1).upper() if opt_m else "G"
                pcbs.append({"pcb_name": label or f"PCB{len(pcbs)+1}", "dbd_name": dbd, "procopt": opt})
            elif macro == "PSBGEN":
                saw_psb = True
                name_m = re.search(r"\bPSBNAME=([A-Z0-9#@\$]+)", params, re.IGNORECASE)
                if name_m:
                    psb_name = name_m.group(1).upper()

        if not saw_psb:
            return None
        return ImsPsb(psb_name=psb_name, source_file=file_path, pcbs=pcbs)

    @staticmethod
    def _assemble_macros(raw_lines: List[str]) -> List[Tuple[str, str, str]]:
        statements = []
        current_label = ""
        current_macro = ""
        current_params = ""

        for line in raw_lines:
            line_str = line.rstrip("\r\n")
            if not line_str or line_str.startswith("*"):
                continue

            # Check if continuation
            is_cont = False
            if len(line_str) >= 72 and line_str[71] in ("X", "C", "-"):
                is_cont = True
                line_body = line_str[:71].rstrip()
            elif line_str.rstrip().endswith("-"):
                is_cont = True
                line_body = line_str.rstrip()[:-1].rstrip()
            else:
                line_body = line_str.rstrip()

            m = re.match(r"^([A-Z0-9#@\$]+)?\s+([A-Z0-9#@\$]+)\b(.*)", line_body)
            if m and not (current_macro and line_str.startswith(" ")):
                if current_macro:
                    statements.append((current_label, current_macro, current_params))
                current_label = (m.group(1) or "").strip().upper()
                current_macro = m.group(2).strip().upper()
                current_params = m.group(3).strip()
            else:
                if current_macro:
                    current_params += " " + line_body.strip()

        if current_macro:
            statements.append((current_label, current_macro, current_params))

        return statements

