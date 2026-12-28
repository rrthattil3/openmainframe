"""Source format normalization (expanding tabs and stripping sequence area 73-80 in fixed format)."""

import re
from typing import List


def split_source_lines(text: str) -> List[str]:
    """Split source text on real line endings only (CRLF/CR/LF).

    Python splitlines() also splits on Unicode/control separators like
    \\x0b, \\x0c, \\x1c-\\x1e, \\x85, \\u2028, \\u2029, which can break mainframe
    source bytes transferred into text. A trailing line ending does not add an
    extra empty line.
    """
    if not text:
        return []
    lines = re.split(r"\r\n|\r|\n", text)
    if text.endswith(("\r", "\n")) and lines and lines[-1] == "":
        lines.pop()
    return lines


class FormatNormalizer:
    """Normalizes fixed-format COBOL and copybooks, expanding tabs and trimming to column 72."""

    _DEBUGGING_MODE_RE = re.compile(
        r"^\s*(?![\*/]).*\bSOURCE-COMPUTER\b.*\bWITH\s+DEBUGGING\s+MODE\b",
        re.IGNORECASE,
    )

    @staticmethod
    def normalize_fixed_format(content: str) -> str:
        lines = split_source_lines(content)
        # IBM default: D/d in indicator column (7) are comments unless WITH DEBUGGING MODE.
        debugging = any(
            FormatNormalizer._DEBUGGING_MODE_RE.match(line)
            for line in lines
            if line and not (len(line) >= 7 and line[6] in "*")
        )
        normalized_lines = []

        for line in lines:
            if "\t" in line:
                # Expand tabs using standard 4-column tab stops
                expanded = ""
                col = 0
                for ch in line:
                    if ch == "\t":
                        next_stop = ((col // 4) + 1) * 4
                        spaces = next_stop - col
                        expanded += " " * spaces
                        col = next_stop
                    else:
                        expanded += ch
                        col += 1
            else:
                expanded = line

            # Without debugging mode, treat fixed-format debug lines as comments so
            # EXEC CICS/SQL on those lines is not translated into live code.
            if (
                not debugging
                and len(expanded) >= 7
                and expanded[6] in ("D", "d")
            ):
                expanded = expanded[:6] + "*" + expanded[7:]

            # In IBM standard fixed format COBOL, columns 73-80 are identification/sequence fields
            # Truncating to column 72 prevents sequence numbers from leaking into Area B on replacement
            if len(expanded) > 72:
                # If column 7 is not comment and line extends past 72, truncate to 72
                expanded = expanded[:72].rstrip()

            normalized_lines.append(expanded)

        return "\n".join(normalized_lines) + ("\n" if content.endswith("\n") else "")

def wrap_fixed_format_line(line: str, limit: int = 72) -> List[str]:
    """Wrap a generated fixed-format COBOL line to <= limit cols using continuation.

    - Keeps comment/debug lines unchanged.
    - Tries to split on spaces outside string literals.
    - Continuation lines use column 7 '-' and indent to area B.
    """
    if len(line) <= limit:
        return [line]
    if len(line) > 6 and line[6] in ('*', '/', 'D', 'd'):
        return [line]
    prefix = line[:6] if len(line) >= 6 else "      "
    out = []
    cur = line
    while len(cur) > limit:
        in_quote: str | None = None
        cut = -1
        i = 0
        while i < min(len(cur), limit):
            ch = cur[i]
            if ch in ("'", '"'):
                if in_quote is None:
                    in_quote = ch
                elif in_quote == ch:
                    # doubled quote inside literal stays in quote
                    if i + 1 < len(cur) and cur[i + 1] == ch:
                        i += 1
                    else:
                        in_quote = None
            if in_quote is None and ch == ' ' and i >= 11:
                cut = i
            i += 1
        if cut <= 11:
            # look forward for a safe split point
            in_quote2: str | None = None
            j = 0
            cut2 = -1
            while j < len(cur):
                ch = cur[j]
                if ch in ("'", '"'):
                    if in_quote2 is None:
                        in_quote2 = ch
                    elif in_quote2 == ch:
                        if j + 1 < len(cur) and cur[j + 1] == ch:
                            j += 1
                        else:
                            in_quote2 = None
                if j >= limit and in_quote2 is None and ch == ' ':
                    cut2 = j
                    break
                j += 1
            cut = cut2
        if cut <= 11:
            # hard split (rare); avoid breaking inside quote if possible
            out.append(cur[:limit])
            cur = prefix + "-    " + cur[limit:].lstrip()
            continue
        head = cur[:cut].rstrip()
        tail = cur[cut:].lstrip()
        if not tail:
            out.append(head)
            cur = ""
            break
        out.append(head)
        cur = "      -    " + tail
    if cur:
        out.append(cur)
    return out


def wrap_fixed_format_text(text: str, limit: int = 72) -> str:
    if not text:
        return text
    out: List[str] = []
    for line in split_source_lines(text):
        out.extend(wrap_fixed_format_line(line, limit=limit))
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")

