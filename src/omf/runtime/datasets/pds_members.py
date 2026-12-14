"""Resolve JCL PDS-style DSN=lib(MEMBER) to evidenced local control-card files.

Qualifier-driven only (no application-specific DSN hardcoding). Unique match required.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# Last DSN qualifier → (directory name candidates, file extension candidates)
_QUALIFIER_MAP: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "CNTL": (("ctl", "cntl"), (".ctl",)),
    "CTL": (("ctl", "cntl"), (".ctl",)),
    "JCL": (("jcl",), (".jcl", ".JCL")),
    "PROC": (("proc", "prc"), (".prc", ".proc", ".PROC")),
    "PRC": (("proc", "prc"), (".prc", ".proc", ".PROC")),
}


def library_dirs_and_exts(pds_base_dsn: str) -> Optional[Tuple[Tuple[str, ...], Tuple[str, ...]]]:
    """Return dir/ext candidates from the last qualifier of ``pds_base_dsn``, or None."""
    base = (pds_base_dsn or "").strip().upper().rstrip(".")
    if not base:
        return None
    qual = base.rsplit(".", 1)[-1]
    return _QUALIFIER_MAP.get(qual)


def resolve_pds_member_file(
    pds_base_dsn: str,
    member: str,
    search_roots: Sequence[Path],
) -> Tuple[Optional[Path], str]:
    """Locate a unique local file for ``pds_base_dsn(member)``.

    Returns ``(path, reason)``. ``path`` is set only on a unique match; ``reason``
    explains miss/ambiguity for diagnostics.
    """
    member_u = (member or "").strip().upper()
    if not member_u:
        return None, "empty member name"
    mapped = library_dirs_and_exts(pds_base_dsn)
    if not mapped:
        return None, f"no library qualifier mapping for DSN '{pds_base_dsn}'"
    dir_names, exts = mapped

    candidates: List[Path] = []
    seen = set()
    for root in search_roots:
        if root is None:
            continue
        root = Path(root)
        if not root.is_dir():
            continue
        for dir_name in dir_names:
            for path in _iter_dir_named(root, dir_name):
                for ext in exts:
                    for hit in path.glob(f"*{ext}"):
                        if not hit.is_file():
                            continue
                        if hit.stem.upper() != member_u:
                            continue
                        key = str(hit.resolve())
                        if key in seen:
                            continue
                        seen.add(key)
                        candidates.append(hit.resolve())

    if not candidates:
        return None, f"no file for member '{member_u}' under {dir_names}{exts}"
    if len(candidates) > 1:
        shown = ", ".join(str(p) for p in candidates[:5])
        return None, f"ambiguous member '{member_u}': {shown}"
    return candidates[0], ""


def _iter_dir_named(root: Path, dir_name: str) -> Iterable[Path]:
    """Yield directories named ``dir_name`` (case-insensitive) under ``root``."""
    want = dir_name.lower()
    try:
        for p in root.rglob("*"):
            if p.is_dir() and p.name.lower() == want:
                yield p
    except OSError:
        return
