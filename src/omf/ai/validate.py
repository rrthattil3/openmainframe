"""Deterministic validation gate for AI-proposed keyword mappings."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from omf.preproc.abi import ABI_ENTRYPOINTS
from omf.preproc.signature import looks_like_secret


REQUIRED_KEYS = (
    "construct_kind",
    "canonical_construct",
    "supported",
    "abi_call",
    "emission",
    "reason",
    "alters_business_logic",
    "touches_app_source",
)


def parse_mapping_json(text: str) -> Tuple[Dict[str, Any], List[str]]:
    raw = (text or "").strip()
    if not raw:
        return {}, ["AI response was empty."]
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
    except Exception as exc:
        return {}, [f"AI response is not JSON: {exc}"]
    if not isinstance(data, dict):
        return {}, ["AI response JSON must be an object."]
    return data, []


def validate_mapping(data: Dict[str, Any], *, skip_compile_smoke: bool = False) -> Tuple[bool, List[str], str]:
    """Return (ok, errors, evidence)."""
    errors: List[str] = []
    for key in REQUIRED_KEYS:
        if key not in data:
            errors.append(f"Missing required field '{key}'.")
    if errors:
        return False, errors, "schema"

    if looks_like_secret(json.dumps(data)):
        errors.append("Mapping payload appears to contain secret material.")

    if bool(data.get("alters_business_logic")):
        errors.append("Mapping alters business logic and was rejected.")
    if bool(data.get("touches_app_source")):
        errors.append("Mapping touches application source and was rejected.")

    abi = str(data.get("abi_call") or "").upper()
    if abi not in ABI_ENTRYPOINTS and abi not in ("NONE", ""):
        errors.append(f"abi_call '{abi}' is not a versioned OMF ABI entry point.")

    emission = str(data.get("emission") or "")
    if re.search(r"\b(OPEN\s+OUTPUT|REWRITE\s+|DELETE\s+FILE)\b", emission, re.IGNORECASE):
        errors.append("Emission contains file-rewrite operations and was rejected.")
    if re.search(r"(?i)(\.\./app/|/app/|\.omf/generated/cbl)", emission):
        errors.append("Emission references application or canonical rewrite paths.")

    supported = bool(data.get("supported"))
    upper = emission.upper()
    has_call = any(f"CALL '{name}'" in upper or f'CALL "{name}"' in upper for name in ABI_ENTRYPOINTS)
    has_nonsuccess = bool(
        re.search(r"MOVE\s+-?\d+\s+TO\s+SQLCODE", upper)
        or re.search(r"MOVE\s+16\s+TO\s+.*RESP", upper)
        or re.search(r"MOVE\s+'II'\s+TO\s+DIBSTAT", upper)
        or "UNSUPPORTED" in upper
    )
    if supported and not has_call:
        errors.append("Supported mappings must emit a versioned OMF ABI CALL.")
    if not supported and not has_nonsuccess:
        errors.append("Unsupported mappings must emit an explicit non-success status.")
    if supported and re.search(r"MOVE\s+0\s+TO\s+SQLCODE", upper) and "CALL '" not in upper:
        errors.append("Fabricated SQLCODE success without an ABI call was rejected.")

    evidence = "policy"
    if not errors and not skip_compile_smoke and supported and emission.strip():
        smoke_ok, smoke_msg = _compile_smoke(emission)
        evidence = smoke_msg
        if not smoke_ok:
            errors.append(f"Compile smoke test failed: {smoke_msg}")
    elif skip_compile_smoke:
        evidence = "policy-only; compile smoke skipped"

    return len(errors) == 0, errors, evidence


def _compile_smoke(emission: str) -> Tuple[bool, str]:
    cobc = shutil.which("cobc")
    if not cobc:
        return True, "compile-smoke-skipped-no-cobc"
    program = f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. OMFMAP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 OMF-CICS-CMD PIC X(16).
       01 OMF-CICS-ARG1 PIC X(16).
       01 OMF-CICS-ARG2 PIC X(16).
       01 OMF-CICS-RESP PIC S9(8) COMP.
       01 OMF-CICS-RESP2 PIC S9(8) COMP.
       01 OMF-SQL-OP PIC X(16).
       01 OMF-SQL-STMT PIC X(64).
       01 SQLCODE PIC S9(9) COMP.
       01 SQLSTATE PIC X(5).
       01 DIBSTAT PIC X(2).
       01 OMF-DLI-FUNC PIC X(4).
       01 OMF-DLI-SEG PIC X(8).
       PROCEDURE DIVISION.
{emission}
           STOP RUN.
"""
    try:
        with tempfile.TemporaryDirectory(prefix="omf-map-smoke-") as tmp:
            src = Path(tmp) / "omfmap.cbl"
            src.write_text(program, encoding="latin-1")
            res = subprocess.run(
                [cobc, "-fsyntax-check", "-std=ibm", "-free" if emission.lstrip().startswith("*>") else "-std=ibm", str(src)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="backslashreplace",
                timeout=30,
            )
            # Retry fixed-format if free-form flag combination failed to parse.
            if res.returncode != 0:
                res = subprocess.run(
                    [cobc, "-fsyntax-check", "-std=ibm", str(src)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="backslashreplace",
                    timeout=30,
                )
            if res.returncode != 0:
                err = (res.stderr or res.stdout or "syntax check failed").strip().splitlines()
                return False, err[0][:180] if err else "syntax check failed"
    except Exception as exc:
        return False, str(exc)[:180]
    return True, "compile-smoke-ok"
