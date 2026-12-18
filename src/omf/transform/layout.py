"""Deterministic COBOL record-layout helper used by compiler compatibility fixes.

The helper only understands the simple data-description subset needed to locate
a field inside a copybook record (levels, PIC, USAGE, OCCURS and REDEFINES).
It never guesses offsets: when a construct cannot be sized deterministically the
lookup returns ``None`` and the caller must leave the source untouched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from omf.transform.format import split_source_lines


_COMMENT_COLS = ("*", "/")


@dataclass
class _Item:
    level: int
    name: str
    pic: str = ""
    usage: str = ""
    occurs: int = 1
    redefines: bool = False
    children: List["_Item"] = field(default_factory=list)

    @property
    def is_group(self) -> bool:
        return bool(self.children) and not self.pic


_PIC_RE = re.compile(r"\bPIC(?:TURE)?\s+(?:IS\s+)?([^\s.]+)", re.IGNORECASE)
_USAGE_WORDS = (
    "COMP-3",
    "COMP-2",
    "COMP-1",
    "COMP-4",
    "COMPUTATIONAL-3",
    "COMPUTATIONAL-2",
    "COMPUTATIONAL-1",
    "COMPUTATIONAL-4",
    "COMPUTATIONAL",
    "PACKED-DECIMAL",
    "BINARY",
    "COMP",
    "DISPLAY",
)
_USAGE_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in _USAGE_WORDS) + r")\b", re.IGNORECASE)
_OCCURS_RE = re.compile(r"\bOCCURS\s+(\d+)", re.IGNORECASE)
_LEVEL_RE = re.compile(r"^\s*(\d{1,2})\s+([A-Z0-9][A-Z0-9\-]*)?", re.IGNORECASE)


def _logical_lines(text: str) -> List[str]:
    """Return fixed-format lines with indicator-column comments removed."""
    out: List[str] = []
    for raw in split_source_lines(text or ""):
        if len(raw) >= 7 and raw[6] in _COMMENT_COLS:
            continue
        out.append(raw)
    return out


def _parse_items(text: str) -> List[_Item]:
    roots: List[_Item] = []
    stack: List[_Item] = []
    for line in _logical_lines(text):
        stripped = line.strip()
        if not stripped:
            continue
        # Ignore COPY/EXEC and division/section headers.
        if re.match(r"^(COPY|EXEC|EJECT|SKIP|IDENTIFICATION|ENVIRONMENT|DATA|PROCEDURE|WORKING-STORAGE|LINKAGE|FILE)\b", stripped, re.IGNORECASE):
            continue
        m = _LEVEL_RE.match(line)
        if not m:
            continue
        level = int(m.group(1))
        if level == 88:
            continue
        name = (m.group(2) or "").upper()
        if not name:
            name = "FILLER"
        pic_m = _PIC_RE.search(stripped)
        usage_m = _USAGE_RE.search(stripped)
        occurs_m = _OCCURS_RE.search(stripped)
        item = _Item(
            level=level,
            name=name,
            pic=(pic_m.group(1) if pic_m else ""),
            usage=(usage_m.group(1).upper() if usage_m else ""),
            occurs=(int(occurs_m.group(1)) if occurs_m else 1),
            redefines=bool(re.search(r"\bREDEFINES\b", stripped, re.IGNORECASE)),
        )
        while stack and stack[-1].level >= level:
            stack.pop()
        if stack:
            stack[-1].children.append(item)
        else:
            roots.append(item)
        stack.append(item)
    return roots


def _pic_digits(pic: str) -> int:
    digits = 0
    for m in re.finditer(r"9\((\d+)\)|9", pic or "", re.IGNORECASE):
        if m.group(1):
            digits += int(m.group(1))
        elif not (pic or "")[m.start():].upper().startswith("9("):
            digits += 1
    return digits


def _char_count(pic: str) -> int:
    """Storage length of a DISPLAY PIC string (no usage)."""
    pic_u = pic.upper()
    # Sum explicit repeat counts: X(10), 9(9), A(3), Z(5), etc.
    total = 0
    for sym, n in re.findall(r"([X9AZ*+$])\((\d+)\)", pic_u):
        total += int(n)
    # Add single symbols not followed by '('.
    remainder = re.sub(r"[X9AZ*+$]\(\d+\)", "", pic_u)
    for ch in remainder:
        if ch in "X9AZ*+$B0/,":
            total += 1
    # V, S, P, sign/decimal separators in edited numerics consume no storage in DISPLAY,
    # but simple V/S/P only; '.' ',' '-' '+' in edited pics do consume storage in COBOL.
    # Conservative: only subtract V/S/P which are virtual/scale.
    # Our use cases are plain X(n)/9(n)/S9(n)V9(n) etc.
    # Adjust for S (no storage) and V (no storage).
    # Remove V/S/P that were counted by above? they weren't in allowed set.
    # Handle decimal scaling marker V: no storage.
    # For common case X(26), 9(9), 9(10)V99 etc., this is correct.
    # Count V explicitly as zero by not adding it; it wasn't added.
    # For S9(9) we counted 9(9) = 9 and didn't count S.
    return total


def _item_size(item: _Item) -> Optional[int]:
    if item.is_group:
        total = 0
        for child in item.children:
            if child.redefines:
                continue
            size = _item_size(child)
            if size is None:
                return None
            total += size
        return total * item.occurs
    pic = item.pic
    usage = item.usage
    if not pic:
        return None
    digits = _pic_digits(pic)
    usage_u = usage.upper()
    if usage_u in ("COMP-1", "COMPUTATIONAL-1"):
        size = 4
    elif usage_u in ("COMP-2", "COMPUTATIONAL-2"):
        size = 8
    elif usage_u in ("COMP-3", "COMPUTATIONAL-3", "PACKED-DECIMAL"):
        size = (digits + 1) // 2 + 1
    elif usage_u in ("COMP", "COMP-4", "COMPUTATIONAL", "COMPUTATIONAL-4", "BINARY"):
        if digits <= 4:
            size = 2
        elif digits <= 9:
            size = 4
        elif digits <= 18:
            size = 8
        else:
            return None
    else:
        size = _char_count(pic)
    if size <= 0:
        return None
    return size * item.occurs


def _walk(items: List[_Item], target: str, base: int = 0) -> Optional[Tuple[int, _Item]]:
    offset = base
    for item in items:
        item_base = base if item.redefines else offset
        if item.name == target:
            return item_base, item
        if item.is_group or item.children:
            found = _walk(item.children, target, item_base)
            if found is not None:
                return found
        size = _item_size(item)
        if size is None:
            return None
        if not item.redefines:
            offset += size
    return None


def find_field(text: str, field_name: str) -> Optional[Tuple[int, str]]:
    """Return ``(byte_offset, cobol_pic_clause)`` for ``field_name`` in ``text``.

    ``cobol_pic_clause`` is a ready-to-emit ``PIC ... [USAGE]`` fragment.
    Returns ``None`` when the field is absent or the layout is not rigorously
    sizeable (for example, an unsupported USAGE or a group with no children).
    """
    target = (field_name or "").upper().strip()
    if not target:
        return None
    for root in _parse_items(text):
        found = _walk([root], target)
        if found is None:
            continue
        offset, item = found
        if item.is_group or not item.pic:
            return None
        clause = f"PIC {item.pic}"
        if item.usage:
            clause += f" {item.usage}"
        return offset, clause
    return None
