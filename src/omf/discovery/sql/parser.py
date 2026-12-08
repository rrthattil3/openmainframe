"""Deterministic DB2 DDL / Schema parser for AIR model generation."""

import os
import re
from pathlib import Path
from typing import Dict, List, Optional

from omf.model.air import Db2Table


class DdlParser:
    """Parses DB2 CREATE TABLE and CREATE INDEX DDL files."""

    @classmethod
    def parse_file(cls, file_path: str) -> List[Db2Table]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_content = fp.read()
        except Exception:
            return []

        # Remove SQL comments
        cleaned_lines = []
        for line in raw_content.splitlines():
            line_str = line.strip()
            if line_str.startswith("--"):
                continue
            cleaned_lines.append(line)
        cleaned_sql = "\n".join(cleaned_lines)

        tables: List[Db2Table] = []

        # Match CREATE TABLE statements
        table_pat = re.compile(
            r"CREATE\s+TABLE\s+([A-Z0-9_\.]+)\s*\((.*?)\)\s*;",
            re.IGNORECASE | re.DOTALL,
        )

        for tm in table_pat.finditer(cleaned_sql):
            raw_tname = tm.group(1).upper()
            body = tm.group(2)

            schema_name = ""
            table_name = raw_tname
            if "." in raw_tname:
                parts = raw_tname.split(".", 1)
                schema_name = parts[0]
                table_name = parts[1]

            columns: List[Dict[str, str]] = []
            primary_keys: List[str] = []

            # Split columns by comma outside parentheses
            col_tokens = cls._split_tokens(body)
            for token in col_tokens:
                token = token.strip()
                if not token:
                    continue

                # Primary key clause
                pk_m = re.match(r"PRIMARY\s+KEY\s*\(\s*([^\)]+)\s*\)", token, re.IGNORECASE)
                if pk_m:
                    pks = [k.strip().upper() for k in pk_m.group(1).split(",")]
                    primary_keys.extend(pks)
                    continue

                # Column definition: NAME TYPE [NOT NULL]
                col_m = re.match(r"^([A-Z0-9_]+)\s+([A-Z0-9_\(\),]+)(.*)", token, re.IGNORECASE)
                if col_m:
                    cname = col_m.group(1).upper()
                    ctype = col_m.group(2).upper()
                    rest = col_m.group(3).upper()
                    not_null = "NOT NULL" in rest
                    columns.append({"name": cname, "type": ctype, "not_null": not_null})

            tables.append(
                Db2Table(
                    table_name=table_name,
                    schema_name=schema_name,
                    source_ddl=file_path,
                    columns=columns,
                    primary_keys=primary_keys,
                )
            )

        # Match CREATE [UNIQUE] INDEX statements
        idx_pat = re.compile(
            r"CREATE\s+(UNIQUE\s+)?INDEX\s+([A-Z0-9_\.]+)\s+ON\s+([A-Z0-9_\.]+)\s*\(\s*([^\)]+)\s*\)",
            re.IGNORECASE,
        )
        for im in idx_pat.finditer(cleaned_sql):
            is_unique = bool(im.group(1))
            idx_name = im.group(2).upper()
            target_table = im.group(3).upper()
            cols_str = im.group(4)
            cols = [c.strip().split()[0].upper() for c in cols_str.split(",")]

            # Find table or create partial table record
            target_tname = target_table.split(".")[-1]
            found = False
            for t in tables:
                if t.table_name == target_tname:
                    t.indexes.append({"index_name": idx_name, "unique": is_unique, "columns": cols})
                    found = True
                    break
            if not found:
                tables.append(
                    Db2Table(
                        table_name=target_tname,
                        schema_name=target_table.split(".")[0] if "." in target_table else "",
                        source_ddl=file_path,
                        indexes=[{"index_name": idx_name, "unique": is_unique, "columns": cols}],
                    )
                )

        return tables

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

