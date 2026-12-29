"""Byte-exact rewriting of unreadable literals for compiler intermediates only.

Some source files contain binary bytes inside quoted text values (for example
NUL / 0x00 from transfer). GnuCOBOL rejects a NUL byte in source text.
OMF rewrites such a literal as a hexadecimal literal with exactly the same
bytes, e.g. 'A<NUL>B' -> X'410042'.

Meaning stays the same byte-for-byte; only the spelling changes, and only in
the disposable staged intermediate (application sources are never modified).

A hex literal can be longer than the original text. When it would pass column
72, it is continued on following fixed-format lines. Literals that are already
continued across lines are left unchanged (compiler can report them explicitly).
"""

from __future__ import annotations

from typing import List, Tuple

from omf.transform.format import split_source_lines


# Evidenced problematic byte. Keep narrow; extend only with evidence.
_UNREADABLE = "\x00"
# Continuation line: indicator '-' in col 7, quote in Area B (col 12).
_CONT_PREFIX = "      -    '"


def _rewrite_line(line: str) -> Tuple[str, List[Tuple[int, int]]]:
    """Return (new_line, spans of hex literals produced) for one fixed-format line."""
    if len(line) < 8 or line[6] in "*/-" or _UNREADABLE not in line:
        return line, []
    out: List[str] = [line[:7]]
    spans: List[Tuple[int, int]] = []
    pos = 7
    i = 7
    n = min(len(line), 72)
    while i < n:
        ch = line[i]
        prev = line[i - 1] if i > 7 else " "
        if ch in ("'", '"') and not (prev.isalnum() or prev in "-_"):
            quote = ch
            j = i + 1
            value: List[str] = []
            closed = False
            while j < n:
                if line[j] == quote:
                    # doubled quote = one quote char
                    if j + 1 < n and line[j + 1] == quote:
                        value.append(quote)
                        j += 2
                        continue
                    closed = True
                    break
                value.append(line[j])
                j += 1
            if not closed:
                # literal continues on next line: leave unchanged
                break
            text = "".join(value)
            if _UNREADABLE in text:
                out.append(line[pos:i])
                start = sum(len(part) for part in out)
                hex_lit = "X'" + text.encode("latin-1", errors="strict").hex().upper() + "'"
                out.append(hex_lit)
                spans.append((start, start + len(hex_lit)))
                pos = j + 1
            i = j + 1
            continue
        i += 1
    if not spans:
        return line, []
    out.append(line[pos:])
    return "".join(out), spans


def _fit_to_72(line: str, spans: List[Tuple[int, int]]) -> List[str]:
    """Split a rewritten line at column 72, continuing a hex literal that crosses it."""
    result: List[str] = []
    while len(line) > 72:
        crossing = next(((s, e) for s, e in spans if s < 72 < e), None)
        if crossing is None:
            later = [s for s, _ in spans if s >= 72]
            cut = later[0] if later else line.rfind(" ", 7, 72)
            if cut <= 7:
                break  # cannot split safely; leave for compiler to report
            head, tail = line[:cut].rstrip(), line[cut:].lstrip()
            result.append(head)
            shift = cut + (len(line[cut:]) - len(tail)) - 11
            line = " " * 11 + tail
            spans = [(s - shift, e - shift) for s, e in spans if s >= cut]
            continue
        s, e = crossing
        result.append(line[:72])  # literal runs to column 72 without closing quote
        rest = line[72:]
        shift = 72 - len(_CONT_PREFIX)
        line = _CONT_PREFIX + rest
        spans = [(len(_CONT_PREFIX), e - shift)] + [(a - shift, b - shift) for a, b in spans if a >= e]
    result.append(line)
    return result


def hexify_unreadable_literals(text: str) -> Tuple[str, int]:
    """Rewrite literals containing unreadable bytes as X'..' hex literals.

    Returns (new_text, rewritten_literal_count).
    """
    if _UNREADABLE not in (text or ""):
        return text, 0
    lines = split_source_lines(text)
    out: List[str] = []
    count = 0
    for line in lines:
        new_line, spans = _rewrite_line(line)
        if spans:
            count += len(spans)
            out.extend(_fit_to_72(new_line, spans))
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), count
