"""Declared encoding helpers for dataset load profiles.

Default profile remains ASCII so existing loads are unchanged. ``ebcdic`` uses
code page 037. COMP-3 unpack is available for explicit callers; it is not applied
silently to opaque record images.
"""

from __future__ import annotations


def decode_record(payload: bytes, profile: str = "ascii") -> bytes:
    mode = (profile or "ascii").strip().lower()
    if mode in ("ascii", "latin-1", "latin1", ""):
        return payload
    if mode == "ebcdic":
        return payload.decode("cp037", errors="replace").encode("latin-1", errors="replace")
    if mode == "auto":
        if not payload:
            return payload
        high = sum(1 for b in payload if b >= 0x80)
        if high * 2 > len(payload):
            return payload.decode("cp037", errors="replace").encode("latin-1", errors="replace")
        # EBCDIC fixed-width data often has many 0x40 spaces and 0xC1-0xF9 alnum bytes.
        ebcdic_space = payload.count(0x40)
        ebcdic_alnum = sum(1 for b in payload if 0xC1 <= b <= 0xC9 or 0xD1 <= b <= 0xD9 or 0xE2 <= b <= 0xE9 or 0xF0 <= b <= 0xF9)
        ascii_space = payload.count(0x20)
        if ebcdic_space > ascii_space and (ebcdic_space + ebcdic_alnum) * 2 > len(payload):
            return payload.decode("cp037", errors="replace").encode("latin-1", errors="replace")
        return payload
    raise ValueError(f"Unknown encoding profile '{profile}'")


def unpack_comp3(data: bytes) -> int:
    """Unpack a packed-decimal (COMP-3) field. Sign nibble C/F positive, D negative."""
    if not data:
        return 0
    digits = []
    for i, byte in enumerate(data):
        hi = (byte >> 4) & 0x0F
        lo = byte & 0x0F
        if i == len(data) - 1:
            digits.append(str(hi))
            sign = lo
        else:
            digits.append(str(hi))
            digits.append(str(lo))
    number = int("".join(digits) or "0")
    if sign == 0x0D:
        number = -number
    return number
