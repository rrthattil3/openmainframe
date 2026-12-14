"""Expand discovered JCL procedures and simple symbolics."""

from __future__ import annotations

import re
from typing import Dict, Optional

from omf.model.air import JclDdStatement, JclJob, JclProc, JclStep


_SYM = re.compile(r"&([A-Z0-9#@\$]+)(\.)?", re.IGNORECASE)
_ASSIGN = re.compile(
    r"([A-Z0-9#@\$]+)\s*=\s*(?:'([^']*)'|\"([^\"]*)\"|([^\s,]+))",
    re.IGNORECASE,
)


def parse_symbolics(text: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for match in _ASSIGN.finditer(text or ""):
        value = match.group(2) or match.group(3) or match.group(4) or ""
        found[match.group(1).upper()] = value
    return found


def expand_job(job: JclJob, procs: Optional[Dict[str, JclProc]] = None) -> JclJob:
    """Return a job whose EXEC PROC steps are expanded, or marked not-run."""
    catalog = procs or {}
    expanded = job.model_copy(deep=True)
    job_symbols = _resolve_symbol_table(dict(expanded.symbolics))
    expanded.symbolics = job_symbols
    steps = []
    for step in expanded.steps:
        if step.exec_proc and not step.exec_pgm:
            steps.extend(_expand_proc_step(step, catalog, job_symbols))
            continue
        _apply(step, job_symbols)
        if _unresolved(step):
            step.not_run_reason = "unresolved symbolic"
            step.exec_pgm = None
        steps.append(step)
    expanded.steps = steps
    return expanded


def _resolve_symbol_table(symbols: Dict[str, str]) -> Dict[str, str]:
    """Resolve nested SET values (e.g. LBNM=&CODER..M2.APP with CODER=AWS)."""
    out = {k.upper(): v for k, v in symbols.items()}
    for _ in range(16):
        changed = False
        for key, value in list(out.items()):
            new_value = _subst(value, out)
            if new_value != value:
                out[key] = new_value
                changed = True
        if not changed:
            break
    return out


def _expand_proc_step(step: JclStep, procs: Dict[str, JclProc], job_symbols: Dict[str, str]) -> list:
    proc = procs.get((step.exec_proc or "").upper())
    if proc is None:
        step.not_run_reason = f"PROC {step.exec_proc} was not found in the source root"
        step.exec_pgm = None
        step.exec_proc = None
        return [step]
    symbols = _resolve_symbol_table({**dict(proc.defaults), **job_symbols, **step.symbolics})
    out = []
    for inner in proc.steps:
        copy = inner.model_copy(deep=True)
        if copy.exec_proc and not copy.exec_pgm:
            copy.not_run_reason = f"nested PROC {copy.exec_proc} is ambiguous"
            copy.exec_pgm = None
            copy.exec_proc = None
            out.append(copy)
            continue
        _apply(copy, symbols)
        if _unresolved(copy):
            copy.not_run_reason = "unresolved symbolic"
            copy.exec_pgm = None
        prefix = step.step_name or "PROC"
        copy.step_name = f"{prefix}.{copy.step_name}"[:16]
        out.append(copy)
    return out or [_empty_proc(step)]


def _empty_proc(step: JclStep) -> JclStep:
    step.not_run_reason = f"PROC {step.exec_proc} has no steps"
    step.exec_pgm = None
    step.exec_proc = None
    return step


def _apply(step: JclStep, symbols: Dict[str, str]) -> None:
    step.parm = _subst(step.parm, symbols)
    step.exec_pgm = _subst(step.exec_pgm, symbols)
    for dd in step.dds:
        _apply_dd(dd, symbols)


def _apply_dd(dd: JclDdStatement, symbols: Dict[str, str]) -> None:
    dd.dsn = _subst(dd.dsn, symbols)
    dd.instream_data = _subst(dd.instream_data, symbols)


def _subst(value: Optional[str], symbols: Dict[str, str]) -> Optional[str]:
    if not value or "&" not in value:
        return value

    def repl(match: re.Match) -> str:
        name = match.group(1).upper()
        if name not in symbols:
            return match.group(0)
        return symbols[name]

    cur = value
    for _ in range(16):
        nxt = _SYM.sub(repl, cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _unresolved(step: JclStep) -> bool:
    fields = [step.parm or "", step.exec_pgm or ""]
    fields.extend((dd.dsn or "") for dd in step.dds)
    return any("&" in field for field in fields)
