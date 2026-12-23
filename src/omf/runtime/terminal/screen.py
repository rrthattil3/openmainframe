"""3270 Screen Buffer and BMS Map Data Packager."""

from typing import Any, Dict, List, Optional, Tuple
from omf.model.air import BmsField, BmsMap

# DFHBMSCA attribute bytes used by COBOL MOVE … TO fieldA before SEND MAP.
_ATTR_UNPROT = {0x01, 0x40, 0x41, 0x48, 0x50}  # FSE, UNP, UNIMD, UNINT, UNN
_ATTR_PROT = {0x60, 0x69, 0x6C, 0x70}  # PRO, PRF, PFD, PRN
_ATTR_DARK = {0x0C, 0x4C, 0x6C}  # DAR, NOD, PFD (intensity bits 11 = non-display)

# Many shops define attribute bytes as the 3270 attribute *characters*
# (e.g. ATTR-ASK-ALP-DRK VALUE '@', ATTR-PRO-ALP-NOR VALUE '-'): on the
# mainframe those characters are the EBCDIC attribute codes. Under ASCII
# GnuCOBOL they arrive as ASCII characters, so they are mapped back to EBCDIC
# before the protect/intensity bits are read.
_GRAPHIC_ATTR_CHARS = " ADEHI<(&JMNQR*)-/UVYZ%_014589@'"
_OMF_DFHBMSCA_VALUES = {
    0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x0C, 0x10, 0x28,
    0x40, 0x41, 0x42, 0x48, 0x4C, 0x50, 0x60, 0x69, 0x6C, 0x70, 0xF0, 0xF8,
}
# Bytes only the character convention produces (space excluded: a map
# MOVEd SPACES says nothing about which convention a program uses).
_GRAPHIC_ONLY = {ord(c) for c in _GRAPHIC_ATTR_CHARS if c != " "} - _OMF_DFHBMSCA_VALUES


class ScreenBuffer:
    """Maintains a 24x80 3270 character matrix and field attribute map."""

    def __init__(self, rows: int = 24, cols: int = 80):
        self.rows = rows
        self.cols = cols
        # What the terminal holds per named field of the map on screen
        # (protected, dark, MDT, text): DATAONLY sends and RECEIVE MAP use it.
        self.field_state: Dict[str, Dict[str, Any]] = {}
        self._state_map: Optional[str] = None
        self.clear()

    def clear(self) -> None:
        self.grid = [[" " for _ in range(self.cols)] for _ in range(self.rows)]
        self.colors = [["green" for _ in range(self.cols)] for _ in range(self.rows)]
        self.protected = [[True for _ in range(self.cols)] for _ in range(self.rows)]
        self.field_values: Dict[str, str] = {}
        self.editable_fields: List[Dict[str, Any]] = []

    def set_text(self, row: int, col: int, text: str, color: str = "green", is_protected: bool = True) -> None:
        if row < 0 or row >= self.rows:
            return
        for i, ch in enumerate(text):
            c = col + i
            if c < self.cols:
                self.grid[row][c] = ch
                self.colors[row][c] = color
                self.protected[row][c] = is_protected

    def render_text(self) -> str:
        """Returns 24 lines of text."""
        return "\n".join("".join(row) for row in self.grid)

    def load_bms_map(
        self,
        bms_map: BmsMap,
        raw_data: bytes = b"",
        dataonly: bool = False,
        erase: bool = True,
        frset: bool = False,
    ) -> None:
        """Populates the 24x80 grid from a BMS map definition and runtime data buffer.

        As BMS does for a field whose symbolic data/attribute is LOW-VALUES:
        DATAONLY keeps what the screen shows; a full SEND MAP writes the map's
        ATTRB and INITIAL text, and without ERASE a field with no INITIAL keeps
        its text. FRSET turns every modified data tag off.
        """
        self.clear()
        map_key = (getattr(bms_map, "name", "") or "").upper()
        same_screen = self._state_map == map_key and (dataonly or not erase)
        prev = self.field_state if same_screen else {}
        new_state: Dict[str, Dict[str, Any]] = {}

        # Attempt to parse symbolic map data (input or output layout) for named fields
        values_by_name = self._extract_symbolic_values(bms_map, raw_data)
        symbolic_only = bool(getattr(bms_map, "symbolic_only", False))

        # Diagnosability only — never invent BMS INITIAL / menu artwork.
        if symbolic_only:
            self.set_text(
                0,
                0,
                "[SYMBOLIC-ONLY MAP: physical BMS literals not in repo]",
                color="yellow",
                is_protected=True,
            )

        runtime_attrs = self._extract_symbolic_attrs(bms_map, raw_data)
        graphic_attrs = any(a in _GRAPHIC_ONLY for a in runtime_attrs.values())

        for field in bms_map.fields:
            # 1-based to 0-based (support both AIR model and legacy attribute names)
            line = getattr(field, "line", None)
            if line is None:
                line = getattr(field, "row", 1)
            column = getattr(field, "column", None)
            if column is None:
                column = getattr(field, "col", 1)

            # Symbolic-only: shift fields down one row so row 0 can hold the banner.
            if symbolic_only:
                r = line if line and line > 0 else 1
                if r >= self.rows:
                    r = self.rows - 1
            else:
                r = (line - 1) if line and line > 0 else 0
            c = (column - 1) if column and column > 0 else 0

            initial_value = getattr(field, "initial_text", None)
            if initial_value is None:
                initial_value = getattr(field, "initial_value", None)

            flen = field.length or len(initial_value or "") or 10

            color = (getattr(field, "color", None) or "green").lower()
            if color == "blue":
                color = "cyan"
            elif color == "red":
                color = "red"
            elif color == "yellow":
                color = "yellow"
            elif color in ("neutral", "white", "default"):
                color = "white" if color != "default" else "green"

            is_prot = getattr(field, "is_protected", None)
            if is_prot is None:
                attr_prot = bool(getattr(field, "attr_prot", False))
                attr_skip = bool(getattr(field, "attr_skip", False))
                is_prot = attr_prot or attr_skip
            # COBOL may MOVE DFHBMFSE/UNP into fieldA before SEND MAP — honor that.
            is_dark = bool(getattr(field, "attr_dark", False))
            mdt = bool(getattr(field, "attr_fset", False))
            runtime_attr = runtime_attrs.get(field.name, 0) if field.name else 0
            if runtime_attr:
                runtime_prot, runtime_dark = self._decode_attr(runtime_attr, graphic_attrs)
                if runtime_prot is not None:
                    is_prot = runtime_prot
                if runtime_dark is not None:
                    is_dark = runtime_dark
                mdt = self._attr_mdt(runtime_attr, graphic_attrs)
            elif dataonly and field.name and field.name in prev:
                is_prot = prev[field.name]["prot"]
                is_dark = prev[field.name]["dark"]
                mdt = prev[field.name]["mdt"] and not frset
            elif frset:
                mdt = False

            val = ""
            if field.name and field.name in values_by_name:
                val = values_by_name[field.name]
            elif field.name and field.name in prev and (dataonly or initial_value is None):
                val = prev[field.name]["value"]
            elif initial_value is not None:
                val = str(initial_value)
            else:
                val = " " * flen

            val = val.ljust(flen)[:flen]

            value_col = c
            if symbolic_only and field.name:
                label = f"{field.name}="
                self.set_text(r, 0, label[: min(len(label), self.cols)], color="cyan", is_protected=True)
                value_col = min(len(label), self.cols - 1)
                if value_col + flen > self.cols:
                    flen = max(0, self.cols - value_col)
                    val = val[:flen]

            if field.name:
                new_state[field.name] = {"prot": bool(is_prot), "dark": bool(is_dark), "mdt": mdt, "value": val}

            # Non-display (dark) fields keep their data but show nothing.
            shown = " " * len(val) if is_dark else val
            self.set_text(r, value_col, shown, color=color, is_protected=bool(is_prot))

            if field.name and not bool(is_prot):
                self.editable_fields.append(
                    {
                        "name": field.name,
                        "row": r,
                        "col": value_col,
                        "length": flen,
                        "value": val.strip(),
                    }
                )
        self.field_state = new_state
        self._state_map = map_key

    def _named_fields(self, bms_map: BmsMap) -> List[BmsField]:
        return [f for f in bms_map.fields if getattr(f, "name", None)]

    def _field_length(self, field: BmsField) -> int:
        initial_value = getattr(field, "initial_text", None)
        if initial_value is None:
            initial_value = getattr(field, "initial_value", None)
        return field.length or len(initial_value or "") or 0

    def _field_data_offset(self, bms_map: BmsMap, field: BmsField) -> int:
        """I/O data offset within a symbolic field block.

        OMF overlays use 3; DSATTS FILLER X(2) use 5; CardDemo FILLER X(4) use 7.
        """
        for candidate in (
            getattr(field, "data_offset", None),
            getattr(bms_map, "data_offset", None),
        ):
            try:
                n = int(candidate)
            except (TypeError, ValueError):
                continue
            if n in (3, 5, 7):
                return n
        return 3

    def _field_block_overhead(self, bms_map: BmsMap, field: BmsField) -> int:
        """Bytes in a field block besides the data payload (block = overhead + length)."""
        for candidate in (
            getattr(field, "block_overhead", None),
            getattr(bms_map, "block_overhead", None),
        ):
            try:
                n = int(candidate)
            except (TypeError, ValueError):
                continue
            if n in (3, 5, 7):
                return n
        # Derive from data_offset when overhead was not set explicitly.
        data_off = self._field_data_offset(bms_map, field)
        if data_off == 7:
            return 7
        return 5

    @classmethod
    def _decode_attr(cls, attr: int, graphic: bool) -> Tuple[Optional[bool], Optional[bool]]:
        """(protected, dark) for a symbolic-map attribute byte; None = keep BMS default."""
        a = int(attr) & 0xFF
        if a == 0:
            return None, None  # LOW-VALUES: attribute not changed
        if graphic and chr(a) in _GRAPHIC_ATTR_CHARS:
            e = chr(a).encode("cp037")[0]
            return bool(e & 0x20), (e & 0x0C) == 0x0C
        dark = True if a in _ATTR_DARK else None
        return cls._attr_byte_protected(a), dark

    @staticmethod
    def _attr_mdt(attr: int, graphic: bool) -> bool:
        """Modified-data tag (bit 0x01 of the 3270 attribute) of a sent attribute byte."""
        a = int(attr) & 0xFF
        if graphic and chr(a) in _GRAPHIC_ATTR_CHARS:
            return bool(chr(a).encode("cp037")[0] & 0x01)
        return bool(a & 0x01)

    @staticmethod
    def _attr_byte_protected(attr: int) -> Optional[bool]:
        """Return True/False when attr is a known BMS protect/unprotect byte; else None."""
        a = int(attr) & 0xFF
        if a in _ATTR_UNPROT:
            return False
        if a in _ATTR_PROT:
            return True
        return None

    def _iter_symbolic_blocks(self, bms_map: BmsMap, raw_data: bytes):
        named = self._named_fields(bms_map)
        if not named or not raw_data:
            return
        offset = 12
        for f in named:
            flen = self._field_length(f)
            overhead = self._field_block_overhead(bms_map, f)
            block = overhead + flen
            data_off = self._field_data_offset(bms_map, f)
            if offset + block > len(raw_data):
                return
            yield f, offset, data_off, flen, overhead, block
            offset += block

    def _extract_symbolic_attrs(self, bms_map: BmsMap, raw_data: bytes) -> Dict[str, int]:
        """Extract per-field attribute (A) bytes from a symbolic SEND MAP buffer."""
        result: Dict[str, int] = {}
        for f, offset, _data_off, _flen, _oh, _block in self._iter_symbolic_blocks(bms_map, raw_data):
            if offset + 3 > len(raw_data):
                break
            result[f.name] = raw_data[offset + 2]
        return result

    def _extract_symbolic_values(self, bms_map: BmsMap, raw_data: bytes) -> Dict[str, str]:
        """Best-effort extraction of named field values from symbolic I/O map buffers."""
        result: Dict[str, str] = {}
        if not raw_data:
            return result
        named = self._named_fields(bms_map)
        if not named:
            return result

        # Symbolic layout: 12-byte prefix + [overhead+n] per named field.
        # Data sits at data_offset within each block.
        # As in CICS SEND MAP, a field whose data starts with LOW-VALUES (X'00')
        # sends no data, so the physical map's INITIAL text stays on screen
        # (e.g. named labels like 'BUSINESS ID: ' after MOVE LOW-VALUES TO map).
        temp_overlay: Dict[str, str] = {}
        saw_block = False
        for f, offset, data_off, flen, _oh, _block in self._iter_symbolic_blocks(bms_map, raw_data):
            saw_block = True
            data = raw_data[offset + data_off : offset + data_off + flen]
            if data[:1] == b"\x00":
                continue
            temp_overlay[f.name] = data.decode("latin-1", errors="replace").replace("\x00", " ")
        if saw_block:
            return temp_overlay

        # Fallback: sequential named-field data slices (legacy/simplified buffers)
        offset = 0
        for f in named:
            flen = self._field_length(f)
            if offset + flen > len(raw_data):
                break
            data = raw_data[offset : offset + flen]
            result[f.name] = data.decode("latin-1", errors="replace").replace("\x00", " ")
            offset += flen
        return result
    def pack_input_buffer(self, bms_map: BmsMap, user_inputs: Dict[str, str], template: Optional[bytes] = None) -> bytes:
        """Packs user-entered field values into symbolic input-map buffer for RECEIVE MAP."""
        named = self._named_fields(bms_map)
        total = 12 + sum(
            self._field_block_overhead(bms_map, f) + self._field_length(f) for f in named
        )
        if template and len(template) >= total:
            out = bytearray(template[:total])
        else:
            out = bytearray(b"\x00" * total)

        # Prefix: preserve template bytes when available, else spaces
        if not template:
            for i in range(min(12, len(out))):
                out[i] = 0x20

        # The terminal state of this map is known: answer like a 3270 does.
        on_screen = self.field_state if (
            template and self._state_map == (getattr(bms_map, "name", "") or "").upper()
        ) else None

        offset = 12
        for f in named:
            flen = self._field_length(f)
            overhead = self._field_block_overhead(bms_map, f)
            block = overhead + flen
            data_off = self._field_data_offset(bms_map, f)
            if offset + block > len(out):
                break

            if on_screen is not None and f.name not in user_inputs:
                # Untyped field: returned only when its MDT is on (FSET or a
                # modified-tag attribute); else L=0 and LOW-VALUES. The F/A
                # byte is a flag byte on input (X'00'), never the sent attribute.
                st = on_screen.get(f.name)
                text = (st or {}).get("value", "")
                if st and st.get("mdt") and text.rstrip():
                    val_bytes = text.encode("latin-1", errors="replace").ljust(flen, b" ")[:flen]
                    self._pack_empty_field_block(out, offset, data_off, flen, overhead)
                    out[offset:offset + 2] = len(text.rstrip()).to_bytes(2, "big", signed=False)
                    out[offset + data_off : offset + data_off + flen] = val_bytes
                else:
                    self._pack_empty_field_block(out, offset, data_off, flen, overhead)
                offset += block
                continue

            initial_value = getattr(f, "initial_text", None)
            if initial_value is None:
                initial_value = getattr(f, "initial_value", None)
            default_val = str(initial_value or "")
            if f.name in user_inputs:
                val = str(user_inputs.get(f.name, ""))
                modified = True
            else:
                val = default_val
                modified = False

            erased = False
            if modified and on_screen is not None and f.name in on_screen:
                # The typed text now sits on the terminal, so a later DATAONLY
                # send that leaves this field at LOW-VALUES keeps showing it.
                st = on_screen[f.name]
                erased = not val.rstrip() and bool(st.get("value", "").strip())
                st["value"] = val.ljust(flen)[:flen]
                st["mdt"] = bool(val.rstrip())

            if modified and not val.rstrip():
                # Empty typed value ≡ unmodified empty field: L=0, data low-values
                # (spaces would bypass CUSTNOI = LOW-VALUES and DEEDIT to all zeros).
                self._pack_empty_field_block(out, offset, data_off, flen, overhead)
                if erased:
                    out[offset + 2] = 0x80  # DFHBMEOF: operator erased the field
            elif modified:
                val_bytes = val.encode("latin-1", errors="replace").ljust(flen, b" ")[:flen]
                # Length of entered data (trim trailing spaces) in big-endian COMP PIC S9(4)
                entered_len = len(val.rstrip())
                out[offset:offset + 2] = entered_len.to_bytes(2, byteorder="big", signed=False)
                if on_screen is not None:
                    out[offset + 2] = 0x00  # input flag byte, not the sent attribute
                out[offset + data_off : offset + data_off + flen] = val_bytes
            elif not template:
                val_bytes = val.encode("latin-1", errors="replace").ljust(flen, b" ")[:flen]
                out[offset:offset + 2] = (0).to_bytes(2, byteorder="big", signed=False)
                out[offset + 2] = 0x00
                out[offset + data_off : offset + data_off + flen] = val_bytes
                # Trailing extended attrs (after data for OMF +3).
                if data_off == 3 and overhead >= 5:
                    out[offset + 3 + flen] = 0x00
                    out[offset + 4 + flen] = 0x00
                elif data_off in (5, 7):
                    for i in range(3, data_off):
                        if out[offset + i] == 0:
                            out[offset + i] = 0x00
            else:
                # Unmodified + template: keep FSET retransmit, but strip BMS cursor
                # sentinel L=-1 (MOVE -1 TO fieldL before SEND MAP CURSOR). That
                # halfword must not reach RECEIVE as a length for ref-mod/NUMVAL.
                tmpl_len = int.from_bytes(out[offset:offset + 2], "big", signed=True)
                if tmpl_len == -1:
                    self._pack_empty_field_block(out, offset, data_off, flen, overhead)
            offset += block

        return bytes(out)

    @staticmethod
    def _pack_empty_field_block(
        out: bytearray, offset: int, data_off: int, flen: int, overhead: int
    ) -> None:
        """Write L=0, A=0, data low-values for an empty/unmodified RECEIVE field."""
        out[offset:offset + 2] = (0).to_bytes(2, byteorder="big", signed=False)
        out[offset + 2] = 0x00
        out[offset + data_off : offset + data_off + flen] = b"\x00" * flen
        if data_off == 3 and overhead >= 5:
            out[offset + 3 + flen] = 0x00
            out[offset + 4 + flen] = 0x00

