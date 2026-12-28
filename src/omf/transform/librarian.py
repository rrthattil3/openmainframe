"""Normalize librarian include directives to standard COBOL COPY.

Supported (evidenced/common): Panvalet ++INCLUDE name, ++COPY name, Librarian -INC name.
Only rewrites in staged compiler intermediates (caller controls usage).
Unresolved/ambiguous forms are left untouched.
"""

from __future__ import annotations

import re
from typing import List, Tuple

from omf.transform.format import split_source_lines


# Allow trailing comment text after member name (common in Panvalet/Librarian listings).
_PLUS_INCLUDE_RE = re.compile(r"^(\s*)\+\+(?:INCLUDE|COPY)\s+([A-Z0-9_$#@.-]+)\b", re.IGNORECASE)
_MINUS_INC_RE = re.compile(r"^(\s*)-INC\s+([A-Z0-9_$#@.-]+)\b", re.IGNORECASE)


def _to_copy_line(indent: str, member: str, suffix: str = "") -> str:
    # Area A/B friendly fixed-format COPY. Keep it simple and deterministic.
    ind = indent if indent else "       "
    return f"{ind}COPY {member.upper()}.{suffix}".rstrip(".")


def expand_librarian_includes(text: str) -> Tuple[str, List[str]]:
    """Rewrite ++INCLUDE/-INC lines to COBOL COPY lines.

    Returns (new_text, rewritten_members).
    """
    lines = split_source_lines(text or "")
    out: List[str] = []
    rewritten: List[str] = []
    for line in lines:
        # skip comment lines in fixed format
        if len(line) > 6 and line[6] in ("*", "/"):
            out.append(line)
            continue
        code = line[6:] if len(line) > 6 else line
        m = _PLUS_INCLUDE_RE.match(code) or _MINUS_INC_RE.match(code)
        if not m:
            out.append(line)
            continue
        indent, member = m.group(1), m.group(2)
        # Preserve sequence/comment area outside col 1-72 by rebuilding only code area.
        prefix = line[:6] if len(line) > 6 else " " * 6
        suffix_area = line[72:] if len(line) > 72 else ""
        new_code = _to_copy_line(" " + indent if indent == "" else indent, member)
        # keep within fixed area; if too long just emit as-is trimmed
        new_line = (prefix + new_code).ljust(72)[:72] + suffix_area
        out.append(new_line.rstrip("\n").rstrip("\r"))
        rewritten.append(member.upper())
    return ("\n".join(out) + ("\n" if (text or "").endswith(("\n", "\r")) else ""), rewritten)
