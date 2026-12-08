"""3270 Screen Buffer and BMS Map Data Packager."""

from typing import Any, Dict, List, Optional, Tuple
from omf.model.air import BmsField, BmsMap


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

        for field in bms_map.fields:
            # 1-based to 0-based (support both AIR model and legacy attribute names)
            line = getattr(field, "line", None)
            if line is None:
                line = getattr(field, "row", 1)
            column = getattr(field, "column", None)
            if column is None:
                column = getattr(field, "col", 1)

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

            val = ""
            if field.name and field.name in values_by_name:
                val = values_by_name[field.name]
            elif initial_value is not None:
                val = str(initial_value)
            else:
                val = " " * flen

            val = val.ljust(flen)[:flen]
            self.set_text(r, c, val, color=color, is_protected=bool(is_prot))

            if field.name and not bool(is_prot):
                self.editable_fields.append(
                    {
                        "name": field.name,
                        "row": r,
                        "col": c,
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

    def _extract_symbolic_values(self, bms_map: BmsMap, raw_data: bytes) -> Dict[str, str]:
        """Best-effort extraction of named field values from symbolic I/O map buffers."""
        result: Dict[str, str] = {}
        if not raw_data:
            return result
        named = self._named_fields(bms_map)
        if not named:
            return result

        # Overlay-compatible BMS symbolic layout (v1.1 EF-3):
        #   12-byte prefix + [L(2),A(1),I/O(n),C(1),H(1)] per named field = 5+n bytes.
        # I and O occupy the same offset (prefix+3), so input/output buffers overlay.
        offset = 12
        ok_overlay = offset <= len(raw_data)
        temp_overlay: Dict[str, str] = {}
        for f in named:
            flen = self._field_length(f)
            block = 5 + flen
            if offset + block > len(raw_data):
                ok_overlay = False
                break
            data = raw_data[offset + 3 : offset + 3 + flen]
            temp_overlay[f.name] = data.decode("latin-1", errors="replace").replace("\x00", " ")
            offset += block
        if ok_overlay and temp_overlay:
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
        total = 12 + sum(5 + self._field_length(f) for f in named)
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
            block = 5 + flen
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

            val_bytes = val.encode("latin-1", errors="replace").ljust(flen, b" ")[:flen]
            if modified:
                # Length of entered data (trim trailing spaces) in big-endian COMP PIC S9(4)
                entered_len = len(val.rstrip())
                out[offset:offset + 2] = entered_len.to_bytes(2, byteorder="big", signed=False)
            else:
                # Keep template length/flags when available
                if not template:
                    out[offset:offset + 2] = (0).to_bytes(2, byteorder="big", signed=False)

            # A/attribute byte: preserve template if present, else null
            if not template:
                out[offset + 2] = 0x00

            out[offset + 3:offset + 3 + flen] = val_bytes
            # C/H extended attrs: preserve template if present, else null
            if not template:
                out[offset + 3 + flen] = 0x00
                out[offset + 4 + flen] = 0x00
            offset += block

        return bytes(out)

