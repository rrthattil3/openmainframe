"""Deterministic DL/I source translator for EXEC DLI commands."""

import re

from omf.preproc.signature import clean_exec_statement


class DliTranslator:
    """Translates EXEC DLI ... END-EXEC into standard portable calls and injects DIB."""

    DIB_BLOCK = """
      *----------------------------------------------------------------*
      *  OMF GENERATED DL/I INTERFACE BLOCK (DIB)
      *----------------------------------------------------------------*
       01  DIB.
           05  DIBSTAT         PIC X(2) VALUE "  ".
           05  DIBSEGM         PIC X(8) VALUE SPACES.
           05  DIBSEGLD        PIC S9(4) COMP VALUE ZERO.
           05  DIBKFBN         PIC S9(4) COMP VALUE ZERO.
           05  DIBDBDN         PIC X(8) VALUE SPACES.
       01  OMF-DLI-VARS.
           05  OMF-DLI-FUNC    PIC X(4) VALUE SPACES.
           05  OMF-DLI-PCB     PIC S9(4) COMP VALUE 1.
           05  OMF-DLI-SEG     PIC X(8) VALUE SPACES.
           05  OMF-DLI-KEY     PIC X(256) VALUE SPACES.
    """

    @classmethod
    def translate(cls, source_code: str) -> str:
        code, _reports = cls.translate_reported(source_code)
        return code

    @classmethod
    def translate_reported(cls, source_code: str, fragment: bool = False):
        reports = []
        if "EXEC DLI" not in source_code.upper():
            return source_code, reports

        transformed = source_code

        # 1. Inject DIB in WORKING-STORAGE SECTION (programs only, not copybook fragments).
        if not fragment:
            ws_match = re.search(r"(\bWORKING-STORAGE\s+SECTION\s*\.)", transformed, re.IGNORECASE)
            if ws_match:
                idx = ws_match.end()
                transformed = transformed[:idx] + "\n" + cls.DIB_BLOCK + "\n" + transformed[idx:]

        # 2. Translate EXEC DLI ... END-EXEC statements
        block_pat = re.compile(r"EXEC\s+DLI\s+(.*?)\s+END-EXEC\.?", re.IGNORECASE | re.DOTALL)

        def replace_dli(match):
            stmt = clean_exec_statement(match.group(1))
            ends_with_dot = match.group(0).rstrip().endswith(".")
            dot = "." if ends_with_dot else ""
            translated, status, reason = cls._translate_command(stmt)
            reports.append(
                {
                    "status": status,
                    "statement": " ".join(stmt.split())[:240],
                    "reason": reason,
                }
            )
            return translated + dot

        return block_pat.sub(replace_dli, transformed), reports

    @classmethod
    def _translate_command(cls, stmt: str):
        tokens = stmt.split()
        if not tokens:
            return "           MOVE 'II' TO DIBSTAT", "unsupported", "Empty EXEC DLI statement."

        verb = tokens[0].upper()
        aliases = {
            "SCHEDULE": "SCHD",
            "TERMINATE": "TERM",
            "CHKPT": "CHKP",
            # Hold-form gets: map to GU/GN/GNP (hold is optional for verification)
            "GHU": "GU",
            "GHN": "GN",
            "GHNP": "GNP",
        }
        norm = aliases.get(verb, verb[:4] if len(verb) > 4 else verb)
        known = {"SCHD", "TERM", "CHKP", "GU", "GN", "GNP", "ISRT", "REPL", "DLET"}
        if norm not in known and verb not in known:
            return (
                "           MOVE 'II' TO DIBSTAT",
                "unsupported",
                f"EXEC DLI {verb} is outside the supported subset; DIBSTAT set to II.",
            )
        verb = norm if norm in known else verb

        seg_m = re.search(r"\bSEGMENT\s*\(\s*([^\s\)]+)\s*\)", stmt, re.IGNORECASE)
        into_m = re.search(r"\b(?:INTO|FROM)\s*\(\s*([^\s\)]+)\s*\)", stmt, re.IGNORECASE)
        pcb_m = re.search(r"\bPCB\s*\(\s*([0-9]+|[^\s\)]+)\s*\)", stmt, re.IGNORECASE)
        # WHERE(field=hostvar) or WHERE(field = 'lit')
        where_m = re.search(
            r"\bWHERE\s*\(\s*([A-Z0-9_\-]+)\s*=\s*([^\s\)]+)\s*\)",
            stmt,
            re.IGNORECASE,
        )
        # PSB(name) on SCHEDULE
        psb_m = re.search(r"\bPSB\s*\(\s*([^\s\)]+)\s*\)", stmt, re.IGNORECASE)

        seg_name = seg_m.group(1).strip().upper() if seg_m else ""
        if seg_name.startswith("'") or seg_name.startswith('"'):
            seg_literal = seg_name.strip("'\"")
            seg_move = f'MOVE "{seg_literal}" TO OMF-DLI-SEG'
        elif seg_name:
            # Plain SEGMENT(NAME) is a DL/I segment literal, not a COBOL variable.
            seg_move = f'MOVE "{seg_name}" TO OMF-DLI-SEG'
        else:
            seg_move = "MOVE SPACES TO OMF-DLI-SEG"
        buf_name = into_m.group(1).strip().upper() if into_m else "OMF-DLI-FUNC"

        pcb_moves = ["MOVE 1 TO OMF-DLI-PCB"]
        if pcb_m:
            pcb_tok = pcb_m.group(1).strip()
            if pcb_tok.isdigit():
                pcb_moves = [f"MOVE {int(pcb_tok)} TO OMF-DLI-PCB"]
            else:
                pcb_moves = [f"MOVE {pcb_tok.upper()} TO OMF-DLI-PCB"]

        key_moves = ["MOVE SPACES TO OMF-DLI-KEY"]
        if where_m:
            rhs = where_m.group(2).strip()
            if (rhs.startswith("'") and rhs.endswith("'")) or (rhs.startswith('"') and rhs.endswith('"')):
                lit = rhs.strip("'\"")
                key_moves = [f'MOVE "{lit}" TO OMF-DLI-KEY']
            else:
                key_moves = [f"MOVE {rhs.upper()} TO OMF-DLI-KEY"]
        elif verb == "SCHD" and psb_m:
            # Stash PSB name in key field for host scheduling / diagnostics
            psb_tok = psb_m.group(1).strip().upper().strip("'\"")
            key_moves = [f'MOVE "{psb_tok}" TO OMF-DLI-KEY']

        # Runtime sets DIBSTAT. Do not fabricate success before the call.
        # Protocol via OMFDLI: func, seg, buf, status, pcb, key
        emission_lines = [
            f"           MOVE '{verb}' TO OMF-DLI-FUNC",
            f"           {seg_move}",
        ]
        for line in pcb_moves + key_moves:
            emission_lines.append(f"           {line}")
        emission_lines.extend(
            [
                f"           CALL 'OMFDLI' USING BY REFERENCE OMF-DLI-FUNC",
                f"               BY REFERENCE OMF-DLI-SEG",
                f"               BY REFERENCE {buf_name}",
                f"               BY REFERENCE DIBSTAT",
                f"               BY REFERENCE OMF-DLI-PCB",
                f"               BY REFERENCE OMF-DLI-KEY",
            ]
        )
        return "\n".join(emission_lines), "supported", f"{verb} dispatched to OMF DL/I runtime."
