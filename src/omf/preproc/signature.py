"""Canonical construct signatures for deterministic and cached mapping."""

from __future__ import annotations

import hashlib
import re
from typing import Optional


_FIXED_INDICATORS = set(" */Dd-$")


def strip_fixed_format_sequence_areas(text: str) -> str:
    """Remove fixed-format sequence artifacts (cols 1-6 and 73-80) when applicable.

    This targets COBOL fixed-format card layout. It is conservative: it only
    strips the sequence-number area (1-6) when the indicator column (7) looks
    like a fixed-format indicator and the sequence area contains only digits/spaces.
    Column 73-80 is stripped when a line extends past column 72.
    """
    if not text:
        return ""
    raw_lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned: list[str] = []
    for line in raw_lines:
        # Only trim col 73-80 for multi-line fixed-format card images. Single-line
        # collapsed SQL/EXEC statements are not fixed-format and must not be truncated.
        if len(raw_lines) > 1 and len(line) > 72:
            line = line[:72]
        if len(line) >= 7:
            seq = line[:6]
            indicator = line[6]
            if indicator in _FIXED_INDICATORS and all(ch.isdigit() or ch == " " for ch in seq):
                line = "      " + line[6:]
        # For short lines that still carry sequence artifacts like "061700 SYNCPOINT 061800"
        # inside extracted EXEC bodies, remove leading sequence token only when followed
        # by a fixed-format indicator or a known EXEC verb-like token boundary in the raw line.
        cleaned.append(line.rstrip("\n"))
    return "\n".join(cleaned)


def clean_exec_statement(statement: str) -> str:
    """Clean an extracted EXEC statement for verb detection/canonicalization.

    Removes fixed-format sequence areas and collapses whitespace. Legitimate numeric
    operands inside code are preserved because only sequence areas/boundary artifacts
    are targeted.
    """
    text = strip_fixed_format_sequence_areas(statement or "")
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    # Safety net for residual leading fixed-format sequence-number tokens after
    # extraction/collapse. Only strip when followed by an alphabetic verb token.
    text = re.sub(r"^(?:\d{6}\s+)(?=[A-Za-z])", "", text)
    # Safety net for residual trailing sequence-number artifacts (cols 73-80 or
    # card sequence tokens) that survived line-based stripping. Restrict to
    # 8-digit tokens or 6+ digit tokens with leading zeros to avoid stripping
    # legitimate numeric operands.
    text = re.sub(r"(?:\s+0\d{5,7})+$", "", text)
    text = re.sub(r"(?:\s+\d{8})+$", "", text)
    return " ".join(text.split()).strip()


def canonicalize_statement(statement: str) -> str:
    """Normalize a construct without changing its semantic tokens.

    Whitespace is collapsed, case is upper-cased, and quoted literals become
    placeholders so cache keys are stable across formatting differences.
    Data-names are preserved.
    """
    text = clean_exec_statement(statement)
    text = text.upper()
    text = re.sub(r"'(?:[^']|'')*'", "'LIT'", text)
    text = re.sub(r'"(?:[^"]|"")*"', '"LIT"', text)
    return text.strip()


def signature_hash(kind: str, canonical: str, dialect: str, abi_version: str, prompt_version: str) -> str:
    payload = "\n".join(
        [
            (kind or "OTHER").upper(),
            canonical or "",
            (dialect or "auto").lower(),
            abi_version or "",
            prompt_version or "",
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def first_verb(statement: str) -> str:
    tokens = canonicalize_statement(statement).split()
    return tokens[0] if tokens else ""


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("latin-1", errors="replace")).hexdigest()


def redact_for_cache(statement: str, limit: int = 240) -> str:
    """Store only a canonical, truncated form. Never persist secrets or raw files."""
    canon = canonicalize_statement(statement)
    if len(canon) > limit:
        return canon[: limit - 3] + "..."
    return canon


def looks_like_secret(text: Optional[str]) -> bool:
    if not text:
        return False
    upper = text.upper()
    markers = ("API_KEY", "PASSWORD", "SECRET", "BEGIN PRIVATE", "AKIA")
    return any(m in upper for m in markers)
