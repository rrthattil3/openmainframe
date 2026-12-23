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
           05  OMF-CICS-DUMMY-KEY      PIC X(256) VALUE SPACES.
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
    def _apply_dfhresp(cls, source: str) -> str:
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
            # Async API: no completed child available (NOSUSPEND).
            "NOTFINISHED": "123",
        }

        def replace_dfhresp(m):
            val = m.group(1).upper()
            return dfhresp_map.get(val, "0")

        return re.sub(
            r"\bDFHRESP\s*\(\s*([A-Z0-9]+)\s*\)",
            replace_dfhresp,
            source or "",
            flags=re.IGNORECASE,
        )

    @classmethod
    def translate_reported(cls, source_code: str):
        reports = []
        if "EXEC CICS" not in source_code.upper():
            transformed = cls._apply_dfhresp(source_code)
            return cls._replace_dfhvalue(transformed, reports), reports

        transformed = source_code

        # 1. Inject DFHEIBLK into LINKAGE SECTION
        commarea_def = "" if "DFHCOMMAREA" in transformed.upper() else "       01  DFHCOMMAREA PIC X(1).\n"
        link_match = re.search(r"(\bLINKAGE\s+SECTION\s*\.)", transformed, re.IGNORECASE)
        if link_match:
            nl_idx = transformed.find("\n", link_match.end())
            idx = nl_idx + 1 if nl_idx != -1 else link_match.end()
            transformed = transformed[:idx] + "       COPY DFHEIBLK.\n" + commarea_def + transformed[idx:]
        else:
            # If no linkage section, create one before PROCEDURE DIVISION (line-safe).
            proc_match = re.search(r"(?m)^[ ]{0,6} {1,4}PROCEDURE\s+DIVISION\b", transformed, re.IGNORECASE)
            if not proc_match:
                proc_match = re.search(r"\bPROCEDURE\s+DIVISION\b", transformed, re.IGNORECASE)
            if proc_match:
                line_start = transformed.rfind("\n", 0, proc_match.start()) + 1
                insert = "       LINKAGE SECTION.\n       COPY DFHEIBLK.\n" + commarea_def
                transformed = transformed[:line_start] + insert + transformed[line_start:]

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
        transformed = cls._apply_dfhresp(transformed)
        return cls._replace_dfhvalue(transformed, reports), reports

    @classmethod
    def _scan_handle_handlers(cls, source: str):
        cond = {}
        abend = set()
        text = cls._mask_literals_and_comments(source)
        for m in re.finditer(r"EXEC\s+CICS\s+(.*?)\s+END-EXEC\.?", text, re.IGNORECASE | re.DOTALL):
            stmt = clean_exec_statement(m.group(1))
            up = stmt.upper()
            if not up.startswith("HANDLE "):
                continue
            if "ABEND" in up:
                m_lab = re.search(r"\bLABEL\s*\(\s*([A-Z0-9\-]+)\s*\)", stmt, re.IGNORECASE)
                if m_lab:
                    abend.add(m_lab.group(1).upper())
            if "CONDITION" in up:
                for cm in re.finditer(r"\b([A-Z0-9]+)\s*\(\s*([A-Z0-9\-]+)\s*\)", stmt, re.IGNORECASE):
                    cname = cm.group(1).upper()
                    if cname in ("CONDITION", "HANDLE", "LABEL"):
                        continue
                    cond.setdefault(cname, set()).add(cm.group(2).upper())
        return cond, abend

    @classmethod
    def _build_handle_dispatch(cls, handler_conds, abend_labels, cond_handlers):
        # Map CICS condition names to EIBRESP values (subset used by DFHRESP map).
        resp_map = {
            "NORMAL": 0, "ERROR": 1, "RDATT": 2, "WRBRK": 3, "EOF": 4, "EODS": 5, "EOC": 6,
            "FILENOTFOUND": 12, "NOTFND": 13, "DUPREC": 14, "DUPKEY": 15, "INVREQ": 16,
            "IOERR": 17, "NOSPACE": 18, "NOTOPEN": 19, "ENDFILE": 20, "ILLOGIC": 21,
            "LENGERR": 22, "QZERO": 23, "ITEMERR": 26, "PGMIDERR": 27, "TRANSIDERR": 28,
            "ENDDATA": 29, "MAPFAIL": 36, "QIDERR": 44, "ENQBUSY": 55, "SYSIDERR": 53,
            "NOTAUTH": 70, "TERMIDERR": 11, "ROLLEDBACK": 82, "DISABLED": 84,
            "NOTFINISHED": 123,
        }
        lines = ["       OMF-HANDLE-DISPATCH."]
        for cname in handler_conds:
            if cname.upper() == "ERROR":
                # ERROR is generic; check non-zero/non-normal except where explicit handlers exist.
                continue
            resp = resp_map.get(cname.upper())
            if resp is None:
                continue
            labels = sorted(cond_handlers.get(cname, []))
            if not labels:
                continue
            lines.append(f"           IF OMF-HND-{cname[:20]} NOT = SPACES AND OMF-CICS-RESP = {resp}")
            lines.append(f"               EVALUATE OMF-HND-{cname[:20]}")
            for lab in labels:
                lines.append(f"                   WHEN '{lab[:30]}' GO TO {lab}")
            lines.append("                   WHEN OTHER CONTINUE")
            lines.append("               END-EVALUATE")
            lines.append("           END-IF.")
        # Handle generic ERROR last.
        if "ERROR" in [c.upper() for c in handler_conds]:
            labels = sorted(cond_handlers.get("ERROR", cond_handlers.get("error", [])))
            if labels:
                lines.append("           IF OMF-HND-ERROR NOT = SPACES AND OMF-CICS-RESP NOT = 0")
                lines.append("               EVALUATE OMF-HND-ERROR")
                for lab in labels:
                    lines.append(f"                   WHEN '{lab[:30]}' GO TO {lab}")
                lines.append("                   WHEN OTHER CONTINUE")
                lines.append("               END-EVALUATE")
                lines.append("           END-IF.")
        # ABEND handlers require ABEND signal plumbing; registration is stored in OMF-HND-ABEND.
        # No automatic RESP-based GO TO is emitted for ABEND (would be unsafe).
        lines.append("           EXIT.")
        return "\n".join(lines)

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
                        # Fixed-format continuation: a '-' in column 7 means the literal
                        # continues; the next quote is a continuation marker, not a close.
                        j = i + 1
                        next_col = 1
                        saw_cont = False
                        while j < n and chars[j] != "\n":
                            if next_col == 7 and chars[j] == "-":
                                saw_cont = True
                            next_col += 1
                            j += 1
                        if saw_cont:
                            # Consume newline and continuation line prefix up to the quote.
                            chars[i] = " "
                            i += 1
                            line_col = 1
                            while i < n and chars[i] != "\n" and chars[i] != quote:
                                chars[i] = " "
                                i += 1
                                line_col += 1
                            if i < n and chars[i] == quote:
                                chars[i] = " "
                                i += 1
                                line_col += 1
                            continue
                        # Unterminated literal: stop masking to avoid swallowing code.
                        break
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
    def _replace_exec_cics_blocks(cls, source: str, handler_conds=None, abend_labels=None, cond_handlers=None):
        """Replace real EXEC CICS blocks. Literals and comments are not commands."""
        handler_conds = handler_conds or []
        abend_labels = abend_labels or []
        cond_handlers = cond_handlers or {}
        has_handlers = bool(handler_conds or abend_labels)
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
            translated = cls._ensure_fixed_format_safe(cls._translate_command(stmt))
            verb = (stmt.split() or ["EXEC CICS"])[0].upper()
            if verb == "HANDLE":
                reports.append({
                    "status": "not-run",
                    "statement": " ".join(stmt.split())[:240],
                    "reason": f"EXEC CICS {verb} does not install a handler and was not run.",
                })
            elif verb == "IGNORE":
                reports.append({
                    "status": "supported",
                    "statement": " ".join(stmt.split())[:240],
                    "reason": "EXEC CICS IGNORE recorded; OMF RESP-mode runtime surfaces conditions as RESP codes (no abend).",
                    "mapping_source": "deterministic",
                    "rule_id": "cics.deterministic.v3",
                })
            elif "UNSUPPORTED" in translated:
                reports.append({
                    "status": "unsupported",
                    "statement": " ".join(stmt.split())[:240],
                    "reason": f"EXEC CICS {verb} is outside the supported command subset; RESP set to INVREQ (16).",
                })
                translated = cls._ensure_fixed_format_safe(cls._append_resp_moves(stmt, translated))
            else:
                translated = cls._ensure_fixed_format_safe(cls._append_resp_moves(stmt, translated))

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
            translated = cls._ensure_fixed_format_safe(
                cls._reindent_generated(translated, base_indent)
            )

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

    @staticmethod
    def _format_len_move(length_expr: str, target: str = "OMF-CICS-LEN") -> str:
        """Emit MOVE <length_expr> TO <target> with every line ≤72 (fixed-format safe).

        Long qualified names (e.g. LENGTH OF PROC-TRAN-TIME OF PROCTRAN-AREA) must not
        truncate to OMF-CICS-LE under GnuCOBOL fixed format.
        """
        expr = " ".join((length_expr or "0").split())
        indent = " " * 11
        single = f"{indent}MOVE {expr} TO {target}"
        if len(single) <= 72:
            return single
        # Split before TO so both lines stay in Area B and under col 72.
        first = f"{indent}MOVE {expr}"
        return f"{first}\n{indent}     TO {target}"

    @classmethod
    def _ensure_fixed_format_safe(cls, translated: str) -> str:
        """Rewrite over-long MOVE … TO OMF-CICS-LEN lines so cobc fixed format keeps LEN."""
        out_lines = []
        for line in (translated or "").splitlines():
            if len(line) <= 72 or "OMF-CICS-LEN" not in line:
                out_lines.append(line)
                continue
            m = re.match(
                r"^(\s*)MOVE\s+(.+?)\s+TO\s+(OMF-CICS-LEN)\s*$",
                line,
                re.IGNORECASE,
            )
            if not m:
                out_lines.append(line)
                continue
            out_lines.append(cls._format_len_move(m.group(2), m.group(3).upper()))
        return "\n".join(out_lines)

    @classmethod
    def _translate_formattime(cls, stmt: str) -> str:
        """Emit one OMFCICS FORMATTIME call per requested output target.

        Supported targets: MMDDYY, DDMMYY, YYMMDD, YYYYMMDD, YYDDD, DATE,
        TIME, DATESEP, TIMESEP (separators via ARG2). Never drops requested
        output targets — each named host variable gets its own fill call.
        """
        # CICS inserts separators only when DATESEP / TIMESEP is coded:
        # MMDDYY(x) alone yields "mmddyy"; bare DATESEP means '/', bare
        # TIMESEP means ':'; DATESEP('c') / TIMESEP('c') use that character.
        def _sep(keyword: str, default: str) -> str:
            arg = cls._extract_paren_arg(stmt, keyword)
            if arg is not None:
                tok = arg.strip()
                if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "'\"":
                    return tok[1:-1][:1] or default
                return default
            if re.search(r"\b" + keyword + r"\b", stmt or "", re.IGNORECASE):
                return default
            return ""

        date_sep = _sep("DATESEP", "/")
        time_sep = _sep("TIMESEP", ":")

        # (keyword, host_var, sep_for_arg2)
        outputs = []
        for kw in (
            "MMDDYY",
            "DDMMYY",
            "YYMMDD",
            "YYYYMMDD",
            "YYDDD",
            "DATE",
            "DAYOFWEEK",
            "DAYOFMONTH",
            "MONTHOFYEAR",
            "YEAR",
        ):
            target = cls._extract_paren_arg(stmt, kw)
            if target:
                outputs.append((kw, target.strip().upper(), date_sep))
        time_target = cls._extract_paren_arg(stmt, "TIME")
        if time_target:
            outputs.append(("TIME", time_target.strip().upper(), time_sep))

        if not outputs:
            # Still issue a no-op success call so RESP-mode programs proceed
            return f"""           MOVE "FORMATTIME" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
           MOVE 0 TO OMF-CICS-LEN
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

        blocks = []
        for kw, target, sep in outputs:
            sep_move = (
                f'MOVE "{sep.replace(chr(34), chr(34) * 2)}" TO OMF-CICS-ARG2'
                if sep
                else "MOVE SPACES TO OMF-CICS-ARG2"
            )
            blocks.append(
                f"""           MOVE "FORMATTIME" TO OMF-CICS-CMD
           MOVE "{kw}" TO OMF-CICS-ARG1
           {sep_move}
           MOVE LENGTH OF {target} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {target}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""
            )
        return "\n".join(blocks)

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
    def _file_read_buffer(cls, stmt: str):
        """Record buffer for READ/READNEXT/READPREV, plus setup lines.

        INTO(x) reads into x. SET(ADDRESS OF x) is locate mode: CICS hands back
        a pointer to its own copy of the record, and x is usually a LINKAGE
        item with no storage of its own. Emulate it by giving x storage once
        (ALLOCATE when it is still unaddressed) and reading into that.
        Without this the record went to a dummy buffer and the program then
        dereferenced an unaddressed LINKAGE item (SIGSEGV).
        """
        raw_into = cls._extract_paren_arg(stmt, "INTO")
        if raw_into:
            return raw_into.strip().upper(), ""
        m_addr = re.match(r"(?i)ADDRESS\s+OF\s+(.+)", (cls._extract_paren_arg(stmt, "SET") or "").strip())
        if m_addr:
            target = m_addr.group(1).strip().upper()
            setup = (f"           IF ADDRESS OF {target} = NULL\n"
                     f"              ALLOCATE {target}\n"
                     f"           END-IF\n")
            return target, setup
        return "OMF-CICS-DUMMY-BUF", ""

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
    def _translate_ts_queue(cls, stmt: str, verb: str) -> str:
        """WRITEQ / READQ / DELETEQ TS. The item number travels in OMF-CICS-ARG2.

        OMF-CICS-FLAGS: 1 = WRITEQ REWRITE, 2 = READQ NEXT (also the default
        when ITEM is not coded). WRITEQ returns the item number in OMF-CICS-LEN.
        """
        raw_q = cls._extract_paren_arg(stmt, "QUEUE") or cls._extract_paren_arg(stmt, "QNAME")
        raw_item = cls._extract_paren_arg(stmt, "ITEM")
        raw_len = cls._extract_paren_arg(stmt, "LENGTH")
        length = " ".join(raw_len.split()).upper() if raw_len else ""
        # LENGTH(data-name) is updated by READQ; LENGTH OF x and numbers are not.
        len_field = length if re.fullmatch(r"(?=.*[A-Z])[A-Z0-9-]+(\s*\(.*\))?", length) else ""

        def has(option: str) -> bool:
            bare = re.sub(r"\([^()]*\)", " ", re.sub(r"\([^()]*\)", " ", stmt))
            return option in bare.upper().split()

        item = raw_item.strip().upper() if raw_item else "SPACES"
        buf, setup, flags, tail = "OMF-CICS-DUMMY-BUF", "", 0, ""
        if verb == "WRITEQ":
            raw_from = cls._extract_paren_arg(stmt, "FROM")
            if raw_from:
                buf = raw_from.strip().upper()
            length = length or f"LENGTH OF {buf}"
            if has("REWRITE"):
                flags = 1
            else:
                if raw_item and not item.isdigit():
                    tail = (f"\n           IF OMF-CICS-RESP = 0"
                            f"\n              MOVE OMF-CICS-LEN TO {item}"
                            f"\n           END-IF")
                item = "SPACES"
        elif verb == "READQ":
            buf, setup = cls._file_read_buffer(stmt)
            located = not cls._extract_paren_arg(stmt, "INTO")
            if located or not length:
                length = f"LENGTH OF {buf}"
            flags = 0 if raw_item and not has("NEXT") else 2
            if len_field:
                tail = f"\n           MOVE OMF-CICS-LEN TO {len_field}"
        else:
            length = "0"

        return setup + f"""           MOVE "{verb}_TS" TO OMF-CICS-CMD
           MOVE {cls._arg_value(raw_q) if raw_q else 'SPACES'} TO OMF-CICS-ARG1
           MOVE {item} TO OMF-CICS-ARG2
{cls._format_len_move(length)}
           MOVE {flags} TO OMF-CICS-FLAGS
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {buf}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2""" + tail

    @classmethod
    def _translate_command(cls, stmt: str) -> str:
        tokens = stmt.split()
        if not tokens:
            return "           CONTINUE"

        verb = tokens[0].upper()
        norm_stmt = " ".join(tokens).upper()

        if verb == "HANDLE":
            return cls._not_run_diagnostic(stmt, "HANDLE")
        # Temporary storage is the CICS default when neither TS nor TD is coded.
        if verb in ("WRITEQ", "READQ", "DELETEQ") and "TD" not in norm_stmt.split():
            return cls._translate_ts_queue(stmt, verb)
        if verb == "IGNORE":
            cond = "ANY"
            m = re.search(r"\bCONDITION\s*\(([^)]+)\)", stmt, re.IGNORECASE)
            if m:
                cond = m.group(1).strip().upper()
            return f"""           MOVE "IGNORE" TO OMF-CICS-CMD
           MOVE "{cond[:16]}" TO OMF-CICS-ARG1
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

        # BIF DEEDIT
        if verb == "BIF" and "DEEDIT" in norm_stmt:
            field = cls._extract_paren_arg(stmt, "FIELD")
            length = cls._extract_paren_arg(stmt, "LENGTH")
            if not field:
                return cls._not_run_diagnostic(stmt, "BIF")
            fld = field.strip().upper()
            ln = length.strip().upper() if length else f"LENGTH OF {fld}"
            # Deterministic BIF DEEDIT via host runtime.
            return f"""           MOVE "BIF_DEEDIT" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
           MOVE {ln} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {fld}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""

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
            # FLAGS: 1 = DATAONLY, 2 = ERASE, 4 = FRSET. Without ERASE, LOW-VALUE
            # fields leave the screen as is; FRSET clears the modified tags.
            send_flags = str(
                (1 if re.search(r"\bDATAONLY\b", norm_stmt) else 0)
                | (2 if re.search(r"\bERASE(?:AUP)?\b", norm_stmt) else 0)
                | (4 if re.search(r"\bFRSET\b", norm_stmt) else 0)
            )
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
           MOVE {send_flags} TO OMF-CICS-FLAGS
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
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")

            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            into_buf, buf_setup = cls._file_read_buffer(stmt)
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"
            # FLAG_READ_UPDATE=1 so runtime can track current record for DELETE/REWRITE.
            # FLAG_READ_GTEQ=4: return the first record with key >= RIDFLD.
            read_flags = 0
            if re.search(r"\bUPDATE\b", stmt, flags=re.IGNORECASE):
                read_flags |= 1
            if re.search(r"\bGTEQ\b", stmt, flags=re.IGNORECASE):
                read_flags |= 4
            update_flag = str(read_flags)

            return buf_setup + f"""           MOVE "READ" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {into_buf} TO OMF-CICS-LEN
           MOVE {update_flag} TO OMF-CICS-FLAGS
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
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")
            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            from_buf = raw_from.strip().upper() if raw_from else "OMF-CICS-DUMMY-BUF"
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"
            # FLAG_IMPLICIT_RID=2 when RIDFLD omitted (use READ UPDATE current record).
            rewrite_flags = "0" if raw_rid else "2"

            return f"""           MOVE "REWRITE" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {from_buf} TO OMF-CICS-LEN
           MOVE {rewrite_flags} TO OMF-CICS-FLAGS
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

        # DELETE DATASET/FILE
        if "DELETE" in verb and ("DATASET" in norm_stmt or "FILE" in norm_stmt):
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")
            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"
            delete_flags = "0" if raw_rid else "2"
            return f"""           MOVE "DELETE" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE {delete_flags} TO OMF-CICS-FLAGS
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

        # STARTBR
        if "STARTBR" in norm_stmt:
            raw_dsn = cls._extract_paren_arg(stmt, "DATASET") or cls._extract_paren_arg(stmt, "FILE")
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")
            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"
            # FLAG_BROWSE_EQUAL=8: EQUAL (NOTFND unless a record matches).
            # GENERIC KEYLENGTH(n) travels in OMF-CICS-LEN; 0 = full key.
            browse_flags = "8" if re.search(r"(?i)(?<![\w-])EQUAL(?![\w-])", stmt) else "0"
            raw_klen = cls._extract_paren_arg(stmt, "KEYLENGTH")
            generic = re.search(r"(?i)(?<![\w-])GENERIC(?![\w-])", stmt)
            klen_src = raw_klen.strip().upper() if (raw_klen and generic) else "0"

            return f"""           MOVE "STARTBR" TO OMF-CICS-CMD
           MOVE {dsn_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE {browse_flags} TO OMF-CICS-FLAGS
           MOVE {klen_src} TO OMF-CICS-LEN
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
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")

            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            into_buf, buf_setup = cls._file_read_buffer(stmt)
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"

            return buf_setup + f"""           MOVE "READNEXT" TO OMF-CICS-CMD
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
            raw_rid = cls._extract_paren_arg(stmt, "RIDFLD")

            dsn_arg = cls._arg_value(raw_dsn) if raw_dsn else 'SPACES'
            into_buf, buf_setup = cls._file_read_buffer(stmt)
            rid = raw_rid.strip().upper() if raw_rid else "OMF-CICS-DUMMY-KEY"

            return buf_setup + f"""           MOVE "READPREV" TO OMF-CICS-CMD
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

        # DELETEQ TD/TS
        if "DELETEQ" in norm_stmt:
            qtype = "TS" if " TS" in norm_stmt or norm_stmt.endswith(" TS") or "QNAME" in norm_stmt else "TD"
            raw_q = cls._extract_paren_arg(stmt, "QUEUE") or cls._extract_paren_arg(stmt, "QNAME")
            qname_arg = cls._arg_value(raw_q) if raw_q else '"QUEUE"'
            cmd = f"DELETEQ_{qtype}"
            return f"""           MOVE "{cmd}" TO OMF-CICS-CMD
           MOVE {qname_arg} TO OMF-CICS-ARG1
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

        # READQ TD/TS
        if "READQ" in norm_stmt:
            qtype = "TS" if " TS" in norm_stmt or norm_stmt.endswith(" TS") or "QNAME" in norm_stmt else "TD"
            raw_q = cls._extract_paren_arg(stmt, "QUEUE") or cls._extract_paren_arg(stmt, "QNAME")
            raw_into = cls._extract_paren_arg(stmt, "INTO")
            qname_arg = cls._arg_value(raw_q) if raw_q else '"QUEUE"'
            buf = raw_into.strip().upper() if raw_into else "OMF-CICS-DUMMY-BUF"
            cmd = f"READQ_{qtype}"
            return f"""           MOVE "{cmd}" TO OMF-CICS-CMD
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
            if raw_comm:
                comm = raw_comm.strip().upper()
                comm_len = f"LENGTH OF {comm}"
            else:
                comm = "OMF-CICS-DUMMY-BUF"
                comm_len = "0"

            return f"""           MOVE "RETURN" TO OMF-CICS-CMD
           MOVE {tx_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE {comm_len} TO OMF-CICS-LEN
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
            if raw_comm:
                comm = raw_comm.strip().upper()
                comm_len = f"LENGTH OF {comm}"
            else:
                comm = "OMF-CICS-DUMMY-BUF"
                comm_len = "0"
            return f"""           MOVE "LINK" TO OMF-CICS-CMD
           MOVE {pgm_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE {comm_len} TO OMF-CICS-LEN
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

        # RUN TRANSID (async child): host resolves TRANSID→PROGRAM into CHILD buf,
        # COBOL dynamically CALLs that program (same process as LINK), then RUN_END
        # mints the child token and enqueues completion for FETCH ANY.
        if verb == "RUN" and "TRANSID" in norm_stmt:
            raw_trans = cls._extract_paren_arg(stmt, "TRANSID")
            raw_channel = cls._extract_paren_arg(stmt, "CHANNEL")
            raw_child = cls._extract_paren_arg(stmt, "CHILD")
            trans_arg = cls._arg_value(raw_trans) if raw_trans else "SPACES"
            channel_arg = cls._arg_value(raw_channel) if raw_channel else "SPACES"
            child = raw_child.strip().upper() if raw_child else "OMF-CICS-DUMMY-BUF"
            return f"""           MOVE "RUN_TRANSID" TO OMF-CICS-CMD
           MOVE {trans_arg} TO OMF-CICS-ARG1
           MOVE {channel_arg} TO OMF-CICS-ARG2
           MOVE LENGTH OF {child} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {child}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2
           IF OMF-CICS-RESP = 0
              CALL {child} USING DFHEIBLK OMF-CICS-DUMMY-BUF
              MOVE "RUN_END" TO OMF-CICS-CMD
              CALL 'OMFCICS' USING
                  BY REFERENCE OMF-CICS-CMD
                  BY REFERENCE OMF-CICS-ARG1
                  BY REFERENCE OMF-CICS-ARG2
                  BY REFERENCE {child}
                  BY REFERENCE OMF-CICS-DUMMY-KEY
                  BY REFERENCE OMF-CICS-LEN
                  BY REFERENCE OMF-CICS-FLAGS
                  BY REFERENCE OMF-CICS-RESP
                  BY REFERENCE OMF-CICS-RESP2
           END-IF"""

        # FETCH ANY (async child completion): token→BUF, channel→KEY; COMPSTATUS
        # set locally to DFHVALUE(NORMAL) on success.
        if verb == "FETCH" and "ANY" in norm_stmt:
            raw_token = cls._extract_paren_arg(stmt, "ANY")
            raw_channel = cls._extract_paren_arg(stmt, "CHANNEL")
            raw_comp = cls._extract_paren_arg(stmt, "COMPSTATUS")
            raw_abcode = cls._extract_paren_arg(stmt, "ABCODE")
            token = raw_token.strip().upper() if raw_token else "OMF-CICS-DUMMY-BUF"
            channel = raw_channel.strip().upper() if raw_channel else "OMF-CICS-DUMMY-KEY"
            comp = raw_comp.strip().upper() if raw_comp else ""
            abcode = raw_abcode.strip().upper() if raw_abcode else ""
            post = ""
            if comp:
                post += f"\n           IF OMF-CICS-RESP = 0\n              MOVE {cls.DFHVALUE_MAP['NORMAL']} TO {comp}"
                if abcode:
                    post += f"\n              MOVE SPACES TO {abcode}"
                post += "\n           END-IF"
            elif abcode:
                post += f"\n           IF OMF-CICS-RESP = 0\n              MOVE SPACES TO {abcode}\n           END-IF"
            return f"""           MOVE "FETCH_ANY" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {token} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {token}
               BY REFERENCE {channel}
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2{post}"""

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
            if raw_comm:
                comm = raw_comm.strip().upper()
                comm_len = f"LENGTH OF {comm}"
            else:
                comm = "OMF-CICS-DUMMY-BUF"
                comm_len = "0"

            return f"""           MOVE "XCTL" TO OMF-CICS-CMD
           MOVE {pgm_arg} TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE {comm_len} TO OMF-CICS-LEN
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

        # SYNCPOINT / SYNCPOINT ROLLBACK
        if "SYNCPOINT" in norm_stmt:
            rb = "ROLLBACK" in norm_stmt
            cmd = "SYNCPOINT_RB" if rb else "SYNCPOINT"
            return f"""           MOVE "{cmd}" TO OMF-CICS-CMD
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

        # ASKTIME — populate ABSTIME target when present
        if "ASKTIME" in norm_stmt and "FORMATTIME" not in norm_stmt:
            abstime = cls._extract_paren_arg(stmt, "ABSTIME")
            if abstime:
                target = abstime.strip().upper()
                return f"""           MOVE "ASKTIME" TO OMF-CICS-CMD
           MOVE "ABSTIME" TO OMF-CICS-ARG1
           MOVE LENGTH OF {target} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {target}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""
            return f"""           MOVE "ASKTIME" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
           MOVE 0 TO OMF-CICS-LEN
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

        # FORMATTIME — one OMFCICS call per requested output target (never drop targets)
        if "FORMATTIME" in norm_stmt:
            return cls._translate_formattime(stmt)

        # ABEND
        if verb == "ABEND":
            abcode = cls._extract_paren_arg(stmt, "ABCODE") or ""
            code_arg = cls._arg_value(abcode) if abcode else '"ABEND"'
            return f"""           MOVE "ABEND" TO OMF-CICS-CMD
           MOVE {code_arg} TO OMF-CICS-ARG1
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE OMF-CICS-DUMMY-BUF
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2
           GOBACK"""

        # DELAY
        if verb == "DELAY":
            interval = cls._extract_paren_arg(stmt, "INTERVAL") or cls._extract_paren_arg(stmt, "FOR") or "0"
            # FOR SECONDS(n) / FOR MILLISECS(n) - pass raw number as arg2 textually when simple
            secs = "0"
            m = re.search(r"\bSECONDS\s*\(\s*([0-9]+)\s*\)", norm_stmt)
            if m:
                secs = m.group(1)
            return f"""           MOVE "DELAY" TO OMF-CICS-CMD
           MOVE "{secs}" TO OMF-CICS-ARG1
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

        # ASSIGN (selected fields)
        if verb == "ASSIGN":
            # Map known options to host fields.
            pairs = []
            for opt in ("APPLID","PROGRAM","USERID","SYSID","ABCODE","STARTCODE","TRANSID","FACILITY"):
                val = cls._extract_paren_arg(stmt, opt)
                if val:
                    pairs.append((opt, val.strip().upper()))
            if not pairs:
                return cls._not_run_diagnostic(stmt, "ASSIGN")
            lines = []
            for opt, target in pairs:
                lines.append(f'           MOVE "ASSIGN" TO OMF-CICS-CMD')
                lines.append(f'           MOVE "{opt}" TO OMF-CICS-ARG1')
                lines.append(f'           MOVE SPACES TO OMF-CICS-ARG2')
                lines.append(f'           MOVE LENGTH OF {target} TO OMF-CICS-LEN')
                lines.append(f"           CALL 'OMFCICS' USING")
                lines.append(f"               BY REFERENCE OMF-CICS-CMD")
                lines.append(f"               BY REFERENCE OMF-CICS-ARG1")
                lines.append(f"               BY REFERENCE OMF-CICS-ARG2")
                lines.append(f"               BY REFERENCE {target}")
                lines.append(f"               BY REFERENCE OMF-CICS-DUMMY-KEY")
                lines.append(f"               BY REFERENCE OMF-CICS-LEN")
                lines.append(f"               BY REFERENCE OMF-CICS-FLAGS")
                lines.append(f"               BY REFERENCE OMF-CICS-RESP")
                lines.append(f"               BY REFERENCE OMF-CICS-RESP2")
            return "\n".join(lines)

        # INQUIRE TERMINAL / INQUIRE ASSOCIATION (minimal)
        if verb == "INQUIRE":
            if "TERMINAL" in norm_stmt:
                term = cls._extract_paren_arg(stmt, "TERMINAL") or "EIBTRMID"
                uctrans = cls._extract_paren_arg(stmt, "UCTRANST")
                if uctrans:
                    tgt = uctrans.strip().upper()
                    return f"""           MOVE "INQ_TERMINAL" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
           MOVE SPACES TO OMF-CICS-ARG2
           MOVE LENGTH OF {tgt} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {tgt}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""
            if "ASSOCIATION" in norm_stmt:
                # Return default/unknown values; not business-data fabrication.
                moves = []
                for opt in ("ODAPPLID","ODUSERID","ODFACILNAME","ODNETWORKID","ODFACILTYPE","ODTRANSID"):
                    val = cls._extract_paren_arg(stmt, opt)
                    if val:
                        moves.append(f"           INITIALIZE {val.strip().upper()}")
                if moves:
                    return "           MOVE 0 TO OMF-CICS-RESP\n           MOVE 0 TO OMF-CICS-RESP2\n" + "\n".join(moves)
            return cls._not_run_diagnostic(stmt, "INQUIRE")

        # SET TERMINAL UCTRANST (minimal)
        if verb == "SET" and "TERMINAL" in norm_stmt:
            uctrans = cls._extract_paren_arg(stmt, "UCTRANST")
            if uctrans:
                tgt = uctrans.strip().upper()
                return f"""           MOVE "SET_TERMINAL" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
           MOVE LENGTH OF {tgt} TO OMF-CICS-LEN
           CALL 'OMFCICS' USING
               BY REFERENCE OMF-CICS-CMD
               BY REFERENCE OMF-CICS-ARG1
               BY REFERENCE OMF-CICS-ARG2
               BY REFERENCE {tgt}
               BY REFERENCE OMF-CICS-DUMMY-KEY
               BY REFERENCE OMF-CICS-LEN
               BY REFERENCE OMF-CICS-FLAGS
               BY REFERENCE OMF-CICS-RESP
               BY REFERENCE OMF-CICS-RESP2"""
            return cls._not_run_diagnostic(stmt, "SET")

        # SEND CONTROL
        if verb == "SEND" and "CONTROL" in norm_stmt:
            erase = "ERASE" in norm_stmt
            return f"""           MOVE "SEND_CONTROL" TO OMF-CICS-CMD
           MOVE "{'ERASE' if erase else ''}" TO OMF-CICS-ARG1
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

        # GETMAIN / FREEMAIN (storage control)
        if verb in ("GETMAIN", "FREEMAIN"):
            if verb == "FREEMAIN":
                return f"""           MOVE "FREEMAIN" TO OMF-CICS-CMD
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
            set_arg = cls._extract_paren_arg(stmt, "SET")
            length = cls._extract_paren_arg(stmt, "LENGTH") or cls._extract_paren_arg(stmt, "FLENGTH")
            initimg = cls._extract_paren_arg(stmt, "INITIMG")
            m_addr = re.match(r"(?i)ADDRESS\s+OF\s+(.+)", (set_arg or "").strip())
            if not m_addr or not length:
                return cls._not_run_diagnostic(stmt, "GETMAIN")
            target = m_addr.group(1).strip().upper()
            ln = length.strip().upper()
            lines = [
                f"           ALLOCATE {target} INITIALIZED",
            ]
            if initimg:
                img = initimg.strip().upper()
                lines.append(f"           MOVE {img} TO {target}")
            lines.append("           MOVE 0 TO OMF-CICS-RESP")
            lines.append("           MOVE 0 TO OMF-CICS-RESP2")
            return "\n".join(lines)

        # DUMP TRANSACTION
        if verb == "DUMP":
            return f"""           MOVE "DUMP" TO OMF-CICS-CMD
           MOVE SPACES TO OMF-CICS-ARG1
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

        # PUSH/POP HANDLE
        if verb in ("PUSH", "POP") and "HANDLE" in norm_stmt:
            return f"""           MOVE "{verb}_HANDLE" TO OMF-CICS-CMD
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

        # ENQ / DEQ
        if verb in ("ENQ", "DEQ"):
            res = cls._extract_paren_arg(stmt, "RESOURCE") or "SPACES"
            res_arg = cls._arg_value(res) if res != "SPACES" else "SPACES"
            rlen = cls._extract_paren_arg(stmt, "LENGTH")
            len_move = f"MOVE {rlen.strip().upper()} TO OMF-CICS-LEN" if rlen else "MOVE 0 TO OMF-CICS-LEN"
            return f"""           MOVE "{verb}" TO OMF-CICS-CMD
           MOVE {res_arg} TO OMF-CICS-ARG1
           {len_move}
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

        # RETRIEVE
        if verb == "RETRIEVE":
            into = cls._extract_paren_arg(stmt, "INTO")
            buf = into.strip().upper() if into else "OMF-CICS-DUMMY-BUF"
            leng = cls._extract_paren_arg(stmt, "LENGTH")
            len_move = f"MOVE {leng.strip().upper()} TO OMF-CICS-LEN" if leng else f"MOVE LENGTH OF {buf} TO OMF-CICS-LEN"
            return f"""           MOVE "RETRIEVE" TO OMF-CICS-CMD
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

        # Generic SEND FROM (terminal) - no MAP/TEXT/CONTROL
        if verb == "SEND" and "FROM" in norm_stmt and "MAP" not in norm_stmt and "TEXT" not in norm_stmt and "CONTROL" not in norm_stmt:
            raw_from = cls._extract_paren_arg(stmt, "FROM")
            raw_len = cls._extract_paren_arg(stmt, "LENGTH")
            buf = raw_from.strip().upper() if raw_from else "OMF-CICS-DUMMY-BUF"
            if raw_len:
                len_move = f"MOVE {raw_len.strip().upper()} TO OMF-CICS-LEN"
            else:
                len_move = f"MOVE LENGTH OF {buf} TO OMF-CICS-LEN"
            erase = " ERASE" in norm_stmt
            erase_arg = '"ERASE"' if erase else 'SPACES'
            return f"""           MOVE "SEND_TEXT" TO OMF-CICS-CMD
           MOVE {erase_arg} TO OMF-CICS-ARG1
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
