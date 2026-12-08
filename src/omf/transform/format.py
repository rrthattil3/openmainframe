"""Source format normalization (expanding tabs and stripping sequence area 73-80 in fixed format)."""


class FormatNormalizer:
    """Normalizes fixed-format COBOL and copybooks, expanding tabs and trimming to column 72."""

    @staticmethod
    def normalize_fixed_format(content: str) -> str:
        lines = content.splitlines()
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

            # In IBM standard fixed format COBOL, columns 73-80 are identification/sequence fields
            # Truncating to column 72 prevents sequence numbers from leaking into Area B on replacement
            if len(expanded) > 72:
                # If column 7 is not comment and line extends past 72, truncate to 72
                expanded = expanded[:72].rstrip()

            normalized_lines.append(expanded)

        return "\n".join(normalized_lines) + ("\n" if content.endswith("\n") else "")
