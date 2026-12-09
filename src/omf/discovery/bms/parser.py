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

        for line in raw_lines:
            line_str = line.rstrip("\r\n")
            if not line_str or line_str.startswith("*"):
                continue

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

        # If no BMS macros found, try synthesizing from symbolic map copybook.
        if not logical_statements:
            sym = cls.parse_symbolic_map_copybook(file_path)
            if sym:
                return sym

        for label, body in logical_statements:
            macro_m = re.match(r"^(DFHMSD|DFHMDI|DFHMDF)\b(.*)", body, re.IGNORECASE)
            if not macro_m:
                continue

            macro = macro_m.group(1).upper()
            params = macro_m.group(2)

            if macro == "DFHMSD":
                if label and label != mapset_name:
                    mapset_name = label

            elif macro == "DFHMDI":
                map_name = (label or f"MAP{len(maps)+1}").upper()
                lines = 24
                cols = 80
                size_m = re.search(r"\bSIZE\s*=\s*\(\s*([0-9]+)\s*,\s*([0-9]+)\s*\)", params, re.IGNORECASE)
                if size_m:
                    lines = int(size_m.group(1))
                    cols = int(size_m.group(2))
                current_map = BmsMap(name=map_name, lines=lines, columns=cols)
                maps.append(current_map)

            elif macro == "DFHMDF" and current_map is not None:
                field_name = label if label else None

                pos_m = re.search(r"\bPOS\s*=\s*\(\s*([0-9]+)\s*,\s*([0-9]+)\s*\)", params, re.IGNORECASE)
                line_pos = int(pos_m.group(1)) if pos_m else 1
                col_pos = int(pos_m.group(2)) if pos_m else 1

                len_m = re.search(r"\bLENGTH\s*=\s*([0-9]+)", params, re.IGNORECASE)
                flen = int(len_m.group(1)) if len_m else 1

                init_m = re.search(r"\bINITIAL\s*=\s*[\x27\x22]([^\x27\x22]*)[\x27\x22]", params, re.IGNORECASE)
                init_text = init_m.group(1) if init_m else None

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

        return BmsMapSet(name=mapset_name, source_file=str(file_path), maps=maps)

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

    @classmethod
    def parse_symbolic_map_copybook(cls, file_path: str) -> Optional[BmsMapSet]:
        """Synthesize a renderable BmsMapSet from a BMS symbolic copybook."""
        try:
            raw = Path(file_path).read_text(encoding="latin-1", errors="ignore")
        except Exception:
            return None
        if "PIC" not in raw.upper():
            return None
        lines = raw.splitlines()
        group_re = re.compile(r"^\s*01\s+([A-Z0-9#@$-]+)\s*\.?", re.IGNORECASE)
        field_re = re.compile(
            r"^\s*(0[2-9]|[1-4][0-9]|77)\s+([A-Z0-9#@$-]+)\s+(?:REDEFINES\s+\S+\s+)?(?:COMP(?:-[1-5])?\s+)?PIC(?:TURE)?\s+([XS9()V]+)\s*\.?",
            re.IGNORECASE,
        )
        groups = {}
        cur = None
        for line in lines:
            code = line[6:] if len(line) > 7 else line
            gm = group_re.match(code)
            if gm:
                cur = gm.group(1).upper()
                groups.setdefault(cur, [])
                continue
            if cur is None:
                continue
            fm = field_re.match(code)
            if fm:
                name = fm.group(2).upper()
                pic = fm.group(3).upper()
                if name != "FILLER":
                    groups[cur].append((name, pic))

        base = None
        for name in groups:
            if name.endswith("O"):
                base = name[:-1]
                break
        if not base:
            for name in groups:
                if name.endswith("I"):
                    base = name[:-1]
                    break
        if not base:
            return None

        out_fields = groups.get(base + "O", [])
        in_fields = groups.get(base + "I", [])
        src_fields = out_fields or in_fields
        if not src_fields:
            return None

        def pic_len(pic: str) -> int:
            total = 0
            for n in re.findall(r"[XS9]\((\d+)\)|([XS9])", pic.upper()):
                total += int(n[0]) if n[0] else 1
            return total or 1

        bms_fields = []
        row = 1
        col_label = 2
        col_val = 24
        max_row = 22
        seen = set()
        for (name, pic) in src_fields:
            if name.endswith(("L", "F", "A")) or name in seen:
                continue
            seen.add(name)
            ln = max(1, min(pic_len(pic), 55))
            label = name[:-1] if name.endswith(("I", "O")) and len(name) > 1 else name
            if row <= max_row:
                bms_fields.append(BmsField(name=None, line=row, column=col_label, length=min(len(label), 20), initial_text=label[:20], attr_prot=True, attr_skip=True, color="CYAN"))
                bms_fields.append(BmsField(name=name, line=row, column=col_val, length=ln, initial_text=None, attr_prot=name.endswith("O"), color="GREEN"))
                row += 1
            else:
                bms_fields.append(BmsField(name=name, line=max_row, column=col_val, length=ln, initial_text=None, attr_prot=name.endswith("O"), color="GREEN"))

        for (name, pic) in in_fields:
            if name.endswith(("L", "F", "A")) or name in seen:
                continue
            seen.add(name)
            ln = max(1, min(pic_len(pic), 55))
            label = name[:-1] if name.endswith(("I", "O")) and len(name) > 1 else name
            r = min(row, max_row)
            bms_fields.append(BmsField(name=None, line=r, column=col_label, length=min(len(label), 20), initial_text=label[:20], attr_prot=True, attr_skip=True, color="CYAN"))
            bms_fields.append(BmsField(name=name, line=r, column=col_val, length=ln, initial_text=None, attr_prot=False, color="GREEN"))
            row += 1

        bms_map = BmsMap(name=base, lines=24, columns=80, fields=bms_fields)
        mapset_name = os.path.splitext(os.path.basename(file_path))[0].upper()
        mset = BmsMapSet(name=mapset_name, source_file=file_path, maps=[bms_map])
        try:
            mset.generated_copybook = cls.generate_symbolic_copybook(mset)
        except Exception:
            mset.generated_copybook = None
        return mset
