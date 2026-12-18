"""Source-librarian include directives for compiler intermediates.

Normalizes Panvalet/Librarian include directives to standard COBOL COPY in
disposable compiler intermediates only (application sources are never modified).

Evidence-backed forms:
- Panvalet: `++INCLUDE name` in fixed-format code area (column 8). Trailing text
  is comment; one line. (Broadcom Panvalet docs)
- CA Librarian: `-INC name` (starts column 1; COBOL may also appear in code area
  per IBM z/OS editor docs). Trailing text treated as comment.

Rules:
- One source line is replaced by one COPY line (line numbers stay aligned).
- Comment lines are ignored.
- Unresolved members are left to normal COPY/copybook resolution (explicit error).
"""

from __future__ import annotations

import re
from typing import List, Tuple

def split_source_lines(text: str) -> List[str]:
    # Split on LF only (preserve EBCDIC/other control bytes); drop trailing CR.
    if text == "":
        return []
    parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # keep behavior similar to splitlines() but only LF/CRLF
    if parts and parts[-1] == "" and text.endswith(("\n", "\r")):
        parts = parts[:-1]
    return parts

# Panvalet ++INCLUDE (fixed format): seq(6) + indicator(1 space) + spaces + ++INCLUDE name
_PP_INCLUDE_RE = re.compile(
    r"^(?P<seq>.{6})(?P<ind> )(?P<lead>\s*)\+\+INCLUDE\s+(?P<name>[^\s.]+)\.?(?:\s.*)?$",
    re.IGNORECASE,
)

# Librarian -INC in column 1 (common form).
_LIBRARIAN_COL1_RE = re.compile(
    r"^-INC\s+(?P<name>[^\s.]+)\.?(?:\s.*)?$",
    re.IGNORECASE,
)

# Librarian -INC in fixed-format code area (col 7 indicator space + spaces).
_LIBRARIAN_CODEAREA_RE = re.compile(
    r"^(?P<seq>.{6})(?P<ind> )(?P<lead>\s*)-INC\s+(?P<name>[^\s.]+)\.?(?:\s.*)?$",
    re.IGNORECASE,
)

# Free-form / generic start-of-line forms (conservative).
_FREEFORM_PP_INCLUDE_RE = re.compile(
    r"^(?P<lead>\s*)\+\+INCLUDE\s+(?P<name>[^\s.]+)\.?(?:\s.*)?$",
    re.IGNORECASE,
)
_FREEFORM_LIBRARIAN_RE = re.compile(
    r"^(?P<lead>\s*)-INC\s+(?P<name>[^\s.]+)\.?(?:\s.*)?$",
    re.IGNORECASE,
)

_COBOL_TEXT_NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,29}$", re.IGNORECASE)


def _format_copy(seq: str, ind: str, lead: str, name: str) -> str:
    target = name if _COBOL_TEXT_NAME_RE.match(name) else '"' + name.replace('"', '""') + '"'
    return f"{seq}{ind}{lead}COPY {target}."


def _format_freeform_copy(lead: str, name: str) -> str:
    target = name if _COBOL_TEXT_NAME_RE.match(name) else '"' + name.replace('"', '""') + '"'
    return f"{lead}COPY {target}."


def expand_librarian_includes(text: str) -> Tuple[str, List[str]]:
    """Rewrite Panvalet/Librarian include directives as COBOL COPY statements.

    Returns (rewritten_text, member_names_in_source_order).
    """
    if not text:
        return text, []
    upper = text.upper()
    if "++INCLUDE" not in upper and "-INC" not in upper:
        return text, []

    members: List[str] = []
    out: List[str] = []
    for line in split_source_lines(text):
        # Fixed-format comment line: indicator in col 7 is * or /.
        is_fixed_comment = len(line) >= 7 and line[6] in "*/"

        m = _PP_INCLUDE_RE.match(line)
        if m and not is_fixed_comment:
            name = m.group("name").upper()
            members.append(name)
            out.append(_format_copy(m.group("seq"), m.group("ind"), m.group("lead"), name))
            continue

        m = _LIBRARIAN_COL1_RE.match(line)
        if m:
            name = m.group("name").upper()
            members.append(name)
            out.append(f"COPY {name}." if _COBOL_TEXT_NAME_RE.match(name) else f'COPY "{name}".')
            continue

        m = _LIBRARIAN_CODEAREA_RE.match(line)
        if m and not is_fixed_comment:
            name = m.group("name").upper()
            members.append(name)
            out.append(_format_copy(m.group("seq"), m.group("ind"), m.group("lead"), name))
            continue

        # Free-form fallback (only when line clearly starts with directive).
        stripped = line.lstrip()
        if not is_fixed_comment and stripped.upper().startswith("++INCLUDE "):
            m = _FREEFORM_PP_INCLUDE_RE.match(line)
            if m:
                name = m.group("name").upper()
                members.append(name)
                out.append(_format_freeform_copy(m.group("lead"), name))
                continue
        if not is_fixed_comment and stripped.upper().startswith("-INC "):
            m = _FREEFORM_LIBRARIAN_RE.match(line)
            if m:
                name = m.group("name").upper()
                members.append(name)
                out.append(_format_freeform_copy(m.group("lead"), name))
                continue

        out.append(line)

    result = "\n".join(out)
    if text.endswith("\n"):
        result += "\n"
    return result, members


# Backward-compatible name used by patch/tests
expand_panvalet_includes = expand_librarian_includes
