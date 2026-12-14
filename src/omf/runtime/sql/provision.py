"""Evidenced DB2 schema/seed provisioning helpers (no invented business data)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


_SEED_PARM_RE = re.compile(
    r"RUN\s+PROGRAM\s*\(\s*([A-Z0-9_$#@\-]+)\s*\)[\s\S]{0,400}?PARM\s*\(\s*'([^']+)'\s*\)",
    re.IGNORECASE,
)


def discover_evidenced_seed_programs(source_root: Path) -> List[Dict[str, str]]:
    """Find RUN PROGRAM(...) PARM('...') seed invocations in setup/install artifacts."""
    root = Path(source_root)
    found: List[Dict[str, str]] = []
    seen = set()
    if not root.is_dir():
        return found
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in (".jcl", ".j2", ".sh", ".txt", ".md"):
            # Also allow extensionless under .setup
            if ".setup" not in path.parts and "install" not in {p.lower() for p in path.parts}:
                continue
        try:
            text = path.read_text(encoding="latin-1", errors="ignore")
        except Exception:
            continue
        for m in _SEED_PARM_RE.finditer(text):
            pgm = m.group(1).upper()
            parm = m.group(2)
            key = (pgm, parm)
            if key in seen:
                continue
            seen.add(key)
            found.append({"program": pgm, "parm": parm, "source": str(path)})
    return found


def provision_schema(
    db: Any,
    tables: Dict[str, Any],
) -> Tuple[List[str], List[Dict[str, str]]]:
    from omf.runtime.sql.ddl import apply_discovered_ddl

    return apply_discovered_ddl(db, tables)


def format_seed_instructions(seeds: List[Dict[str, str]], *, built: Optional[List[str]] = None) -> str:
    """Human-readable next steps for evidenced seed programs (no fabricated rows)."""
    if not seeds:
        return (
            "No evidenced seed program (RUN PROGRAM ... PARM) found under setup/install artifacts. "
            "Schema-only provisioning is complete; tables may be empty until authoritative seed data exists."
        )
    built_set = {b.upper() for b in (built or [])}
    lines = ["Evidenced seed program(s) (run after `omf build`; do not invent static rows):"]
    for s in seeds:
        pgm = s["program"]
        status = "binary available" if pgm in built_set else "build required"
        lines.append(f"  - {pgm} PARM('{s['parm']}')  [{status}; from {s['source']}]")
    lines.append(
        "Example: after build, use `omf run job --file <evidenced-insert-jcl>` "
        "or cobcrun with the same PARM against the compiled module."
    )
    return "\n".join(lines)
