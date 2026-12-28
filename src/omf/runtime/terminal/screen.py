"""3270 Screen Buffer and BMS Map Data Packager."""

from typing import Any, Dict, List, Optional, Tuple
from omf.model.air import BmsField, BmsMap

# DFHBMSCA attribute bytes used by COBOL MOVE … TO fieldA before SEND MAP.
_ATTR_UNPROT = {0x01, 0x40, 0x41, 0x48, 0x50}  # FSE, UNP, UNIMD, UNINT, UNN
_ATTR_PROT = {0x60, 0x69, 0x6C, 0x70}  # PRO, PRF, PFD, PRN


class ScreenBuffer:
    """Maintains a 24x80 3270 character matrix and field attribute map."""

    def __init__(self, rows: int = 24, cols: int = 80):
        self.rows = rows
        self.cols = cols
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
    ) -> None:
        """Populates the 24x80 grid from a BMS map definition and runtime data buffer."""
        self.clear()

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
            if field.name and field.name in runtime_attrs:
                runtime_prot = self._attr_byte_protected(runtime_attrs[field.name])
                if runtime_prot is not None:
                    is_prot = runtime_prot

            val = ""
            if field.name and field.name in values_by_name:
                val = values_by_name[field.name]
            elif initial_value is not None:
                val = str(initial_value)
            else:
                val = " " * flen

            justify = (getattr(field, "justify", None) or "").upper()
            if justify == "RIGHT":
                val = val.strip().rjust(flen)[:flen]
            else:
                val = val.ljust(flen)[:flen]

            value_col = c
            if symbolic_only and field.name:
                label = f"{field.name}="
                self.set_text(r, 0, label[: min(len(label), self.cols)], color="cyan", is_protected=True)
                value_col = min(len(label), self.cols - 1)
                if value_col + flen > self.cols:
                    flen = max(0, self.cols - value_col)
                    val = val[:flen]

            self.set_text(r, value_col, val, color=color, is_protected=bool(is_prot))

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

    def _named_fields(self, bms_map: BmsMap) -> List[BmsField]:
        return [f for f in bms_map.fields if getattr(f, "name", None)]

    def _field_length(self, field: BmsField) -> int:
        initial_value = getattr(field, "initial_text", None)
        if initial_value is None:
            initial_value = getattr(field, "initial_value", None)
        return field.length or len(initial_value or "") or 0

    def _field_data_offset(self, bms_map: BmsMap, field: BmsField) -> int:
        """I/O data offset within a symbolic field block.

        Standard layout is 3 (length 2 + attribute 1). Some symbolic copybooks
        place data later (e.g. DSATTS/CardDemo variants).
        """
        for candidate in (
            getattr(field, "data_offset", None),
            getattr(bms_map, "data_offset", None),
        ):
            try:
                n = int(candidate)
            except (TypeError, ValueError):
                continue
            if 3 <= n <= 16:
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
            if 3 <= n <= 32:
                return n
        # Derive from data_offset when overhead was not set explicitly.
        data_off = self._field_data_offset(bms_map, field)
        if data_off == 7:
            return 7
        if data_off == 3:
            # No explicit overhead: keep legacy 5-byte default.
            return 5
        return max(5, data_off)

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
        temp_overlay: Dict[str, str] = {}
        for f, offset, data_off, flen, _oh, _block in self._iter_symbolic_blocks(bms_map, raw_data):
            data = raw_data[offset + data_off : offset + data_off + flen]
            temp_overlay[f.name] = data.decode("latin-1", errors="replace").replace("\x00", " ")
        if temp_overlay:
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

        offset = 12
        for f in named:
            flen = self._field_length(f)
            overhead = self._field_block_overhead(bms_map, f)
            block = overhead + flen
            data_off = self._field_data_offset(bms_map, f)
            if offset + block > len(out):
                break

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

            if modified and not val.rstrip():
                # Empty typed value ≡ unmodified empty field: L=0, data low-values
                # (spaces would bypass CUSTNOI = LOW-VALUES and DEEDIT to all zeros).
                self._pack_empty_field_block(out, offset, data_off, flen, overhead)
            elif modified:
                val_bytes = val.encode("latin-1", errors="replace").ljust(flen, b" ")[:flen]
                # Length of entered data (trim trailing spaces) in big-endian COMP PIC S9(4)
                entered_len = len(val.rstrip())
                out[offset:offset + 2] = entered_len.to_bytes(2, byteorder="big", signed=False)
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

