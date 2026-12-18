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
