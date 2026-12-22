"""Deterministic BMS parser and symbolic map / schema generator."""

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

        # Assemble continuation lines.
        # Assembler source format: statement in columns 1-71, a non-blank column 72
        # marks continuation, columns 73-80 are sequence numbers. Continuation lines
        # resume at column 16; a literal left open at column 71 continues exactly there.
        logical_statements: List[Tuple[str, str]] = []  # (label, statement_body)
        diagnostics: List[Dict[str, Any]] = []
        current_label = ""
        current_body = ""
        col72_cont = False
        cur_line_body = ""

        def _open_quote(text: str) -> bool:
            # BMS literals use apostrophes; '' inside a literal is one apostrophe.
            return text.replace("''", "").count("'") % 2 == 1

        for line in raw_lines:
            line_str = line.rstrip("\r\n")
            if not line_str or line_str.startswith("*"):
                continue

            col72_prev = col72_cont
            prev_line_body = cur_line_body
            # Col 72 (index 71) is continuation marker in standard assembler format.
            # Treat as continuation only when cols 73-80 look like a sequence field,
            # so long free-form BMS operand lines are not truncated.
            c72 = line_str[71] if len(line_str) >= 72 else " "
            tail = line_str[72:] if len(line_str) > 72 else ""
            tail_seq = tail[:8]
            tail_is_seq = (tail_seq == "" or all(ch.isdigit() or ch == " " for ch in tail_seq)) and tail[8:].strip() == ""
            col72_cont = (c72 not in (" ", "'", '"')) and tail_is_seq
            # Some sources put continuation marker (X/-/+) in col 73 (index 72).
            if not col72_cont and len(line_str) > 72 and line_str[72] in ("X", "x", "-", "+") and c72 == " ":
                col72_cont = True
            if col72_cont:
                # drop continuation marker + sequence area
                line_body = line_str[:71]
            elif len(line_str) > 72 and c72 == " " and tail_is_seq:
                # Fixed-format, no continuation: drop sequence cols 73-80.
                line_body = line_str[:72]
            else:
                line_body = line_str
            # Older inputs mark continuation with a trailing '-' instead.
            if not col72_cont and line_body.rstrip().endswith("-") and not _open_quote(current_body + line_body):
                line_body = line_body.rstrip()[:-1]
                col72_cont = True

            cur_line_body = line_body

            # Check if this line starts a new macro statement
            # Form: [LABEL] DFHMSD/DFHMDI/DFHMDF [PARAMS]
            m = re.match(r"^([A-Z0-9#@\$]+)?\s+(DFHMSD|DFHMDI|DFHMDF)\b(.*)", line_body, re.IGNORECASE)
            if m:
                if current_body:
                    logical_statements.append((current_label, current_body))
                current_label = (m.group(1) or "").strip().upper()
                macro = m.group(2).upper()
                params = m.group(3).lstrip()
                if not _open_quote(params):
                    params = params.rstrip()
                current_body = f"{macro} {params}"
            else:
                # Continuation
                if current_body:
                    standard = len(line_body) > 15 and not line_body[:15].strip()
                    if _open_quote(current_body):
                        piece = line_body[15:] if standard else line_body.lstrip()
                        current_body += piece if _open_quote(current_body + piece) else piece.rstrip()
                    elif standard and col72_prev:
                        prev = prev_line_body.rstrip()
                        if prev.endswith(",") or len(prev) >= 71:
                            # Operands continue at column 16, joined with no blank.
                            piece = line_body[15:].lstrip()
                            body = current_body.rstrip()
                            # A literal opened on this line and continued keeps its blanks.
                            current_body = body + (piece if _open_quote(body + piece) else piece.rstrip())
                        else:
                            diagnostics.append({
                                "kind": "bms.continuation_comment",
                                "severity": "warning",
                                "line": None,
                                "message": "Continuation line treated as comment (operand field ended before column 71).",
                                "source_file": str(file_path),
                            })
                    else:
                        current_body += " " + line_body.strip()

        if current_body:
            logical_statements.append((current_label, current_body))

        mapset_name = os.path.splitext(os.path.basename(file_path))[0].upper()
        base_name: Optional[str] = None
        mapset_tioapfx: Optional[bool] = None
        mapset_storage: Optional[str] = None
        mapset_dsatts: List[str] = []
        mapset_has_symbolic_attrs: Optional[bool] = None
        maps: List[BmsMap] = []
        current_map: Optional[BmsMap] = None

        def _parse_attr_list(params: str, kw: str) -> Optional[List[str]]:
            m = re.search(rf"\b{kw}\s*=\s*\(([^)]*)\)", params or "", re.IGNORECASE)
            if m:
                raw = m.group(1)
            else:
                m = re.search(rf"\b{kw}\s*=\s*([A-Z]+)\b", params or "", re.IGNORECASE)
                if not m:
                    return None
                raw = m.group(1)
            vals = [v.strip().upper() for v in re.split(r"[\s,]+", raw) if v.strip()]
            return vals

        def _dsatts_from_params(params: str) -> Tuple[Optional[List[str]], bool, Optional[str]]:
            """Return (dsatts_list_or_None, extatt_maponly_seen, extatt_value)."""
            ds = _parse_attr_list(params, "DSATTS")
            ext = re.search(r"\bEXTATT\s*=\s*(YES|NO|MAPONLY)\b", params or "", re.IGNORECASE)
            extatt = ext.group(1).upper() if ext else None
            if ds is not None:
                return ds, extatt == "MAPONLY", extatt
            if extatt == "YES":
                # EXTATT=YES implies DSATTS defaults (COLOR,HILIGHT,PS,VALIDN) per IBM docs.
                return ["COLOR", "HILIGHT", "PS", "VALIDN"], False, extatt
            if extatt == "MAPONLY":
                # MAPATTS/MAPONLY affect physical map only; no symbolic DSATTS bytes.
                return [], True, extatt
            if extatt == "NO":
                return [], False, extatt
            return None, False, extatt

        for label, body in logical_statements:
            macro_m = re.match(r"^(DFHMSD|DFHMDI|DFHMDF)\b(.*)", body, re.IGNORECASE)
            if not macro_m:
                continue

            macro = macro_m.group(1).upper()
            params = macro_m.group(2)

            if macro == "DFHMSD":
                if label and label != mapset_name:
                    mapset_name = label
                base_m = re.search(r"\bBASE\s*=\s*([A-Z0-9#@$-]+)", params, re.IGNORECASE)
                if base_m:
                    base_name = base_m.group(1).upper()
                storage_m = re.search(r"\bSTORAGE\s*=\s*([A-Z0-9#@$-]+)", params, re.IGNORECASE)
                if storage_m:
                    mapset_storage = storage_m.group(1).upper()
                tio_m = re.search(r"\bTIOAPFX\s*=\s*(YES|NO)\b", params, re.IGNORECASE)
                if tio_m:
                    mapset_tioapfx = tio_m.group(1).upper() == "YES"
                ds, maponly, extatt = _dsatts_from_params(params)
                if ds is not None:
                    mapset_dsatts = ds
                    # Symbolic attrs exist only when DSATTS is declared or EXTATT=YES.
                    mapset_has_symbolic_attrs = bool(ds) and (extatt == "YES" or re.search(r"\bDSATTS\s*=", params or "", re.IGNORECASE) is not None)
                    # EXTATT=MAPONLY/NO means no symbolic DSATTS bytes.
                    if maponly or extatt in ("MAPONLY", "NO"):
                        mapset_has_symbolic_attrs = False
                if maponly:
                    diagnostics.append({
                        "kind": "bms.extatt_maponly",
                        "severity": "info",
                        "mapset": mapset_name,
                        "message": "EXTATT=MAPONLY/MAPATTS-only detected; symbolic map gets no DSATTS attribute fields.",
                        "source_file": str(file_path),
                    })


            elif macro == "DFHMDI":
                map_name = (label or f"MAP{len(maps)+1}").upper()
                lines = 24
                cols = 80
                size_m = re.search(r"\bSIZE\s*=\s*\(\s*([0-9]+)\s*,\s*([0-9]+)\s*\)", params, re.IGNORECASE)
                if size_m:
                    lines = int(size_m.group(1))
                    cols = int(size_m.group(2))
                map_tioapfx = None
                tio_m = re.search(r"\bTIOAPFX\s*=\s*(YES|NO)\b", params, re.IGNORECASE)
                if tio_m:
                    map_tioapfx = tio_m.group(1).upper() == "YES"
                ds, maponly, extatt = _dsatts_from_params(params)
                effective_dsatts = list(mapset_dsatts) if ds is None else list(ds)
                # Symbolic attrs exist only with DSATTS= or EXTATT=YES (IBM BMS).
                # MAPATTS/MAPONLY affect physical map only.
                has_symbolic_attrs = mapset_has_symbolic_attrs
                if ds is not None or extatt is not None:
                    if maponly or extatt in ("MAPONLY", "NO"):
                        has_symbolic_attrs = False
                        effective_dsatts = []
                    elif re.search(r"\bDSATTS\s*=", params or "", re.IGNORECASE) or extatt == "YES":
                        has_symbolic_attrs = True
                    else:
                        has_symbolic_attrs = bool(effective_dsatts)
                if has_symbolic_attrs is None:
                    # No DSATTS/EXTATT evidence found -> no symbolic attribute bytes (A14).
                    has_symbolic_attrs = False
                    effective_dsatts = []

                # Known DSATTS -> symbolic-map suffix (IBM BMS). Order is as declared.
                known_dsatts = {"COLOR": "C", "PS": "P", "HILIGHT": "H", "VALIDN": "V",
                                "OUTLINE": "U", "SOSI": "M", "TRANSP": "T"}
                if has_symbolic_attrs:
                    layout_dsatts: List[str] = []
                    for d in effective_dsatts:
                        du = str(d).upper()
                        if du in known_dsatts:
                            layout_dsatts.append(du)
                        else:
                            diagnostics.append({
                                "kind": "bms.dsatts_unknown",
                                "severity": "warning",
                                "map": map_name,
                                "dsatt": du,
                                "message": f"Unknown DSATTS type '{du}' ignored for symbolic layout (no guessed byte/offset).",
                                "source_file": str(file_path),
                            })
                    # EXTATT=YES with no explicit DSATTS tokens parsed oddly -> default.
                    if not layout_dsatts and extatt == "YES":
                        layout_dsatts = ["COLOR", "HILIGHT", "PS", "VALIDN"]
                    data_offset = 3
                    block_overhead = 3 + len(layout_dsatts)
                else:
                    data_offset = 3
                    block_overhead = 3
                    layout_dsatts = []

                current_map = BmsMap(
                    name=map_name,
                    lines=lines,
                    columns=cols,
                    tioapfx=map_tioapfx,
                    dsatts=layout_dsatts,
                    data_offset=data_offset,
                    block_overhead=block_overhead,
                )
                if maponly:
                    diagnostics.append({
                        "kind": "bms.extatt_maponly",
                        "severity": "info",
                        "map": map_name,
                        "message": "EXTATT=MAPONLY/MAPATTS-only detected; symbolic map gets no DSATTS attribute fields.",
                        "source_file": str(file_path),
                    })
                maps.append(current_map)

            elif macro == "DFHMDF" and current_map is not None:
                field_name = label if label else None

                pos_m = re.search(r"\bPOS\s*=\s*\(\s*([0-9]+)\s*,\s*([0-9]+)\s*\)", params, re.IGNORECASE)
                line_pos = int(pos_m.group(1)) if pos_m else 1
                col_pos = int(pos_m.group(2)) if pos_m else 1

                len_m = re.search(r"\bLENGTH\s*=\s*([0-9]+)", params, re.IGNORECASE)
                flen = int(len_m.group(1)) if len_m else 1

                # Assembler literal: '' is one apostrophe and && is one ampersand.
                init_m = re.search(r"\bINITIAL\s*=\s*'((?:[^']|'')*)'", params, re.IGNORECASE)
                if init_m:
                    init_text = init_m.group(1).replace("''", "'").replace("&&", "&")
                else:
                    init_m = re.search(r'\bINITIAL\s*=\s*"([^"]*)"', params, re.IGNORECASE)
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

                def _parse_pic(kw: str) -> Optional[str]:
                    m = re.search(rf"\b{kw}\s*=\s*'([^']*)'", params, re.IGNORECASE)
                    if m:
                        return m.group(1)
                    m = re.search(rf'\b{kw}\s*=\s*"([^"]*)"', params, re.IGNORECASE)
                    if m:
                        return m.group(1)
                    return None

                picin = _parse_pic("PICIN")
                picout = _parse_pic("PICOUT")

                # Diagnostics: do not silently change source content.
                if init_text is not None and len(init_text) > flen:
                    diagnostics.append({
                        "kind": "bms.initial_too_long",
                        "severity": "warning",
                        "map": current_map.name,
                        "field": field_name,
                        "length": flen,
                        "initial_length": len(init_text),
                        "message": f"INITIAL text is longer than LENGTH ({len(init_text)} > {flen}).",
                        "source_file": str(file_path),
                    })
                if picin or picout:
                    diagnostics.append({
                        "kind": "bms.picin_picout",
                        "severity": "info",
                        "map": current_map.name,
                        "field": field_name,
                        "picin": picin,
                        "picout": picout,
                        "message": "Field uses PICIN/PICOUT picture editing.",
                        "source_file": str(file_path),
                    })

                # Batch-A field attributes: report, do not guess layout changes.
                justify_m = re.search(r"\bJUSTIFY\s*=\s*([A-Z]+)\b", params, re.IGNORECASE)
                if justify_m:
                    diagnostics.append({
                        "kind": "bms.justify_ignored_for_layout",
                        "severity": "info",
                        "map": current_map.name,
                        "field": field_name or f"FLD{len(current_map.fields)+1}",
                        "justify": justify_m.group(1).upper(),
                        "message": "JUSTIFY affects display alignment, not symbolic-map byte layout; no layout change applied.",
                        "source_file": str(file_path),
                    })
                for attr_kw in ("SOSI", "PS", "DBCS"):
                    mkw = re.search(rf"\b{attr_kw}\s*=\s*([A-Z0-9#@$-]+)", params, re.IGNORECASE)
                    if mkw:
                        diagnostics.append({
                            "kind": "bms.extended_attr_not_layouted",
                            "severity": "info",
                            "map": current_map.name,
                            "field": field_name or f"FLD{len(current_map.fields)+1}",
                            "attr": attr_kw,
                            "value": mkw.group(1).upper(),
                            "message": f"{attr_kw} noted; symbolic-map layout only changes when DSATTS declares it (OMF currently supports C/H layout).",
                            "source_file": str(file_path),
                        })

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
                        picin=picin,
                        picout=picout,
                        data_offset=getattr(current_map, "data_offset", 3),
                        block_overhead=getattr(current_map, "block_overhead", 5),
                    )
                )

        # Resolve effective TIOAPFX: DFHMDI overrides DFHMSD.
        # IBM: if STORAGE=AUTO and TIOAPFX not specified, TIOAPFX=YES is assumed.
        for bms_map in maps:
            if bms_map.tioapfx is None:
                if mapset_tioapfx is not None:
                    bms_map.tioapfx = mapset_tioapfx
                elif (mapset_storage or "").upper() == "AUTO":
                    bms_map.tioapfx = True
                else:
                    # Keep existing OMF behavior (prefix emitted) but make it visible.
                    bms_map.tioapfx = True
                    diagnostics.append({
                        "kind": "bms.tioapfx_assumed",
                        "severity": "info",
                        "map": bms_map.name,
                        "message": "TIOAPFX not specified; assuming YES (12-byte prefix) for command-level compatibility.",
                        "source_file": str(file_path),
                    })

        return BmsMapSet(
            name=mapset_name,
            source_file=str(file_path),
            maps=maps,
            base=base_name,
            tioapfx=mapset_tioapfx,
            storage=mapset_storage,
            diagnostics=diagnostics,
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
            # trailing C/H attribute bytes, so each block is L(2)+A(1)+data.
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

        # DSATTS suffix -> symbolic-map field letter (IBM BMS docs).
        dsatt_suffix = {
            "COLOR": "C",
            "PS": "P",
            "HILIGHT": "H",
            "VALIDN": "V",
            "OUTLINE": "U",
            "SOSI": "M",
            "TRANSP": "T",
        }

        base = (getattr(mapset, "base", None) or "").upper()
        if base:
            lines.append(f"      *  BASE={base}: each map overlays {base} (01 REDEFINES {base}).")
        for bms_map in mapset.maps:
            mname = bms_map.name
            tioapfx = getattr(bms_map, "tioapfx", None)
            include_prefix = True if tioapfx is None else bool(tioapfx)
            dsatts = [str(x).upper() for x in (getattr(bms_map, "dsatts", None) or [])]
            if base:
                lines.append(f"       01  {mname}I REDEFINES {base}.")
            else:
                lines.append(f"       01  {mname}I.")
            if include_prefix:
                lines.append(f"           02  FILLER PIC X(12).")

            named_fields = [f for f in bms_map.fields if f.name]
            if int(getattr(bms_map, "block_overhead", 5) or 5) == 3 or not dsatts:
                # A14: standard IBM symbolic layout without DSATTS/EXTATT=YES.
                # L(2) + A(1) + data; output is FILLER(3) + O. No extended-attr bytes.
                for f in named_fields:
                    fn = f.name
                    flen = f.length
                    occ = cls._occurs_clause(getattr(f, "occurs", 1))
                    in_pic = getattr(f, "picin", None) or f"X({flen})"
                    lines.append(f"           02  {fn}L    COMP  PIC  S9(4){occ}.")
                    lines.append(f"           02  {fn}A    PICTURE X{occ}.")
                    lines.append(f"           02  {fn}I  PIC {in_pic}{occ}.")
                lines.append(f"       01  {mname}O REDEFINES {mname}I.")
                if include_prefix:
                    lines.append(f"           02  FILLER PIC X(12).")
                for f in named_fields:
                    fn = f.name
                    flen = f.length
                    occ = cls._occurs_clause(getattr(f, "occurs", 1))
                    out_pic = getattr(f, "picout", None) or f"X({flen})"
                    lines.append(f"           02  FILLER PICTURE X(3){occ}.")
                    lines.append(f"           02  {fn}O  PIC {out_pic}{occ}.")
                continue

            # Symbolic attrs present (DSATTS/EXTATT=YES): emit one byte per declared DSATT.
            for f in named_fields:
                fn = f.name
                flen = f.length
                occ = cls._occurs_clause(getattr(f, "occurs", 1))
                in_pic = getattr(f, "picin", None) or f"X({flen})"
                lines.append(f"           02  {fn}L    COMP  PIC  S9(4){occ}.")
                lines.append(f"           02  {fn}A    PICTURE X{occ}.")
                lines.append(f"           02  {fn}I  PIC {in_pic}{occ}.")
                for d in dsatts:
                    # input side keeps filler slot; output side gets named suffix.
                    lines.append(f"           02  FILLER PICTURE X{occ}.")

            lines.append(f"       01  {mname}O REDEFINES {mname}I.")
            if include_prefix:
                lines.append(f"           02  FILLER PIC X(12).")
            for f in named_fields:
                fn = f.name
                flen = f.length
                occ = cls._occurs_clause(getattr(f, "occurs", 1))
                out_pic = getattr(f, "picout", None) or f"X({flen})"
                lines.append(f"           02  FILLER PICTURE X(3){occ}.")
                lines.append(f"           02  {fn}O  PIC {out_pic}{occ}.")
                for d in dsatts:
                    suffix = dsatt_suffix.get(d)
                    if suffix:
                        lines.append(f"           02  {fn}{suffix}    PICTURE X{occ}.")
                    else:
                        lines.append(f"           02  FILLER PICTURE X{occ}.")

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
