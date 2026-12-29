"""IBM Enterprise COBOL dialect compatibility for compiler intermediates only.

Each rule follows documented IBM behavior (Enterprise COBOL for z/OS):
- ASSIGN clause: names after the first are syntax-checked but have no effect.
  GnuCOBOL accepts one name only, so extra names are blanked in place.
- SORT-CORE-SIZE / SORT-MESSAGE: IBM special registers (implicit definitions).
  Declared only when used; also unreserved for GnuCOBOL.
- Some COMP/COMPUTATIONAL words are reserved by GnuCOBOL but not by IBM;
  they are passed as -fnot-reserved so programs can use them as normal names.
"""

from __future__ import annotations

import re
from typing import List, Tuple

from omf.transform.format import split_source_lines


# Words GnuCOBOL reserves that IBM Enterprise COBOL does not (fixed, evidenced list).
# User/app-specific words come from config (compiler.not_reserved).
COBC_NOT_RESERVED = (
    "COMP-0", "COMP-6", "COMP-9", "COMP-10", "COMP-15", "COMP-N", "COMP-X",
    "COMPUTATIONAL-0", "COMPUTATIONAL-6", "COMPUTATIONAL-N", "COMPUTATIONAL-X",
    "SORT-CORE-SIZE", "SORT-FILE-SIZE", "SORT-MODE-SIZE", "SORT-MESSAGE", "SORT-CONTROL",
)

_SORT_REGISTERS = {
    "SORT-CORE-SIZE": "       01  SORT-CORE-SIZE GLOBAL PIC S9(8) BINARY VALUE ZERO.",
    "SORT-FILE-SIZE": "       01  SORT-FILE-SIZE GLOBAL PIC S9(8) BINARY VALUE ZERO.",
    "SORT-MODE-SIZE": "       01  SORT-MODE-SIZE GLOBAL PIC S9(5) BINARY VALUE ZERO.",
    "SORT-MESSAGE": "       01  SORT-MESSAGE GLOBAL PIC X(8) VALUE 'SYSOUT'.",
    # Compile-compatibility declaration: IBM special register; value is not used by OMF sort runtime.
    "SORT-CONTROL": "       01  SORT-CONTROL GLOBAL PIC X(8) VALUE SPACES.",
}

# Words that end the assignment-name list of an ASSIGN clause.
_SELECT_CLAUSE_WORDS = {
    "ORGANIZATION", "ORGANISATION", "ACCESS", "RECORD", "RELATIVE", "FILE", "STATUS",
    "RESERVE", "ALTERNATE", "PADDING", "RECORDING", "LOCK", "SHARING", "PASSWORD",
    "SEQUENTIAL", "INDEXED", "LINE", "SELECT", "IS", "MODE", "COLLATING",
}

_TOKEN_RE = re.compile(r"'[^']*'|\"[^\"]*\"|[^\s.]+|\.")


def _is_comment(line: str) -> bool:
    return len(line) >= 7 and line[6] in "*/"


def keep_first_assignment_name(text: str) -> Tuple[str, int]:
    """Blank every assignment-name after the first in ASSIGN clauses (FILE-CONTROL only).

    Returns (new_text, blanked_count).
    """
    if not re.search(r"\bASSIGN\b", text or "", re.IGNORECASE):
        return text, 0
    lines = split_source_lines(text)
    in_file_control = False
    state = None  # None | "after_assign" | "names"
    names_seen = 0
    blanked = 0
    for idx, line in enumerate(lines):
        if _is_comment(line) or len(line) < 8:
            continue
        area = line[7:72]
        upper = area.upper()
        if re.search(r"\bFILE-CONTROL\b", upper):
            in_file_control = True
        if re.search(r"\b(DATA|PROCEDURE)\s+DIVISION\b|\bI-O-CONTROL\b", upper):
            in_file_control = False
            state = None
        if not in_file_control:
            continue
        chars = list(line)
        for m in _TOKEN_RE.finditer(area):
            tok = m.group(0)
            word = tok.upper()
            if tok == ".":
                state = None
                continue
            if word == "ASSIGN":
                state, names_seen = "after_assign", 0
                continue
            if state == "after_assign" and word in ("TO", "USING"):
                state = None if word == "USING" else "names"
                continue
            if state == "after_assign":
                state = "names"
            if state == "names":
                if word in _SELECT_CLAUSE_WORDS:
                    state = None
                    continue
                names_seen += 1
                if names_seen > 1:
                    start = 7 + m.start()
                    end = min(len(chars), 7 + m.end())
                    for k in range(start, end):
                        chars[k] = " "
                    blanked += 1
        lines[idx] = "".join(chars)
    if blanked == 0:
        return text, 0
    return "\n".join(lines) + ("\n" if (text or "").endswith(("\n", "\r")) else ""), blanked


def declare_sort_special_registers(text: str) -> Tuple[str, List[str]]:
    """Declare IBM SORT special registers when referenced (WORKING-STORAGE).

    Returns (new_text, declared_names).
    """
    upper = (text or "").upper()
    needed = [name for name in _SORT_REGISTERS if re.search(rf"\b{re.escape(name)}\b", upper)]
    if not needed:
        return text, []
    # don't duplicate if already declared as level 01
    missing = []
    for name in needed:
        if re.search(rf"(?im)^\s*01\s+{re.escape(name)}\b", text):
            continue
        missing.append(name)
    if not missing:
        return text, []
    lines = split_source_lines(text)
    # insert after WORKING-STORAGE SECTION header
    insert_at = None
    for i, line in enumerate(lines):
        if _is_comment(line):
            continue
        if re.search(r"\bWORKING-STORAGE\s+SECTION\s*\.", line, re.IGNORECASE):
            insert_at = i + 1
            break
    if insert_at is None:
        # fallback: before PROCEDURE DIVISION
        for i, line in enumerate(lines):
            if _is_comment(line):
                continue
            if re.search(r"\bPROCEDURE\s+DIVISION\b", line, re.IGNORECASE):
                insert_at = i
                break
    if insert_at is None:
        return text, []
    decls = [_SORT_REGISTERS[name] for name in missing]
    new_lines = lines[:insert_at] + decls + lines[insert_at:]
    return "\n".join(new_lines) + ("\n" if (text or "").endswith(("\n", "\r")) else ""), missing


def normalize_not_reserved(words: List[str]) -> List[str]:
    """Validate/normalize -fnot-reserved words (uppercase, unique, safe chars)."""
    out: List[str] = []
    for w in words or []:
        name = str(w).strip().upper()
        if not name:
            continue
        # conservative: COBOL word chars and hyphen only
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]*", name):
            raise ValueError(f"Invalid not_reserved word: {w!r}")
        if name not in out:
            out.append(name)
    return out
