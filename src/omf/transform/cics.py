"""Deterministic CICS source translator replacing EXEC CICS with OMF native bridge calls."""

import re
from typing import Tuple

from omf.preproc.signature import clean_exec_statement


class CicsTranslator:
    """Translates EXEC CICS ... END-EXEC commands into standard portable CALL 'OMFCICS' calls."""

    INTERFACE_BLOCK = """      *----------------------------------------------------------------*
      *  OMF GENERATED CICS INTERFACE VARIABLES
      *----------------------------------------------------------------*
       01  OMF-CICS-VARS.
           05  OMF-CICS-CMD            PIC X(16) VALUE SPACES.
           05  OMF-CICS-ARG1           PIC X(16) VALUE SPACES.
           05  OMF-CICS-ARG2           PIC X(16) VALUE SPACES.
           05  OMF-CICS-DUMMY-BUF      PIC X(1)  VALUE SPACES.
           05  OMF-CICS-DUMMY-KEY      PIC X(1)  VALUE SPACES.
           05  OMF-CICS-LEN            PIC S9(8) COMP VALUE 0.
           05  OMF-CICS-FLAGS          PIC S9(8) COMP VALUE 0.
           05  OMF-CICS-RESP           PIC S9(8) COMP VALUE 0.
           05  OMF-CICS-RESP2          PIC S9(8) COMP VALUE 0."""

    @classmethod
    def _extract_paren_arg(cls, stmt: str, keyword: str):
        """Extracts argument inside KEYWORD(...), supporting balanced nested parentheses."""
        pattern = re.compile(rf"\b{keyword}\s*\(", re.IGNORECASE)
        m = pattern.search(stmt)
        if not m:
            return None
        i = m.end() - 1
        depth = 0
        start = i + 1
        in_quote = None
        while i < len(stmt):
            ch = stmt[i]
            if in_quote:
                if ch == in_quote:
                    in_quote = None
            else:
                if ch in ("'", '"'):
                    in_quote = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        return stmt[start:i].strip()
            i += 1
        return None

    # IBM CICS TS CVDA assignments used by DFHVALUE. These are translator
    # constants, not application data. Unknown names are left unchanged so
    # the compiler reports them instead of substituting a success value.
    DFHVALUE_MAP = {
        "UCTRAN": "353",
        "NOUCTRAN": "354",
        "TRANIDONLY": "1454",
        "NORMAL": "276",
        "ABEND": "35",
        "SECERROR": "688",
    }

    @classmethod
    def translate(cls, source_code: str) -> str:
        code, _reports = cls.translate_reported(source_code)
        return code

    @classmethod
    def translate_reported(cls, source_code: str):
        reports = []
        if "EXEC CICS" not in source_code.upper():
            return cls._replace_dfhvalue(source_code, reports), reports

        transformed = source_code

        # 1. Inject DFHEIBLK into LINKAGE SECTION
        commarea_def = "" if "DFHCOMMAREA" in transformed.upper() else "       01  DFHCOMMAREA PIC X(1).\n"
        link_match = re.search(r"(\bLINKAGE\s+SECTION\s*\.)", transformed, re.IGNORECASE)
        if link_match:
            nl_idx = transformed.find("\n", link_match.end())
            idx = nl_idx + 1 if nl_idx != -1 else link_match.end()
            transformed = transformed[:idx] + "       COPY DFHEIBLK.\n" + commarea_def + transformed[idx:]
        else:
            # If no linkage section, create one before PROCEDURE DIVISION
            proc_match = re.search(r"(\bPROCEDURE\s+DIVISION\b)", transformed, re.IGNORECASE)
            if proc_match:
                idx = proc_match.start()
                transformed = transformed[:idx] + "       LINKAGE SECTION.\n       COPY DFHEIBLK.\n" + commarea_def + transformed[idx:]

        # 2. Ensure PROCEDURE DIVISION has USING DFHEIBLK DFHCOMMAREA
        proc_div_m = re.search(r"\bPROCEDURE\s+DIVISION([^\.]*)\.", transformed, re.IGNORECASE)
        if proc_div_m:
            header_args = proc_div_m.group(1).upper()
            if "USING" not in header_args:
                transformed = re.sub(
                    r"(\bPROCEDURE\s+DIVISION\b)(\s*\.)",
                    r"\1 USING DFHEIBLK DFHCOMMAREA\2",
                    transformed,
                    count=1,
                    flags=re.IGNORECASE,
                )
            elif "DFHEIBLK" not in header_args:
                transformed = re.sub(
                    r"(\bPROCEDURE\s+DIVISION\s+USING\s+)",
                    r"\1DFHEIBLK ",
                    transformed,
                    count=1,
                    flags=re.IGNORECASE,
                )

        # 3. Inject interface block in WORKING-STORAGE SECTION
        ws_match = re.search(r"(\bWORKING-STORAGE\s+SECTION\s*\.)", transformed, re.IGNORECASE)
        if ws_match:
            nl_idx = transformed.find("\n", ws_match.end())
            idx = nl_idx + 1 if nl_idx != -1 else ws_match.end()
            transformed = transformed[:idx] + cls.INTERFACE_BLOCK + "\n" + transformed[idx:]

        # 4. Replace each EXEC CICS ... END-EXEC block.
        # Match on a copy with literals and comments blanked so a string such as
        # DISPLAY 'EXEC CICS ...' cannot consume a later END-EXEC.
        transformed, cics_reports = cls._replace_exec_cics_blocks(transformed)
        reports.extend(cics_reports)

        # 5. Replace DFHRESP(identifier) with numeric value
        dfhresp_map = {
            "NORMAL": "0",
            "ERROR": "1",
            "RDATT": "2",
            "WRBRK": "3",
            "EOF": "4",
            "EODS": "5",
            "EOC": "6",
            "INVMPSZ": "7",
            "IGREQID": "8",
            "FILENOTFOUND": "12",
            "NOTFND": "13",
            "DUPREC": "14",
            "DUPKEY": "15",
            "INVREQ": "16",
            "IOERR": "17",
            "NOSPACE": "18",
            "NOTOPEN": "19",
            "ENDFILE": "20",
            "ILLOGIC": "21",
            "LENGERR": "22",
            "QZERO": "23",
            "SIGNAL": "24",
            "ITEMERR": "26",
            "PGMIDERR": "27",
            "TERMIDERR": "28",
            "SYSIDERR": "53",
            "MAPFAIL": "36",
            "NOTAUTH": "70",
        }

        def replace_dfhresp(m):
            val = m.group(1).upper()
            return dfhresp_map.get(val, "0")

        transformed = re.sub(r"\bDFHRESP\s*\(\s*([A-Z0-9]+)\s*\)", replace_dfhresp, transformed, flags=re.IGNORECASE)
        return cls._replace_dfhvalue(transformed, reports), reports

    @classmethod
    def _replace_dfhvalue(cls, source: str, reports: list) -> str:
        def replace_dfhvalue(m):
            val = m.group(1).upper()
            mapped = cls.DFHVALUE_MAP.get(val)
            if mapped is None:
                reports.append({
                    "status": "unsupported",
                    "statement": m.group(0),
                    "reason": f"DFHVALUE({val}) is not in the declared CVDA subset and was left unchanged.",
                })
                return m.group(0)
            return mapped

        return re.sub(
            r"\bDFHVALUE\s*\(\s*([A-Z0-9\-]+)\s*\)",
            replace_dfhvalue,
            source,
            flags=re.IGNORECASE,
        )

    @classmethod
    def _mask_literals_and_comments(cls, source: str) -> str:
        """Blank string literals and comments without changing offsets."""
        chars = list(source)
        n = len(chars)
        i = 0
        line_col = 1
        while i < n:
            ch = chars[i]
            if ch == "\n":
                i += 1
                line_col = 1
                continue
            if line_col == 7 and ch in ("*", "/"):
                while i < n and chars[i] != "\n":
                    chars[i] = " "
                    i += 1
                    line_col += 1
                continue
            if cls._starts_cobol_literal(chars, i):
                quote = ch
                chars[i] = " "
                i += 1
                line_col += 1
                while i < n:
                    c = chars[i]
                    if c == "\n":
                        i += 1
                        line_col = 1
                        continue
                    chars[i] = " "
                    if c == quote:
                        if i + 1 < n and chars[i + 1] == quote:
                            chars[i + 1] = " "
                            i += 2
                            line_col += 2
                            continue
                        i += 1
                        line_col += 1
                        break
                    i += 1
                    line_col += 1
                continue
            if ch == "*" and i + 1 < n and chars[i + 1] == ">":
                while i < n and chars[i] != "\n":
                    chars[i] = " "
                    i += 1
                    line_col += 1
                continue
            i += 1
            line_col += 1
        return "".join(chars)

    @staticmethod
    def _starts_cobol_literal(chars, i: int) -> bool:
        """True when a quote starts a literal, not an apostrophe in a name like O'Grady."""
        ch = chars[i]
        if ch not in ("'", '"'):
            return False
        prev = chars[i - 1] if i > 0 else ""
        nxt = chars[i + 1] if i + 1 < len(chars) else ""
        if prev.isalnum() and nxt.isalnum():
            j = i - 1
            prefix = ""
            while j >= 0 and chars[j].isalnum() and len(prefix) < 2:
                prefix = chars[j] + prefix
                j -= 1
            if prefix.upper() not in {"X", "N", "G", "NX", "GX"}:
                return False
        return True

    @staticmethod
    def _reindent_generated(translated: str, base_indent: str) -> str:
        """Reindent generated COBOL to a safe base indent while preserving relative structure.

        Generated code is emitted in Area B (default 11 spaces). When the original EXEC
        appears at deep indentation, preserving source indent can push lines past fixed-format
        col 72 and GnuCOBOL will ignore the truncated tail. We cap/rebase indentation to keep
        generated lines fixed-format-safe.
        """
        lines = translated.splitlines()
        if not lines:
            return translated
        # Strip common leading whitespace from generated block.
        min_ws = None
        for line in lines:
            if not line.strip():
                continue
            ws = len(line) - len(line.lstrip(" "))
            min_ws = ws if min_ws is None else min(min_ws, ws)
        min_ws = 0 if min_ws is None else min_ws
        dedented = []
        for line in lines:
            if not line.strip():
                dedented.append("")
            else:
                dedented.append(line[min_ws:] if len(line) >= min_ws else line.lstrip(" "))
        # Cap base indent to Area B (col 12, 11 spaces). Generated procedural code belongs in B.
        safe_base = base_indent if len(base_indent) <= 11 else " " * 11
        return "\n".join((safe_base + line) if line else line for line in dedented)

    @classmethod
    def _replace_exec_cics_blocks(cls, source: str):
        """Replace real EXEC CICS blocks. Literals and comments are not commands."""
        reports = []
        masked = cls._mask_literals_and_comments(source)
        block_pat = re.compile(r"EXEC\s+CICS\s+.*?\s+END-EXEC\.?", re.IGNORECASE | re.DOTALL)
        pieces = []
        last = 0
        for match in block_pat.finditer(masked):
            original = source[match.start():match.end()]
            inner = re.match(
                r"EXEC\s+CICS\s+(.*?)\s+END-EXEC(\.)?",
                original,
                re.IGNORECASE | re.DOTALL,
            )
            if not inner:
                continue
            stmt = clean_exec_statement(inner.group(1))
            ends_with_dot = bool(inner.group(2)) or original.rstrip().endswith(".")
            dot = "." if ends_with_dot else ""
            translated = cls._translate_command(stmt)
            verb = (stmt.split() or ["EXEC CICS"])[0].upper()
            if verb in ("HANDLE", "IGNORE"):
                reports.append({
                    "status": "not-run",
                    "statement": " ".join(stmt.split())[:240],
                    "reason": f"EXEC CICS {verb} does not install a handler and was not run.",
                })
            elif "UNSUPPORTED" in translated:
                reports.append({
                    "status": "unsupported",
                    "statement": " ".join(stmt.split())[:240],
                    "reason": f"EXEC CICS {verb} is outside the supported command subset; RESP set to INVREQ (16).",
                })
                translated = cls._append_resp_moves(stmt, translated)
            else:
                translated = cls._append_resp_moves(stmt, translated)

            # Reindent generated block relative to the EXEC line, but cap to Area B so
            # deep source indentation cannot push fixed-format code past col 72.
            line_start = source.rfind("\n", 0, match.start()) + 1
            line_prefix = source[line_start:match.start()]
            if line_prefix.strip() == "":
                base_indent = line_prefix
                prefix = source[last:line_start]
            else:
                # EXEC is not alone on the line; keep prefix and emit at Area B.
                base_indent = " " * 11
                prefix = source[last:match.start()]
                if prefix and not prefix.endswith("\n"):
                    prefix += "\n"
            translated = cls._reindent_generated(translated, base_indent)

            if translated.rstrip().endswith("GOBACK"):
                if dot:
                    goback_indent = " " * 11
                    for line in reversed(translated.splitlines()):
                        if line.strip():
                            goback_indent = line[: len(line) - len(line.lstrip(" "))]
                            break
                    translated = translated.rstrip()[:-6].rstrip() + f"\n{goback_indent}GOBACK."
                pieces.append(prefix)
                pieces.append(translated)
                last = match.end()
                continue
            pieces.append(prefix)
            pieces.append(translated + dot)
            last = match.end()
        pieces.append(source[last:])
        return "".join(pieces), reports

    @classmethod
    def _arg_value(cls, raw: str) -> str:
        """Returns a COBOL literal or data-name for an EXEC CICS argument token."""
        token = (raw or "").strip()
        if not token:
            return 'SPACES'
        if (token.startswith("'") and token.endswith("'")) or (token.startswith('"') and token.endswith('"')):
            inner = token[1:-1].replace('"', '""')
            return f'"{inner}"'
        return token.upper()

    @classmethod
    def _append_resp_moves(cls, stmt: str, translated: str) -> str:
        if not translated or translated.strip() == "CONTINUE":
            return translated
        # Avoid duplicating if translator/generated logic already moves them
        resp_target = cls._extract_paren_arg(stmt, "RESP")
        resp2_target = cls._extract_paren_arg(stmt, "RESP2")
        out = translated.rstrip()
        if resp_target:
            out += f"\n           MOVE OMF-CICS-RESP TO {resp_target.strip().upper()}"
        if resp2_target:
            out += f"\n           MOVE OMF-CICS-RESP2 TO {resp2_target.strip().upper()}"
        return out

    @classmethod
    def _not_run_diagnostic(cls, stmt: str, verb: str) -> str:
        """Compilable not-run marker. Does not install a handler or emit CONTINUE."""
        resp = cls._extract_paren_arg(stmt, "RESP")
        resp2 = cls._extract_paren_arg(stmt, "RESP2")
        lines = [f'           MOVE "{verb[:16]}" TO OMF-CICS-CMD']
        if resp:
            lines.append(f"           MOVE 16 TO {resp.strip().upper()}")
        if resp2:
            lines.append(f"           MOVE 16 TO {resp2.strip().upper()}")
        if not resp and not resp2:
            lines.append("           MOVE SPACES TO OMF-CICS-ARG2")
        return "\n".join(lines)

    @classmethod
    def _translate_command(cls, stmt: str) -> str:
        tokens = stmt.split()
        if not tokens:
            return "           CONTINUE"

        verb = tokens[0].upper()
        norm_stmt = " ".join(tokens).upper()

        if verb in ("HANDLE", "IGNORE"):
            return cls._not_run_diagnostic(stmt, verb)

        # SEND TEXT
        if "SEND" in norm_stmt and "TEXT" in norm_stmt:
            raw_from = cls._extract_paren_arg(stmt, "FROM")
            raw_len = cls._extract_paren_arg(stmt, "LENGTH")
            buf = raw_from.strip().upper() if raw_from else "OMF-CICS-DUMMY-BUF"
            if raw_len:
                len_move = f"MOVE {raw_len.strip().upper()} TO OMF-CICS-LEN"
            else:
                len_move = f"MOVE LENGTH OF {buf} TO OMF-CICS-LEN"

            return f"""           MOVE "SEND_TEXT" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           {len_move}
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {buf}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # SEND MAP
        if "SEND" in norm_stmt and "MAP" in norm_stmt:
            raw_map = cls._extract_paren_arg(stmt, "MAP")
            raw_set = cls._extract_paren_arg(stmt, "MAPSET")
            raw_from = cls._extract_paren_arg(stmt, "FROM")

            map_name_arg = cls._arg_value(raw_map) if raw_map else '"MAP"'
            mapset_name_arg = cls._arg_value(raw_set) if raw_set else '"MAPSET"'
            maponly = re.search(r"\bMAPONLY\b", norm_stmt) is not None
            if raw_from:
                buf = raw_from.strip().upper()
            elif maponly or not raw_map:
                # MAPONLY sends the physical map and has no symbolic area.
                # Do not invent map-name + O; that name is not in the symbolic copybook
                # when MAP() carries the mapset name rather than the map name.
                buf = "OMF-CICS-DUMMY-BUF"
            else:
                raw_map_name = raw_map.strip().strip("'\"")
                buf = f"{raw_map_name.upper()}O"

            return f"""           MOVE "SEND_MAP" TO OMF-CICS-CMD
           MOVE {map_name_arg} TO OMF-CICS-ARG1
           MOVE {mapset_name_arg} TO OMF-CICS-ARG2
           MOVE LENGTH OF {buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {buf}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # RECEIVE MAP
        if "RECEIVE" in norm_stmt and "MAP" in norm_stmt:
            raw_map = cls._extract_paren_arg(stmt, "MAP")
            raw_set = cls._extract_paren_arg(stmt, "MAPSET")
            raw_into = cls._extract_paren_arg(stmt, "INTO")

            map_name_arg = cls._arg_value(raw_map) if raw_map else '"MAP"'
            mapset_name_arg = cls._arg_value(raw_set) if raw_set else '"MAPSET"'
            if raw_into:
                buf = raw_into.strip().upper()
            elif raw_map:
                raw_map_name = raw_map.strip().strip("'\"")
                buf = f"{raw_map_name.upper()}I"
            else:
                buf = "OMF-CICS-DUMMY-BUF"

            return f"""           MOVE "RECEIVE_MAP" TO OMF-CICS-CMD
           MOVE {map_name_arg} TO OMF-CICS-ARG1
           MOVE {mapset_name_arg} TO OMF-CICS-ARG2
           MOVE LENGTH OF {buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {buf}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # READ DATASET/FILE
        if "READ" in verb and "READNEXT" not in verb and "READPREV" not in verb and ("DATASET" in norm_stmt or "FILE" in norm_stmt):
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_into = cls._extract_paren_arg(stmt, "INTO")
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")

            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            into_buf = raw_into.strip().upper() if raw_into else "OMF-CICS-DUMMY-BUF"
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"

            return f"""           MOVE "READ" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {into_buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {into_buf}
               BY REFERENCE {rid}
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # WRITE DATASET/FILE
        if "WRITE" in verb and ("DATASET" in norm_stmt or "FILE" in norm_stmt):
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_from = cls._extract_paren_arg(stmt, "FROM")
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")

            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            from_buf = raw_from.strip().upper() if raw_from else "OMF-CICS-DUMMY-BUF"
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"

            return f"""           MOVE "WRITE" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {from_buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {from_buf}
               BY REFERENCE {rid}
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # REWRITE DATASET/FILE
        if "REWRITE" in verb:
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_from = cls._extract_paren_arg(stmt, "FROM")
            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            from_buf = raw_from.strip().upper() if raw_from else "OMF-CICS-DUMMY-BUF"

            return f"""           MOVE "REWRITE" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {from_buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {from_buf}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # STARTBR
        if "STARTBR" in norm_stmt:
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")
            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"

            return f"""           MOVE "STARTBR" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE OMF-CICS-DUMMY-BUF
               BY REFERENCE {rid}
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # READNEXT
        if "READNEXT" in norm_stmt:
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_into = cls._extract_paren_arg(stmt, "INTO")
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")

            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            into_buf = raw_into.strip().upper() if raw_into else "OMF-CICS-DUMMY-BUF"
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"

            return f"""           MOVE "READNEXT" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {into_buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {into_buf}
               BY REFERENCE {rid}
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # READPREV
        if "READPREV" in norm_stmt:
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_into = cls._extract_paren_arg(stmt, "INTO")
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")

            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            into_buf = raw_into.strip().upper() if raw_into else "OMF-CICS-DUMMY-BUF"
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"

            return f"""           MOVE "READPREV" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {into_buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {into_buf}
               BY REFERENCE {rid}
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # ENDBR
        if "ENDBR" in norm_stmt:
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            return f"""           MOVE "ENDBR" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE OMF-CICS-DUMMY-BUF
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # WRITEQ TD
        if "WRITEQ" in norm_stmt and "TD" in norm_stmt:
            raw_q = cls._extract_paren_arg(stmt, "QUEUE")
            raw_from = cls._extract_paren_arg(stmt, "FROM")
            qname_arg = cls._arg_value(raw_q) if raw_q else '"JOBS"'
            buf = raw_from.strip().upper() if raw_from else "OMF-CICS-DUMMY-BUF"

            return f"""           MOVE "WRITEQ_TD" TO OMF-CICS-CMD
           MOVE {qname_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {buf}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # RETURN TRANSID
        if "RETURN" in verb:
            raw_tx = cls._extract_paren_arg(stmt, "TRANSID")
            raw_comm = cls._extract_paren_arg(stmt, "COMMAREA")
            tx_arg = cls._arg_value(raw_tx) if raw_tx else 'SPACES'
            comm = raw_comm.strip().upper() if raw_comm else "OMF-CICS-DUMMY-BUF"

            return f"""           MOVE "RETURN" TO OMF-CICS-CMD
           MOVE {tx_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {comm} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {comm}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2
           GOBACK"""

        # LINK PROGRAM: host validates the module; caller resumes with COMMAREA.
        if verb == "LINK":
            raw_pgm = cls._extract_paren_arg(stmt, "PROGRAM")
            raw_comm = cls._extract_paren_arg(stmt, "COMMAREA")
            pgm_arg = cls._arg_value(raw_pgm) if raw_pgm else "SPACES"
            comm = raw_comm.strip().upper() if raw_comm else "OMF-CICS-DUMMY-BUF"
            return f"""           MOVE "LINK" TO OMF-CICS-CMD
           MOVE {pgm_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {comm} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {comm}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2
           IF OMF-CICS-RESP = 0
              CALL OMF-CICS-ARG1 USING DFHEIBLK {comm}
              MOVE "LINKEND" TO OMF-CICS-CMD
              CALL 'OMFCICS' USING
                  BY REFERENCE OMF-CICS-CMD
                  BY REFERENCE OMF-CICS-ARG1
                  BY REFERENCE OMF-CICS-ARG2
                  BY REFERENCE {comm}
                  BY REFERENCE OMF-CICS-DUMMY-KEY
                  BY REFERENCE OMF-CICS-LEN
                  BY REFERENCE OMF-CICS-FLAGS
                  BY REFERENCE OMF-CICS-RESP
                  BY REFERENCE OMF-CICS-RESP2
           END-IF"""

        # PUT / GET CONTAINER: named session byte buckets.
        if verb in ("PUT", "GET") and "CONTAINER" in norm_stmt:
            raw_name = cls._extract_paren_arg(stmt, "CONTAINER")
            raw_channel = cls._extract_paren_arg(stmt, "CHANNEL")
            raw_buf = cls._extract_paren_arg(stmt, "FROM") or cls._extract_paren_arg(stmt, "INTO")
            name_arg = cls._arg_value(raw_name) if raw_name else "SPACES"
            channel_arg = cls._arg_value(raw_channel) if raw_channel else "SPACES"
            buf = raw_buf.strip().upper() if raw_buf else "OMF-CICS-DUMMY-BUF"
            cmd = "PUT_CONTAINER" if verb == "PUT" else "GET_CONTAINER"
            return f"""           MOVE "{cmd}" TO OMF-CICS-CMD
           MOVE {name_arg} TO OMF-CICS-ARG1
           MOVE {channel_arg} TO OMF-CICS-ARG2
           MOVE LENGTH OF {buf} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {buf}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # XCTL PROGRAM
        if "XCTL" in verb:
            raw_pgm = cls._extract_paren_arg(stmt, "PROGRAM")
            raw_comm = cls._extract_paren_arg(stmt, "COMMAREA")
            pgm_arg = cls._arg_value(raw_pgm) if raw_pgm else 'SPACES'
            comm = raw_comm.strip().upper() if raw_comm else "OMF-CICS-DUMMY-BUF"

            return f"""           MOVE "XCTL" TO OMF-CICS-CMD
           MOVE {pgm_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {comm} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {comm}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2
           GOBACK"""

        # SYNCPOINT
        if "SYNCPOINT" in norm_stmt:
            return f"""           MOVE "SYNCPOINT" TO OMF-CICS-CMD
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE OMF-CICS-DUMMY-BUF
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # ASKTIME / FORMATTIME
        if "ASKTIME" in norm_stmt or "FORMATTIME" in norm_stmt:
            return f"""           MOVE "ASKTIME" TO OMF-CICS-CMD
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE OMF-CICS-DUMMY-BUF
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

        # Unsupported command: compilable, but not a success stub.
        # INVREQ (16) is a non-success RESP so callers do not observe fabricated NORMAL.
        # Do not emit a comment here: the replacement is spliced at the EXEC token,
        # so a '*' would land in area B and fail to compile.
        return """
           MOVE "UNSUPPORTED" TO OMF-CICS-CMD
           MOVE 16 TO OMF-CICS-RESP
           MOVE 16 TO EIBRESP
           MOVE 0 TO OMF-CICS-RESP2
           MOVE 0 TO EIBRESP2"""
