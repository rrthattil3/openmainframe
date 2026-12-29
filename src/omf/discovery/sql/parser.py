"""Deterministic DB2 DDL / Schema parser for AIR model generation."""

import re
from typing import Dict, List, Optional, Tuple

from omf.transform.format import split_source_lines

from omf.model.air import Db2Table


class DdlParser:
    """Parses DB2 CREATE TABLE / INDEX DDL, DCLGEN DECLARE TABLE, and SQL embedded in JCL."""

    @classmethod
    def parse_file(cls, file_path: str) -> List[Db2Table]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_content = fp.read()
        except Exception:
            return []
        return cls.parse_text(raw_content, source=file_path)

    @classmethod
    def parse_text(cls, raw_content: str, *, source: str = "") -> List[Db2Table]:
        cleaned_sql = cls._strip_sql_comments(raw_content or "")
        tables: List[Db2Table] = []
        tables_by_name: Dict[str, Db2Table] = {}

        for raw_tname, body in cls._iter_create_table_bodies(cleaned_sql):
            schema_name = ""
            table_name = raw_tname
            if "." in raw_tname:
                schema_name, table_name = raw_tname.split(".", 1)

            columns: List[Dict[str, str]] = []
            primary_keys: List[str] = []
            for token in cls._split_tokens(body):
                token = token.strip()
                if not token:
                    continue
                pk_m = re.match(r"PRIMARY\s+KEY\s*\(\s*([^\)]+)\s*\)", token, re.IGNORECASE)
                if pk_m:
                    primary_keys.extend(k.strip().upper() for k in pk_m.group(1).split(","))
                    continue
                col_m = re.match(r"^([A-Z0-9_]+)\s+([A-Z0-9_\(\),\s]+?)(?:\s+(.*))?$", token, re.IGNORECASE)
                if col_m:
                    cname = col_m.group(1).upper()
                    ctype = re.sub(r"\s+", "", col_m.group(2).upper())
                    # Trim trailing column options that leaked into type (NOT NULL etc. handled via rest)
                    type_m = re.match(
                        r"^((?:CHAR|CHARACTER|VARCHAR|DECIMAL|DEC|NUMERIC|INTEGER|INT|"
                        r"SMALLINT|BIGINT|DATE|TIME|TIMESTAMP|FLOAT|REAL|DOUBLE|CLOB|BLOB)"
                        r"(?:\([^\)]*\))?)",
                        ctype,
                        re.IGNORECASE,
                    )
                    if type_m:
                        ctype = type_m.group(1).upper()
                    rest = (col_m.group(3) or "").upper()
                    not_null = "NOT NULL" in rest or "NOT NULL" in token.upper()
                    columns.append({"name": cname, "type": ctype, "not_null": not_null})

            table = Db2Table(
                table_name=table_name,
                schema_name=schema_name,
                source_ddl=source or None,
                columns=columns,
                primary_keys=primary_keys,
            )
            tables.append(table)
            tables_by_name[table_name] = table

        idx_pat = re.compile(
            r"CREATE\s+(UNIQUE\s+)?INDEX\s+([A-Z0-9_\.]+)\s+ON\s+([A-Z0-9_\.]+)\s*\(\s*([^\)]+)\s*\)",
            re.IGNORECASE,
        )
        for im in idx_pat.finditer(cleaned_sql):
            is_unique = bool(im.group(1))
            idx_name = im.group(2).upper()
            target_table = im.group(3).upper()
            cols = [c.strip().split()[0].upper() for c in im.group(4).split(",") if c.strip()]
            target_tname = target_table.split(".")[-1]
            idx = {"index_name": idx_name, "unique": is_unique, "columns": cols}
            if target_tname in tables_by_name:
                tables_by_name[target_tname].indexes.append(idx)
            else:
                t = Db2Table(
                    table_name=target_tname,
                    schema_name=target_table.split(".")[0] if "." in target_table else "",
                    source_ddl=source or None,
                    indexes=[idx],
                )
                tables.append(t)
                tables_by_name[target_tname] = t

        return tables

    @classmethod
    def parse_dclgen_text(cls, raw_content: str, *, source: str = "") -> List[Db2Table]:
        """Parse EXEC SQL DECLARE [schema.]TABLE (...) from DCLGEN/copybooks."""
        text = raw_content or ""
        tables: List[Db2Table] = []
        pat = re.compile(
            r"EXEC\s+SQL\s+DECLARE\s+([A-Z0-9_\.]+)\s+TABLE\s*\((.*?)\)\s*END-EXEC",
            re.IGNORECASE | re.DOTALL,
        )
        for m in pat.finditer(text):
            raw_tname = m.group(1).upper()
            body = m.group(2)
            schema_name = ""
            table_name = raw_tname
            if "." in raw_tname:
                schema_name, table_name = raw_tname.split(".", 1)
            columns: List[Dict[str, str]] = []
            for token in cls._split_tokens(body):
                token = token.strip().lstrip(",").strip()
                if not token:
                    continue
                col_m = re.match(
                    r"^([A-Z0-9_]+)\s+([A-Z0-9_\(\),\s]+?)(?:\s+(NOT\s+NULL.*))?$",
                    token,
                    re.IGNORECASE,
                )
                if not col_m:
                    continue
                cname = col_m.group(1).upper()
                ctype_raw = re.sub(r"\s+", "", col_m.group(2).upper())
                type_m = re.match(
                    r"^((?:CHAR|CHARACTER|VARCHAR|DECIMAL|DEC|NUMERIC|INTEGER|INT|"
                    r"SMALLINT|BIGINT|DATE|TIME|TIMESTAMP|FLOAT|REAL|DOUBLE|CLOB|BLOB)"
                    r"(?:\([^\)]*\))?)",
                    ctype_raw,
                    re.IGNORECASE,
                )
                ctype = type_m.group(1).upper() if type_m else ctype_raw
                not_null = "NOT NULL" in token.upper()
                columns.append({"name": cname, "type": ctype, "not_null": not_null})
            if columns:
                tables.append(
                    Db2Table(
                        table_name=table_name,
                        schema_name=schema_name,
                        source_ddl=source or None,
                        columns=columns,
                    )
                )
        return tables

    @classmethod
    def parse_jcl_or_template(cls, file_path: str) -> List[Db2Table]:
        """Extract CREATE TABLE/INDEX from JCL SYSIN or Jinja templates that embed SQL."""
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw = fp.read()
        except Exception:
            return []
        # Drop obvious JCL statement lines; keep SYSIN SQL and template SQL bodies.
        sql_lines: List[str] = []
        for line in split_source_lines(raw):
            s = line.rstrip()
            stripped = s.lstrip()
            # JCL statements start in column 1 with // or /* (except //* comments we skip)
            if stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
                continue
            # Skip DSN command lines
            upper = stripped.upper()
            if upper.startswith("DSN ") or upper.startswith("RUN ") or upper.startswith("END"):
                continue
            # Leave Jinja expressions intact; CREATE TABLE bodies in these templates are literal.
            sql_lines.append(s)
        return cls.parse_text("\n".join(sql_lines), source=file_path)

    @classmethod
    def _iter_create_table_bodies(cls, sql: str) -> List[Tuple[str, str]]:
        """Yield (qualified_name, column_body) for each CREATE TABLE with balanced parens."""
        results: List[Tuple[str, str]] = []
        for m in re.finditer(r"CREATE\s+TABLE\s+([A-Z0-9_\.]+)\s*\(", sql, re.IGNORECASE):
            name = m.group(1).upper()
            start = m.end()  # after opening '('
            depth = 1
            i = start
            while i < len(sql) and depth > 0:
                ch = sql[i]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                i += 1
            if depth != 0:
                continue
            body = sql[start : i - 1]
            results.append((name, body))
        return results

    @staticmethod
    def _strip_sql_comments(raw: str) -> str:
        cleaned_lines = []
        for line in split_source_lines(raw or ""):
            if line.strip().startswith("--"):
                continue
            if "--" in line:
                line = line[: line.find("--")]
            cleaned_lines.append(line)
        return "\n".join(cleaned_lines)

    @staticmethod
    def _split_tokens(text: str) -> List[str]:
        tokens = []
        current = []
        depth = 0
        for ch in text:
            if ch == "(":
                depth += 1
                current.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                current.append(ch)
            elif ch == "," and depth == 0:
                tokens.append("".join(current))
                current = []
            else:
                current.append(ch)
        if current:
            tokens.append("".join(current))
        return tokens

