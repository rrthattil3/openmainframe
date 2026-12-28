"""Deterministic DB2 SQL source translator for EXEC SQL blocks."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from omf.preproc.signature import clean_exec_statement
from omf.transform.format import wrap_fixed_format_text


class SqlTranslator:
    """Translates EXEC SQL statements to OMF SQL runtime calls with compatibility reporting.

    M1 supported subset (runtime-executed): INCLUDE SQLCA/copybooks, COMMIT, ROLLBACK,
    and basic statement dispatch scaffolding for parameterized DML/SELECT INTO/cursors.
    Unsupported or not-yet-implemented constructs are reported and translated to explicit
    non-success SQLCODE/SQLSTATE (never fabricated success).
    """

    @classmethod
    def translate(cls, source_code: str, source_file: str = "") -> Tuple[str, List[Dict[str, Any]]]:
        if "EXEC SQL" not in source_code.upper():
            return source_code, []

        reports: List[Dict[str, Any]] = []
        cursors: Dict[str, Dict[str, Any]] = {}
        # DCLGEN VARCHAR hosts: group NAME with elementary NAME-LEN + NAME-TEXT
        varchar_hosts = cls._varchar_host_names(source_code)
        block_pat = re.compile(
            r"^[ \t0-9]*EXEC\s+SQL\s+(.*?)\s+END-EXEC\.?[ \t0-9]*",
            re.IGNORECASE | re.DOTALL | re.MULTILINE,
        )

        def replace_sql(match: re.Match) -> str:
            stmt = match.group(1).strip()
            raw = match.group(0)
            ends_with_dot = raw.rstrip().endswith(".")
            dot = "." if ends_with_dot else ""
            line = source_code[: match.start()].count("\n") + 1
            norm = cls._clean_statement(stmt)
            norm_u = norm.upper()

            # INCLUDE <member>
            inc_m = re.search(r"\bINCLUDE\s+([A-Z0-9_\-]+)", stmt, re.IGNORECASE)
            if inc_m:
                member = inc_m.group(1).upper()
                reports.append(cls._report(source_file, line, norm, "supported", "Translated EXEC SQL INCLUDE to COPY."))
                return f"           COPY {member}."

            # DECLARE / WHENEVER: declarative-only; never emit procedural COBOL in
            # DATA DIVISION. Register cursor metadata for OPEN/FETCH/CLOSE translation.
            if re.match(r"^(DECLARE|WHENEVER)\b", norm_u):
                decl = cls._parse_declare(norm)
                if decl:
                    cursors[decl["name"]] = decl
                reports.append(
                    cls._report(
                        source_file,
                        line,
                        norm,
                        "supported",
                        "Declarative SQL statement retained as comment and registered with the SQL runtime.",
                    )
                )
                safe = " ".join(norm.split())
                prefix = "      * OMF SQL DECLARATIVE: "
                cont_prefix = "      *    "
                max_first = 72 - len(prefix)
                max_cont = 72 - len(cont_prefix)
                if len(safe) <= max_first:
                    return prefix + safe
                lines_out = [prefix + safe[:max_first]]
                rest = safe[max_first:]
                while rest:
                    lines_out.append(cont_prefix + rest[:max_cont])
                    rest = rest[max_cont:]
                return "\n".join(lines_out)

            # Transaction control
            if re.match(r"^COMMIT\b", norm_u):
                reports.append(cls._report(source_file, line, norm, "supported", "COMMIT dispatched to OMF SQL runtime."))
                return cls._emit_runtime_call("COMMIT", norm, dot)
            if re.match(r"^ROLLBACK\b", norm_u):
                reports.append(cls._report(source_file, line, norm, "supported", "ROLLBACK dispatched to OMF SQL runtime."))
                return cls._emit_runtime_call("ROLLBACK", norm, dot)

            # Cursor operations
            if re.match(r"^(OPEN|FETCH|CLOSE)\b", norm_u):
                reports.append(
                    cls._report(
                        source_file,
                        line,
                        norm,
                        "supported",
                        "Cursor operation dispatched to OMF SQL runtime with host-variable slots.",
                    )
                )
                op = norm_u.split()[0]
                cursor = cls._cursor_name(norm)
                info = cursors.get(cursor, {})
                inputs = info.get("inputs", []) if op == "OPEN" else []
                outputs = cls._into_targets(norm) if op == "FETCH" else []
                exec_text = norm
                if op == "OPEN" and info.get("sql"):
                    exec_text = f"OPEN {cursor} FOR {info.get('sql')}"
                return cls._emit_runtime_call(
                    op,
                    norm,
                    dot,
                    inputs=inputs,
                    outputs=outputs,
                    exec_text=exec_text,
                    varchar_hosts=varchar_hosts,
                )

            # CALL stored procedure (deterministic dispatch)
            if re.match(r"^CALL\b", norm_u):
                reports.append(
                    cls._report(
                        source_file,
                        line,
                        norm,
                        "supported",
                        "CALL statement dispatched to OMF SQL runtime (stored-procedure call).",
                    )
                )
                inputs, outputs, exec_text = cls._split_host_roles(norm)
                return cls._emit_runtime_call(
                    "CALL",
                    norm,
                    dot,
                    inputs=inputs,
                    outputs=outputs,
                    exec_text=exec_text,
                    varchar_hosts=varchar_hosts,
                )

            # LOCK TABLE (deterministic no-op on SQLite; report explicit behavior)
            if re.match(r"^LOCK\s+TABLE\b", norm_u):
                reports.append(
                    cls._report(
                        source_file,
                        line,
                        norm,
                        "supported",
                        "LOCK TABLE accepted as a deterministic no-op under OMF SQLite runtime.",
                    )
                )
                return cls._emit_runtime_call("LOCK", norm, dot)

            # DML / SELECT INTO (M1 subset target)
            if re.match(r"^(INSERT|UPDATE|DELETE|SELECT)\b", norm_u):
                op = norm_u.split()[0]
                reports.append(
                    cls._report(
                        source_file,
                        line,
                        norm,
                        "supported",
                        f"{op} statement dispatched to OMF SQL runtime (M1 subset).",
                    )
                )
                inputs, outputs, exec_text = cls._split_host_roles(norm)
                return cls._emit_runtime_call(
                    op,
                    norm,
                    dot,
                    inputs=inputs,
                    outputs=outputs,
                    exec_text=exec_text,
                    varchar_hosts=varchar_hosts,
                )

            # Anything else is unsupported
            reports.append(
                cls._report(
                    source_file,
                    line,
                    norm,
                    "unsupported",
                    "EXEC SQL construct is not in the M1 supported subset.",
                )
            )
            return cls._emit_unsupported(norm, dot)

        translated = block_pat.sub(replace_sql, source_code)
        if reports and "EXEC SQL" not in translated.upper():
            # Only inject interface block if we actually transformed SQL and emitted runtime calls
            if "CALL 'OMFSQL'" in translated or "OMF-SQL-OP" in translated:
                translated = cls._inject_interface(translated)
        elif "CALL 'OMFSQL'" in translated or "OMF-SQL-OP" in translated:
            translated = cls._inject_interface(translated)
        return wrap_fixed_format_text(translated), reports

    @staticmethod
    def _inject_interface(source_code: str) -> str:
        if "OMF-SQL-VARS" in source_code:
            return source_code
        block = (
            "      *----------------------------------------------------------------*\n"
            "      *  OMF GENERATED SQL INTERFACE VARIABLES\n"
            "      *----------------------------------------------------------------*\n"
            "       01  OMF-SQL-VARS.\n"
            "           05  OMF-SQL-OP              PIC X(16) VALUE SPACES.\n"
            "           05  OMF-SQL-STMT            PIC X(512) VALUE SPACES.\n"
            "           05  OMF-SQL-CURSOR          PIC X(32) VALUE SPACES.\n"
            "           05  OMF-SQL-HOSTS           PIC X(1024) VALUE SPACES.\n"
            "           05  OMF-SQL-RCODE           PIC S9(9) COMP VALUE 0.\n"
        )
        ws = re.search(r"(\bWORKING-STORAGE\s+SECTION\s*\.)", source_code, re.IGNORECASE)
        if ws:
            nl = source_code.find("\n", ws.end())
            idx = nl + 1 if nl != -1 else ws.end()
            return source_code[:idx] + block + source_code[idx:]

        # Full programs: if PROCEDURE DIVISION exists but no WORKING-STORAGE, add one
        proc = re.search(r"\bPROCEDURE\s+DIVISION\b", source_code, re.IGNORECASE)
        ident = re.search(r"\bIDENTIFICATION\s+DIVISION\b", source_code, re.IGNORECASE)
        prog = re.search(r"\bPROGRAM-ID\b", source_code, re.IGNORECASE)
        if proc and (ident or prog):
            return (
                source_code[:proc.start()]
                + "       WORKING-STORAGE SECTION.\n"
                + block
                + source_code[proc.start():]
            )

        # Copybook/procedure fragment: do not inject data definitions that would break COPY sites.
        # The including program must provide OMF-SQL-VARS (it will if it has SQL translated).
        return source_code

    @staticmethod
    def _report(source_file: str, line: int, statement: str, status: str, reason: str) -> Dict[str, Any]:
        return {
            "status": status,  # supported | transformed | unsupported | ambiguous
            "file": source_file,
            "line": line,
            "statement": " ".join(statement.split()),
            "reason": reason,
        }

    @staticmethod
    def _clean_statement(stmt: str) -> str:
        # Remove fixed-format sequence artifacts (cols 1-6/73-80) without stripping
        # legitimate numeric literals/operands inside SQL bodies.
        return clean_exec_statement(stmt)

    @staticmethod
    def _format_move_string(target: str, text: str, dot: str = "", max_chunk: int = 40) -> str:
        """Emit fixed-format-safe COBOL assignment to a string target.

        GnuCOBOL fixed format ignores cols 73-80, so every emitted line must stay <= 72.
        """
        s = " ".join((text or "").split())
        s = s.replace('"', "'")
        if not s:
            s = " "
        indent = " " * 11
        cont_indent = " " * 15
        # Single-line MOVE:           MOVE "..." TO TARGET[dot]
        single_prefix_len = len(f'{indent}MOVE "" TO {target}{dot}')
        single_max = max(1, 72 - single_prefix_len)
        # STRING chunk line:                "..."
        chunk_max = max(1, 72 - len(f'{cont_indent}""'))
        effective_max = max(1, min(max_chunk, single_max, chunk_max))
        chunks = [s[i:i + effective_max] for i in range(0, len(s), effective_max)] or [s]
        if len(chunks) == 1:
            line = f'{indent}MOVE "{chunks[0]}" TO {target}{dot}'
            if len(line) <= 72:
                return line
        # Use STRING to avoid fixed-format continuation pitfalls and to keep lines short.
        lines = [f"{indent}MOVE SPACES TO {target}",
                 f"{indent}STRING"]
        for c in chunks:
            lines.append(f'{cont_indent}"{c}"')
        lines.append(f"{cont_indent}DELIMITED BY SIZE")
        lines.append(f"{cont_indent}INTO {target}")
        lines.append(f"{indent}END-STRING{dot}")
        return "\n".join(lines)

    @staticmethod
    def _cobol_string_literal(text: str, max_len: int = 240) -> str:
        # Kept for compatibility with callers/tests; prefer _format_move_string for generated code
        s = " ".join((text or "").split())
        s = s.replace('"', "'")
        if len(s) > max_len:
            s = s[: max_len - 3] + "..."
        return f'"{s}"'

    @classmethod
    def _host_names(cls, stmt: str) -> List[str]:
        return re.findall(r":([A-Z0-9_\-]+)", stmt or "", flags=re.IGNORECASE)

    @classmethod
    def _varchar_host_names(cls, source_code: str) -> set:
        """Detect DCLGEN VARCHAR group hosts (NAME with NAME-LEN and NAME-TEXT)."""
        upper = (source_code or "").upper()
        found = set()
        for match in re.finditer(r"\b([A-Z0-9][A-Z0-9\-]*)-TEXT\b", upper):
            base = match.group(1)
            if re.search(rf"\b{re.escape(base)}-LEN\b", upper):
                found.add(base)
        return found

    @classmethod
    def _into_targets(cls, stmt: str) -> List[str]:
        # INSERT INTO ... is a table target, not a host-variable output clause.
        if re.match(r"\s*INSERT\b", stmt or "", flags=re.IGNORECASE):
            return []
        match = re.search(r"\bINTO\s+(.+)$", stmt or "", flags=re.IGNORECASE)
        if not match:
            return []
        body = match.group(1)
        body = re.split(r"\b(?:FROM|WHERE|USING)\b", body, flags=re.IGNORECASE)[0]
        return [name.upper() for name in re.findall(r":([A-Z0-9_\-]+)", body, flags=re.IGNORECASE)]

    @classmethod
    def _cursor_name(cls, stmt: str) -> str:
        tokens = (stmt or "").upper().split()
        if len(tokens) >= 2 and tokens[0] in ("OPEN", "FETCH", "CLOSE"):
            return tokens[1].strip(",")
        return ""

    @classmethod
    def _parse_declare(cls, stmt: str) -> Dict[str, Any]:
        match = re.search(r"DECLARE\s+([A-Z0-9_\-]+)\s+CURSOR\s+FOR\s+(.+)$", stmt or "", flags=re.IGNORECASE)
        if not match:
            return {}
        body = match.group(2).strip()
        inputs, _outputs, _exec = cls._split_host_roles(body)
        return {"name": match.group(1).upper(), "sql": body, "inputs": inputs}

    @classmethod
    def _split_host_roles(cls, stmt: str) -> Tuple[List[str], List[str], str]:
        """Classify host vars for OMFSQL meta.

        Outputs = INTO targets (SELECT/FETCH host list only; never INSERT INTO table).
        Inputs = hosts appearing outside that host INTO list (WHERE/HAVING/ON/VALUES/SET).
        Names reused in both INTO and WHERE remain inputs (bind keys) *and* outputs
        (row overwrite) — classic COBOL SELECT.
        """
        outputs = cls._into_targets(stmt)
        # Strip SELECT/FETCH INTO host list so WHERE/predicate hosts are visible even
        # when they reuse the same :HV names as INTO targets. Do NOT strip INSERT INTO
        # <table> — that would erase VALUES (:hv…) and yield in=0.
        if re.match(r"\s*INSERT\b", stmt or "", flags=re.IGNORECASE):
            without_into = stmt or ""
        else:
            without_into = re.sub(
                r"\bINTO\s+.*?(?=\bFROM\b|\bWHERE\b|\bGROUP\b|\bHAVING\b|\bORDER\b|\bFOR\b|$)",
                " ",
                stmt or "",
                count=1,
                flags=re.IGNORECASE | re.DOTALL,
            )
        # Occurrence order (not unique-by-name): each :HOST maps to one ? bind slot.
        # Repeated hosts (e.g. OR filter flags) must pack the same COBOL field twice.
        inputs = [name.upper() for name in cls._host_names(without_into)]
        exec_text = re.sub(r":[A-Z0-9_\-]+", "?", stmt or "", flags=re.IGNORECASE)
        exec_text = re.sub(r"\bINTO\s+\?(?:\s*,\s*\?)*", " ", exec_text, count=1, flags=re.IGNORECASE)
        return inputs, outputs, " ".join(exec_text.split())

    @classmethod
    def _emit_runtime_call(
        cls,
        op: str,
        stmt: str,
        dot: str,
        inputs: Optional[List[str]] = None,
        outputs: Optional[List[str]] = None,
        exec_text: Optional[str] = None,
        varchar_hosts: Optional[set] = None,
    ) -> str:
        op_clean = (op or "").strip().upper() or "SQL"
        inputs = [name.upper() for name in (inputs or [])]
        outputs = [name.upper() for name in (outputs or [])]
        varchar_hosts = {name.upper() for name in (varchar_hosts or set())}
        if len(inputs) + len(outputs) > 32:
            return cls._emit_unsupported(stmt, dot)
        stmt_clean = cls._clean_statement(exec_text or stmt)
        stmt_clean = re.sub(r":[A-Z0-9_\-]+", "?", stmt_clean, flags=re.IGNORECASE)
        meta = f"/*OMFMETA in={len(inputs)} out={len(outputs)}*/ {stmt_clean}"
        lines = [
            cls._format_move_string("OMF-SQL-OP", op_clean),
            cls._format_move_string("OMF-SQL-STMT", meta),
            "           MOVE SPACES TO OMF-SQL-HOSTS",
        ]
        for index, name in enumerate(inputs):
            start = index * 32 + 1
            # VARCHAR groups: move TEXT only so the 32-byte slot is flat payload.
            if name in varchar_hosts:
                lines.append(f"           MOVE {name}-TEXT TO OMF-SQL-HOSTS({start}:32)")
            else:
                lines.append(f"           MOVE {name} TO OMF-SQL-HOSTS({start}:32)")
        lines.extend(
            [
                "           CALL 'OMFSQL' USING BY REFERENCE OMF-SQL-OP",
                "               BY REFERENCE OMF-SQL-STMT",
                "               BY REFERENCE SQLCA",
                "               BY REFERENCE OMF-SQL-HOSTS",
            ]
        )
        # Runtime pack_slots writes INTO/FETCH values at slot 0..out-1 as flat text.
        # DCLGEN VARCHAR groups expect LEN+TEXT — move into -TEXT and set -LEN.
        for index, name in enumerate(outputs):
            start = index * 32 + 1
            if name in varchar_hosts:
                lines.append(f"           MOVE OMF-SQL-HOSTS({start}:32) TO {name}-TEXT")
                # Keep each line <= col 72 (GnuCOBOL fixed format).
                lines.append(f"           COMPUTE {name}-LEN =")
                lines.append(f"               FUNCTION LENGTH(")
                lines.append(f"               FUNCTION TRIM({name}-TEXT))")
            else:
                lines.append(f"           MOVE OMF-SQL-HOSTS({start}:32) TO {name}")
        lines.extend(
            [
                "           IF SQLCODE = 0 AND SQLSTATE = '00000'",
                "               CONTINUE",
                "           ELSE",
                "               CONTINUE",
                f"           END-IF{dot}",
            ]
        )
        return "\n".join(lines)

    @classmethod
    def _emit_unsupported(cls, stmt: str, dot: str) -> str:
        stmt_clean = cls._clean_statement(stmt)
        # Explicit non-success (feature not supported), never fabricated success.
        return (
            f'{cls._format_move_string("OMF-SQL-OP", "UNSUPPORTED")}\n'
            f'{cls._format_move_string("OMF-SQL-STMT", stmt_clean)}\n'
            f"           MOVE -904 TO SQLCODE\n"
            f"           MOVE '0A000' TO SQLSTATE\n"
            f"           MOVE 18 TO SQLERRML\n"
            f"           MOVE 'UNSUPPORTED SQL OP' TO SQLERRMC{dot}"
        )
