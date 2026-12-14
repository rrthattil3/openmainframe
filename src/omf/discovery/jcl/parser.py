"""Deterministic JCL parser for AIR model generation."""

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from omf.model.air import ConstructStatus, JclDdStatement, JclJob, JclProc, JclStep


class JclParser:
    """Parses JCL jobs and procedures, resolving steps, DD statements, in-stream data, and conditions."""

    UTILITY_NAMES = {
        "IDCAMS", "SORT", "DFSORT", "IEBGENER", "IEFBR14",
        "IKJEFT01", "IKJEFT1B", "DFSRRC00", "DFHCSDUP", "FTP"
    }

    @classmethod
    def parse_text(cls, text: str, source_name: str = "<inline>") -> Tuple[List[JclJob], List[JclProc]]:
        """Parse JCL from an in-memory string (CICS internal-reader / JOBS TDQ)."""
        raw_lines = (text or "").splitlines(keepends=True)
        if raw_lines and not raw_lines[-1].endswith(("\n", "\r")):
            # splitlines(keepends=True) already preserves endings when present
            pass
        return cls._parse_lines(raw_lines, source_name)

    @classmethod
    def parse_file(cls, file_path: str) -> Tuple[List[JclJob], List[JclProc]]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_lines = fp.readlines()
        except Exception:
            return [], []
        return cls._parse_lines(raw_lines, file_path)

    @classmethod
    def _parse_lines(cls, raw_lines: List[str], file_path: str) -> Tuple[List[JclJob], List[JclProc]]:

        # Join continuations: a JCL line ending with a comma followed by next line starting with // and spaces
        logical_lines: List[str] = []
        instream_buffer: List[str] = []
        in_instream = False

        for line in raw_lines:
            stripped = line.rstrip("\r\n")

            if in_instream:
                if stripped.startswith("/*") or stripped.startswith("//"):
                    in_instream = False
                    logical_lines.append("\n".join(instream_buffer))
                    instream_buffer = []
                    if stripped.startswith("//") and not stripped.startswith("//*"):
                        logical_lines.append(stripped)
                        if re.search(r"\bDD\s+(\*|DATA)(?:\s|$|,)", stripped, re.IGNORECASE):
                            in_instream = True
                else:
                    instream_buffer.append(stripped)
                continue

            if stripped.startswith("//*"):
                continue  # JCL comment

            if stripped.startswith("//"):
                # Check for in-stream DD * or DD DATA
                if re.search(r"\bDD\s+(\*|DATA)(?:\s|$|,)", stripped, re.IGNORECASE):
                    in_instream = True
                    logical_lines.append(stripped)
                    continue

                if logical_lines and logical_lines[-1].rstrip().endswith(","):
                    # Continuation
                    continuation_part = re.sub(r"^//\s*", " ", stripped)
                    logical_lines[-1] += continuation_part
                else:
                    logical_lines.append(stripped)

        if in_instream and instream_buffer:
            logical_lines.append("\n".join(instream_buffer))

        jobs: List[JclJob] = []
        procs: List[JclProc] = []

        current_job: Optional[JclJob] = None
        current_proc: Optional[JclProc] = None
        current_step: Optional[JclStep] = None

        for stmt in logical_lines:
            if not stmt.startswith("//"):
                # In-stream data for the last DD
                if current_step and current_step.dds:
                    current_step.dds[-1].instream_data = stmt
                    current_step.dds[-1].is_instream = True
                continue

            # 1. Job Card
            job_m = re.match(r"^//\s*([A-Z0-9#@\$]+)\s+JOB\b(.*)", stmt, re.IGNORECASE)
            if job_m:
                jname = job_m.group(1).upper()
                current_job = JclJob(job_name=jname, source_file=file_path)
                jobs.append(current_job)
                current_proc = None
                current_step = None
                continue

            # 2. Proc Card
            proc_m = re.match(r"^//\s*([A-Z0-9#@\$]+)\s+PROC\b(.*)", stmt, re.IGNORECASE)
            if proc_m:
                pname = proc_m.group(1).upper()
                current_proc = JclProc(
                    proc_name=pname,
                    source_file=file_path,
                    defaults=_parse_symbolics(proc_m.group(2)),
                )
                procs.append(current_proc)
                current_job = None
                current_step = None
                continue

            set_m = re.match(r"^//\s*(?:[A-Z0-9#@\$]+\s+)?SET\s+(.*)", stmt, re.IGNORECASE)
            if set_m:
                values = _parse_symbolics(set_m.group(1))
                if current_job is not None:
                    current_job.symbolics.update(values)
                elif current_proc is not None:
                    current_proc.defaults.update(values)
                continue

            # 3. Exec Step
            exec_m = re.match(r"^//\s*([A-Z0-9#@\$]+)?\s+EXEC\s+(.*)", stmt, re.IGNORECASE)
            if exec_m:
                sname = (exec_m.group(1) or f"STEP{len(current_job.steps)+1 if current_job else 1}").upper()
                exec_args = exec_m.group(2)

                pgm = None
                proc = None
                parm = None
                cond = None

                pgm_m = re.search(r"\bPGM=([A-Z0-9#@\$]+)", exec_args, re.IGNORECASE)
                if pgm_m:
                    pgm = pgm_m.group(1).upper()
                else:
                    proc_m2 = re.search(r"\bPROC=([A-Z0-9#@\$]+)", exec_args, re.IGNORECASE)
                    if proc_m2:
                        proc = proc_m2.group(1).upper()
                    else:
                        first_tok = exec_args.split()[0].split(",")[0].strip().upper()
                        if first_tok:
                            proc = first_tok

                parm_m = re.search(r"\bPARM=(?:[\x27\x22]([^\x27\x22]*)[\x27\x22]|([^\s,]+))", exec_args, re.IGNORECASE)
                if parm_m:
                    parm = parm_m.group(1) or parm_m.group(2)

                cond_m = re.search(r"\bCOND=(?:\(([^\)]+)\)|([^\s,]+))", exec_args, re.IGNORECASE)
                if cond_m:
                    cond = cond_m.group(1) or cond_m.group(2)

                is_util = (pgm in cls.UTILITY_NAMES) if pgm else False

                current_step = JclStep(
                    step_name=sname,
                    exec_pgm=pgm,
                    exec_proc=proc,
                    parm=parm,
                    cond=cond,
                    is_utility=is_util,
                    utility_name=pgm if is_util else None,
                    symbolics=_parse_symbolics(exec_args) if proc else {},
                )

                if current_job:
                    current_job.steps.append(current_step)
                elif current_proc:
                    current_proc.steps.append(current_step)
                continue

            # 4. DD Statement
            dd_m = re.match(r"^//\s*([A-Z0-9#@\$]+)?\s+DD\b(.*)", stmt, re.IGNORECASE)
            if dd_m and current_step:
                dd_name = (dd_m.group(1) or "").upper()
                dd_body = dd_m.group(2)

                is_dummy = bool(re.search(r"\bDUMMY\b", dd_body, re.IGNORECASE))
                is_instream = bool(re.search(r"(?:^|\s)(\*|DATA)(?:\s|$|,)", dd_body, re.IGNORECASE))

                dsn = None
                # Allow & for JCL symbolics (e.g. DSN=&LBNM..CNTL(MEMBER))
                dsn_m = re.search(
                    r"\b(?:DSN|DSNAME)=([A-Z0-9#@$&\.\+\-\(\)]+)",
                    dd_body,
                    re.IGNORECASE,
                )
                if dsn_m:
                    dsn = dsn_m.group(1).upper()

                disp = None
                disp_m = re.search(r"\bDISP=(?:\(([^\)]+)\)|([^\s,]+))", dd_body, re.IGNORECASE)
                if disp_m:
                    disp = disp_m.group(1) or disp_m.group(2)

                sysout = None
                sysout_m = re.search(r"\bSYSOUT=([^\s,]+)", dd_body, re.IGNORECASE)
                if sysout_m:
                    sysout = sysout_m.group(1)

                recfm = None
                recfm_m = re.search(r"\bRECFM=([A-Z]+)", dd_body, re.IGNORECASE)
                if recfm_m:
                    recfm = recfm_m.group(1).upper()

                lrecl = None
                lrecl_m = re.search(r"\bLRECL=([0-9]+)", dd_body, re.IGNORECASE)
                if lrecl_m:
                    lrecl = int(lrecl_m.group(1))

                current_step.dds.append(
                    JclDdStatement(
                        name=dd_name,
                        dsn=dsn,
                        disp=disp,
                        sysout=sysout,
                        is_dummy=is_dummy,
                        is_instream=is_instream,
                        recfm=recfm,
                        lrecl=lrecl,
                    )
                )

        return jobs, procs


def _parse_symbolics(text: str) -> dict:
    from omf.runtime.jes.expand import parse_symbolics

    return parse_symbolics(text)
