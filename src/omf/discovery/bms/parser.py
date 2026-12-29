"""Deterministic BMS parser and symbolic map / schema generator."""

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from omf.model.air import BmsField, BmsMap, BmsMapSet


class BmsParser:
    """Parses DFHMSD, DFHMDI, DFHMDF macros and generates symbolic copybooks and screen schemas."""

    @classmethod
    def parse_file(cls, file_path: str) -> Optional[BmsMapSet]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_lines = fp.readlines()
        except Exception:
            return None

        # Assemble continuation lines (lines ending with '-' or ending before col 72 with space continuation)
        logical_statements: List[Tuple[str, str]] = []  # (label, statement_body)
        current_label = ""
        current_body = ""
        # Set when the previous line was continued by a non-blank column 72
        # (assembler fixed format): the next line resumes at column 16.
        fixed_cont = False

        for line in raw_lines:
            line_str = line.rstrip("\r\n")
            if not line_str or line_str.startswith("*"):
                fixed_cont = False
                continue

            # Assembler fixed format: columns 1-71 are the statement, a
            # non-blank column 72 continues it, 73-80 are sequence numbers.
            if len(line_str) >= 72 and re.fullmatch(r"[0-9 ]*", line_str[72:80]):
                in_quote = (current_body.count("'") % 2 == 1) if fixed_cont else False
                if fixed_cont and current_body:
                    piece = line_str[15:71]
                    current_body += piece if in_quote else piece.lstrip()
                    if line_str[71] == " ":
                        current_body = current_body.rstrip()
                    fixed_cont = line_str[71] != " "
                    continue
                if line_str[71] != " ":
                    m = re.match(r"^([A-Z0-9#@\$]+)?\s+(DFHMSD|DFHMDI|DFHMDF)\b(.*)", line_str[:71], re.IGNORECASE)
                    if m:
                        if current_body:
                            logical_statements.append((current_label, current_body))
                        current_label = (m.group(1) or "").strip().upper()
                        params = m.group(3)
                        # Keep trailing blanks only when a quoted literal runs on.
                        if params.count("'") % 2 == 0:
                            params = params.rstrip()
                        current_body = f"{m.group(2).upper()} {params.lstrip()}"
                        fixed_cont = True
                        continue
                line_str = line_str[:71]
            elif fixed_cont and current_body and len(line_str) > 15:
                # Short final continuation line (no sequence columns).
                in_quote = current_body.count("'") % 2 == 1
                piece = line_str[15:]
                current_body += piece.rstrip() if in_quote else piece.strip()
                fixed_cont = False
                continue
            fixed_cont = False

            # Strip continuation characters at column 72 or end of line
            is_cont = False
            if line_str.rstrip().endswith("-"):
                is_cont = True
                line_body = line_str.rstrip()[:-1].rstrip()
            else:
                line_body = line_str.rstrip()

            # Check if this line starts a new macro statement
            # Form: [LABEL] DFHMSD/DFHMDI/DFHMDF [PARAMS]
            m = re.match(r"^([A-Z0-9#@\$]+)?\s+(DFHMSD|DFHMDI|DFHMDF)\b(.*)", line_body, re.IGNORECASE)
            if m:
                if current_body:
                    logical_statements.append((current_label, current_body))
                current_label = (m.group(1) or "").strip().upper()
                macro = m.group(2).upper()
                params = m.group(3).strip()
                current_body = f"{macro} {params}"
            else:
                # Continuation
                if current_body:
                    current_body += " " + line_body.strip()

        if current_body:
            logical_statements.append((current_label, current_body))

        mapset_name = os.path.splitext(os.path.basename(file_path))[0].upper()
        maps: List[BmsMap] = []
        current_map: Optional[BmsMap] = None
        # Symbolic-map attribute bytes exist only with DSATTS= or EXTATT=YES
        # (MAPATTS / EXTATT=MAPONLY affect the physical map only).
        mapset_dsatts = False
        map_dsatts: Dict[str, bool] = {}

        for label, body in logical_statements:
            macro_m = re.match(r"^(DFHMSD|DFHMDI|DFHMDF)\b(.*)", body, re.IGNORECASE)
            if not macro_m:
                continue

            macro = macro_m.group(1).upper()
            params = macro_m.group(2)

            if macro == "DFHMSD":
                if label and label != mapset_name:
                    mapset_name = label
                if cls._declares_symbolic_attrs(params):
                    mapset_dsatts = True

            elif macro == "DFHMDI":
                map_name = (label or f"MAP{len(maps)+1}").upper()
                lines = 24
                cols = 80
                size_m = re.search(r"\bSIZE\s*=\s*\(\s*([0-9]+)\s*,\s*([0-9]+)\s*\)", params, re.IGNORECASE)
                if size_m:
                    lines = int(size_m.group(1))
                    cols = int(size_m.group(2))
                current_map = BmsMap(name=map_name, lines=lines, columns=cols)
                map_dsatts[map_name] = cls._declares_symbolic_attrs(params)
                maps.append(current_map)

            elif macro == "DFHMDF" and current_map is not None:
                field_name = label if label else None

                pos_m = re.search(r"\bPOS\s*=\s*\(\s*([0-9]+)\s*,\s*([0-9]+)\s*\)", params, re.IGNORECASE)
                line_pos = int(pos_m.group(1)) if pos_m else 1
                col_pos = int(pos_m.group(2)) if pos_m else 1

                len_m = re.search(r"\bLENGTH\s*=\s*([0-9]+)", params, re.IGNORECASE)
                flen = int(len_m.group(1)) if len_m else 1

                # Assembler literal: '' inside the quotes stands for one quote.
                init_m = re.search(r"\bINITIAL\s*=\s*(?:'((?:[^']|'')*)'|\"([^\"]*)\")", params, re.IGNORECASE)
                if init_m:
                    init_text = init_m.group(1).replace("''", "'") if init_m.group(1) is not None else init_m.group(2)
                else:
                    init_text = None

                color_m = re.search(r"\bCOLOR\s*=\s*([A-Z]+)", params, re.IGNORECASE)
                color = color_m.group(1).upper() if color_m else "DEFAULT"

                attr_str = ""
                attr_m = re.search(r"\bATTRB\s*=\s*(?:\(([^\)]+)\)|([A-Z]+))", params, re.IGNORECASE)
                if attr_m:
                    attr_str = (attr_m.group(1) or attr_m.group(2) or "").upper()

                attr_tokens = {t.strip() for t in re.split(r"[\s,]+", attr_str) if t.strip()}
                attr_skip = "ASKIP" in attr_tokens
                attr_unprot = "UNPROT" in attr_tokens
                attr_prot = ("PROT" in attr_tokens or attr_skip) and not attr_unprot
                attr_num = "NUM" in attr_tokens
                attr_fset = "FSET" in attr_tokens
                attr_bright = "BRT" in attr_tokens
                attr_dark = "DRK" in attr_tokens

                occurs = 1
                occurs_m = re.search(r"\bOCCURS\s*=\s*([0-9]+)", params, re.IGNORECASE)
                if occurs_m:
                    occurs = max(1, int(occurs_m.group(1)))

                current_map.fields.append(
                    BmsField(
                        name=field_name,
                        line=line_pos,
                        column=col_pos,
                        length=flen,
                        initial_text=init_text,
                        attr_skip=attr_skip,
                        attr_prot=attr_prot,
                        attr_num=attr_num,
                        attr_fset=attr_fset,
                        attr_bright=attr_bright,
                        attr_dark=attr_dark,
                        color=color,
                        occurs=occurs,
                    )
                )

        # Standard IBM symbolic layout without DSATTS: L(2) + F/A(1) + data.
        for bms_map in maps:
            if mapset_dsatts or map_dsatts.get(bms_map.name):
                continue
            bms_map.data_offset = 3
            bms_map.block_overhead = 3
            for fld in bms_map.fields:
                fld.data_offset = 3
                fld.block_overhead = 3

        return BmsMapSet(name=mapset_name, source_file=str(file_path), maps=maps)

    @staticmethod
    def _declares_symbolic_attrs(params: str) -> bool:
        """True when DFHMSD/DFHMDI params add attribute bytes to the symbolic map."""
        return bool(
            re.search(r"\bDSATTS\s*=", params or "", re.IGNORECASE)
            or re.search(r"\bEXTATT\s*=\s*YES\b", params or "", re.IGNORECASE)
        )

    @classmethod
    def looks_like_symbolic_map(cls, text: str) -> bool:
        """True when text looks like a BMS symbolic map DSECT (mapI + mapO REDEFINES)."""
        if not text:
            return False
        has_input = re.search(
            r"^\s*01\s+([A-Z0-9#@$+\-]+)\s*I\s*\.",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if not has_input:
            return False
        base = has_input.group(1)
        has_output = re.search(
            rf"^\s*01\s+{re.escape(base)}\s*O\s+REDEFINES\s+{re.escape(base)}\s*I\s*\.",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        has_prefix = re.search(r"FILLER\s+PIC(?:TURE)?\s+X\s*\(\s*12\s*\)", text, re.IGNORECASE)
        return bool(has_output and has_prefix)

    @classmethod
    def parse_symbolic_copybook(cls, file_path: str) -> Optional[BmsMapSet]:
        """Parse a BMS symbolic map copybook into map/field metadata.

        Derives map/field names, PIC lengths, order, and buffer layout (data offset).
        Does **not** invent POS, INITIAL literals, or ATTRB — positions use a
        documented sequential placeholder layout for terminal display of named values.
        """
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                text = fp.read()
        except Exception:
            return None
        if not cls.looks_like_symbolic_map(text):
            return None

        mapset_name = os.path.splitext(os.path.basename(file_path))[0].upper()
        # Prefer stem without trailing M when it matches map names (e.g. PDA001M → PDA001M).
        input_m = re.search(
            r"^\s*01\s+([A-Z0-9#@$+\-]+)\s*I\s*\.",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if not input_m:
            return None
        map_name = input_m.group(1).upper()

        # Slice the input DSECT (between 01 mapI and 01 mapO).
        out_m = re.search(
            rf"^\s*01\s+{re.escape(map_name)}\s*O\s+REDEFINES",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        input_region = text[input_m.end() : out_m.start()] if out_m else text[input_m.end() :]
        output_region = text[out_m.end() :] if out_m else ""

        fields, data_offset, block_overhead = cls._parse_symbolic_fields(
            input_region, output_region
        )
        if not fields:
            return None

        # Sequential placeholder layout: one named field per row, column 1.
        # Not physical 3270 POS — symbolic-only maps lack evidenced positions.
        placeholder_fields: List[BmsField] = []
        for idx, f in enumerate(fields):
            row = (idx % 24) + 1
            placeholder_fields.append(
                BmsField(
                    name=f["name"],
                    line=row,
                    column=1,
                    length=f["length"],
                    initial_text=None,
                    attr_prot=False,  # ATTRB unknown; allow edit of named data fields
                    attr_skip=False,
                    occurs=f.get("occurs", 1),
                    data_offset=data_offset,
                    block_overhead=block_overhead,
                )
            )

        bms_map = BmsMap(
            name=map_name,
            lines=24,
            columns=80,
            fields=placeholder_fields,
            symbolic_only=True,
            data_offset=data_offset,
            block_overhead=block_overhead,
        )
        return BmsMapSet(
            name=mapset_name,
            source_file=str(file_path),
            maps=[bms_map],
            symbolic_only=True,
        )

    @classmethod
    def _parse_symbolic_fields(
        cls, input_region: str, output_region: str
    ) -> Tuple[List[Dict], int, int]:
        """Extract named fields and detect data_offset / block_overhead.

        Returns (fields, data_offset, block_overhead) where:
        - OMF overlay: data@3, overhead 5 (L+A+I+C+H)
        - DSATTS FILLER X(2): data@5, overhead 5 (L+F+FILLER2+I)
        - CardDemo-style FILLER X(4): data@7, overhead 7 (L+F+FILLER4+I)
        """
        # Input field names from *I PIC X(n) [OCCURS m]
        input_fields: List[Dict] = []
        for m in re.finditer(
            r"^\s*\d{2}\s+([A-Z0-9#@$+\-]+)\s*I\s+PIC(?:TURE)?\s+X\s*\(\s*(\d+)\s*\)"
            r"(?:\s+OCCURS\s+(\d+)\s+TIMES)?",
            input_region,
            re.IGNORECASE | re.MULTILINE,
        ):
            name = m.group(1).upper()
            length = int(m.group(2))
            occurs = int(m.group(3)) if m.group(3) else 1
            input_fields.append({"name": name, "length": length, "occurs": occurs})

        if not input_fields and output_region:
            # Fall back to output *O names if input region lacked them
            for m in re.finditer(
                r"^\s*\d{2}\s+([A-Z0-9#@$+\-]+)\s*O\s+PIC(?:TURE)?\s+X\s*\(\s*(\d+)\s*\)"
                r"(?:\s+OCCURS\s+(\d+)\s+TIMES)?",
                output_region,
                re.IGNORECASE | re.MULTILINE,
            ):
                name = m.group(1).upper()
                length = int(m.group(2))
                occurs = int(m.group(3)) if m.group(3) else 1
                input_fields.append({"name": name, "length": length, "occurs": occurs})

        def _attr_then_filler(n: int) -> str:
            return (
                r"(?:[A-Z0-9#@$+\-]+\s*[AF]\s+PIC(?:TURE)?\s+X|"
                r"FILLER\s+REDEFINES\s+[A-Z0-9#@$+\-]+\s*[AF]).{0,120}?"
                rf"FILLER\s+PIC(?:TURE)?\s+X\s*\(\s*{n}\s*\).{{0,80}}?"
                r"[A-Z0-9#@$+\-]+\s*I\s+PIC"
            )

        # CardDemo / extended DSATTS: L+F+FILLER(4)+I
        filler4 = bool(
            re.search(_attr_then_filler(4), input_region, re.IGNORECASE | re.DOTALL)
        )
        # Classic DSATTS: L+F+FILLER(2)+I
        filler2 = bool(
            re.search(_attr_then_filler(2), input_region, re.IGNORECASE | re.DOTALL)
        )
        # Output-only hints when input filler size was not found.
        out_hint_offset = None
        if not filler4 and not filler2 and output_region:
            # CardDemo: FILLER X(3) then C+P+H+V+O → input side is 7+n
            if re.search(
                r"FILLER\s+PIC(?:TURE)?\s+X\s*\(\s*3\s*\).{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*C\s+PIC(?:TURE)?\s+X.{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*P\s+PIC(?:TURE)?\s+X.{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*H\s+PIC(?:TURE)?\s+X.{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*V\s+PIC(?:TURE)?\s+X.{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*O\s+PIC",
                output_region,
                re.IGNORECASE | re.DOTALL,
            ):
                out_hint_offset = 7
            elif re.search(
                r"FILLER\s+PIC(?:TURE)?\s+X\s*\(\s*3\s*\).{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*C\s+PIC(?:TURE)?\s+X.{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*H\s+PIC(?:TURE)?\s+X.{0,80}?"
                r"[A-Z0-9#@$+\-]+\s*O\s+PIC",
                output_region,
                re.IGNORECASE | re.DOTALL,
            ):
                out_hint_offset = 5

        if filler4 or out_hint_offset == 7:
            data_offset, block_overhead = 7, 7
        elif filler2 or out_hint_offset == 5:
            data_offset, block_overhead = 5, 5
        else:
            data_offset, block_overhead = 3, 5
            # Standard IBM DSECT without DSATTS: mapO is FILLER X(3) + O only, no
            # trailing C/H attribute bytes, so each block is L(2)+F/A(1)+data.
            if output_region and re.search(
                r"FILLER\s+PIC(?:TURE)?\s+X\s*\(\s*3\s*\)", output_region, re.IGNORECASE
            ) and not re.search(
                r"^\s*\d{2}\s+[A-Z0-9#@$+\-]+\s*[CH]\s+PIC(?:TURE)?\s+X\b",
                output_region,
                re.IGNORECASE | re.MULTILINE,
            ):
                block_overhead = 3
        return input_fields, data_offset, block_overhead

    @classmethod
    def generate_symbolic_copybook(cls, mapset: BmsMapSet) -> str:
        """Generates standard COBOL symbolic map copybook (.cpy)."""
        lines = [
            f"      *================================================================*",
            f"      *  OMF GENERATED BMS SYMBOLIC MAP FOR MAPSET {mapset.name}",
            f"      *================================================================*",
        ]

        for bms_map in mapset.maps:
            mname = bms_map.name
            lines.append(f"       01  {mname}I.")
            lines.append(f"           02  FILLER PIC X(12).")

            named_fields = [f for f in bms_map.fields if f.name]
            if int(getattr(bms_map, "block_overhead", 5) or 5) == 3:
                # Standard IBM layout (no DSATTS): L, A, I / FILLER(3), O.
                for f in named_fields:
                    fn = f.name
                    occ = cls._occurs_clause(getattr(f, "occurs", 1))
                    lines.append(f"           02  {fn}L    COMP  PIC  S9(4){occ}.")
                    lines.append(f"           02  {fn}A    PICTURE X{occ}.")
                    lines.append(f"           02  {fn}I  PIC X({f.length}){occ}.")
                lines.append(f"       01  {mname}O REDEFINES {mname}I.")
                lines.append(f"           02  FILLER PIC X(12).")
                for f in named_fields:
                    fn = f.name
                    occ = cls._occurs_clause(getattr(f, "occurs", 1))
                    lines.append(f"           02  FILLER PICTURE X(3){occ}.")
                    lines.append(f"           02  {fn}O  PIC X({f.length}){occ}.")
                continue
            for f in named_fields:
                fn = f.name
                flen = f.length
                occ = cls._occurs_clause(getattr(f, "occurs", 1))
                # 3+n base (L+A+I) + 2 extended attrs (C,H) = 5+n, overlay-compatible with output.
                # C/H are named only in output to avoid ambiguous unqualified references.
                lines.append(f"           02  {fn}L    COMP  PIC  S9(4){occ}.")
                lines.append(f"           02  {fn}A    PICTURE X{occ}.")
                lines.append(f"           02  {fn}I  PIC X({flen}){occ}.")
                lines.append(f"           02  FILLER PICTURE X{occ}.")
                lines.append(f"           02  FILLER PICTURE X{occ}.")

            lines.append(f"       01  {mname}O REDEFINES {mname}I.")
            lines.append(f"           02  FILLER PIC X(12).")
            for f in named_fields:
                fn = f.name
                flen = f.length
                occ = cls._occurs_clause(getattr(f, "occurs", 1))
                # filler(3) overlays L+A; O overlays I; C/H overlay extended attrs.
                lines.append(f"           02  FILLER PICTURE X(3){occ}.")
                lines.append(f"           02  {fn}O  PIC X({flen}){occ}.")
                lines.append(f"           02  {fn}C    PICTURE X{occ}.")
                lines.append(f"           02  {fn}H    PICTURE X{occ}.")

        return "\n".join(lines) + "\n"

    @staticmethod
    def _occurs_clause(occurs: int) -> str:
        """Emit an OCCURS clause only when the BMS field repeats."""
        try:
            n = int(occurs or 1)
        except (TypeError, ValueError):
            n = 1
        if n > 1:
            return f" OCCURS {n} TIMES"
        return ""
