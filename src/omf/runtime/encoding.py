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


def pack_comp3(value: int, length: int) -> bytes:
    """Pack a signed integer into a COMP-3 (packed decimal) field of ``length`` bytes."""
    if length <= 0:
        return b""
    negative = value < 0
    digits = f"{abs(int(value))}"
    # length bytes hold (2*length - 1) digits + 1 sign nibble
    max_digits = 2 * length - 1
    if len(digits) > max_digits:
        digits = digits[-max_digits:]
    digits = digits.zfill(max_digits)
    out = bytearray(length)
    di = 0
    for i in range(length - 1):
        out[i] = ((ord(digits[di]) - 48) << 4) | (ord(digits[di + 1]) - 48)
        di += 2
    sign = 0x0D if negative else 0x0C
    out[length - 1] = ((ord(digits[di]) - 48) << 4) | sign
    return bytes(out)
