"""JES Batch Job Executor executing JCL jobs, steps, utilities, and COBOL programs."""

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from omf.model.air import AIRModel, JclJob, JclStep, JclDdStatement
from omf.runtime.datasets.manager import DatasetManager, parse_dsn_reference
from omf.runtime.datasets.pds_members import resolve_pds_member_file
from omf.runtime.jes.spool import JobSpool
from omf.runtime.utilities.registry import UtilityRegistry


class JesJobExecutor:
    """Executes MVS batch jobs, managing steps, DD mappings, utilities, and COBOL runtimes."""

    def __init__(
        self,
        dataset_mgr: DatasetManager,
        base_dir: Optional[Path] = None,
        build_dir: Optional[Path] = None,
        spool_dir: Optional[Path] = None,
        air: Optional[AIRModel] = None,
        config: Optional[Any] = None,
    ):
        self.dataset_mgr = dataset_mgr
        self.base_dir = (base_dir or Path.cwd()).resolve()
        self.build_dir = (build_dir or self.base_dir / ".omf" / "build").resolve()
        self.spool_dir = (spool_dir or self.base_dir / ".omf" / "spool").resolve()
        self.air = air
        self.config = config
        self.utility_reg = UtilityRegistry(self.dataset_mgr, base_dir=self.base_dir)
        self._last_ikjeft01_not_run: List[Dict[str, str]] = []
        self._last_pds_member_notes: List[Dict[str, str]] = []

    def run_job(self, job: JclJob) -> Dict[str, Any]:
        """Executes a discovered or parsed JclJob."""
        from omf.runtime.jes.expand import expand_job

        procs = self.air.procs if self.air is not None else {}
        job = expand_job(job, procs)
        spool = JobSpool(self.spool_dir, job.job_name)
        max_cc = 0
        step_ccs: Dict[str, int] = {}
        not_run: List[Dict[str, str]] = []
        ran_codes: List[str] = []

        # Working temporary directory for job-level temporary datasets (&&TEMP)
        with tempfile.TemporaryDirectory(prefix=f"omf_job_{job.job_name}_") as job_tmp_dir:
            tmp_path = Path(job_tmp_dir)

            for step in job.steps:
                pgm = (step.exec_pgm or "").upper()
                if step.not_run_reason:
                    self._log_not_run(spool, step, pgm or (step.exec_proc or ""), step.not_run_reason, step_ccs, not_run)
                    max_cc = max(max_cc, 8)
                    continue

                # 1. Evaluate condition
                if self._should_skip_step(step, step_ccs):
                    spool.log_step(step.step_name, pgm, 0, stdout="STEP BYPASSED BY COND EVALUATION")
                    continue

                # DD map by uppercase DD name
                dd_map = {d.name.upper(): d for d in step.dds}

                # 2. Setup DD mapping and environment variables
                step_env, dd_file_map, cleanups = self._setup_step_dds(dd_map, tmp_path)
                for note in getattr(self, "_last_pds_member_notes", []) or []:
                    not_run.append(
                        {
                            "kind": "jcl",
                            "statement": f"DD {note.get('dd', '')}",
                            "reason": (
                                f"PDS member unresolved: {note.get('dsn', '')} "
                                f"({note.get('reason', '')})"
                            ),
                        }
                    )

                start_time = time.time()
                cc = 0
                stdout = ""
                stderr = ""
                step_not_run = ""

                try:
                    # 3. Dispatch execution
                    # Handle TSO runner IKJEFT01
                    if pgm == "IKJEFT01":
                        self._last_ikjeft01_not_run = []
                        cc, stdout, stderr = self._run_ikjeft01(dd_map, step_env)
                        admin_not_run = list(getattr(self, "_last_ikjeft01_not_run", []) or [])
                        if admin_not_run:
                            for item in admin_not_run:
                                not_run.append(item)
                        if "No target program" in (stderr or ""):
                            step_not_run = stderr
                        elif cc >= 8 and not admin_not_run and (stderr or "").strip():
                            step_not_run = stderr.strip()

                    # Handle IMS runner DFSRRC00
                    elif pgm == "DFSRRC00":
                        cc, stdout, stderr = self._run_dfsrrc00(step.parm or "", dd_map, step_env)
                        if "No target program" in (stderr or ""):
                            step_not_run = stderr

                    # Standard Utilities (IDCAMS, SORT, IEBGENER, IEFBR14)
                    elif self.utility_reg.is_utility(pgm):
                        util = self.utility_reg.get_utility(pgm)
                        sysin_text = self._get_sysin_text(dd_map)
                        cc = util.execute(step.step_name, step.parm or "", dd_map, sysin_text)
                        stdout = f"UTILITY {pgm} EXECUTED WITH CC={cc:04d}"
                        if getattr(util, "last_not_run", ""):
                            stderr = util.last_not_run
                            step_not_run = util.last_not_run

                    # Common SAS/Easytrieve utility program names (evidence-based JCL convention).
                    elif pgm in ("SAS", "SASXA1") and dd_map.get("SYSIN") and getattr(dd_map.get("SYSIN"), "inline_data", None):
                        # SYSIN contains SAS source
                        import tempfile
                        from pathlib import Path as _P
                        with tempfile.TemporaryDirectory(prefix="omf_sas_") as td:
                            src = _P(td) / "SYSIN.sas"
                            src.write_text(dd_map["SYSIN"].inline_data, encoding="utf-8")
                            cc, stdout, stderr = self._run_sas_program(str(src), dd_map, step_env)
                        if cc != 0:
                            step_not_run = (stderr or "").strip()

                    elif pgm in ("EZTPA00", "EZTPROC", "EZT") and dd_map.get("SYSIN") and getattr(dd_map.get("SYSIN"), "inline_data", None):
                        import tempfile
                        from pathlib import Path as _P
                        with tempfile.TemporaryDirectory(prefix="omf_ezt_") as td:
                            src = _P(td) / "SYSIN.ezt"
                            src.write_text(dd_map["SYSIN"].inline_data, encoding="utf-8")
                            cc, stdout, stderr = self._run_easytrieve_program(str(src), dd_map, step_env)
                        if cc != 0:
                            step_not_run = (stderr or "").strip()

                    # Compiled COBOL Program
                    else:
                        reason = self._non_cobol_reason(pgm)
                        if reason and reason.startswith("__OMF_SAS__::"):
                            src = reason.split("::", 1)[1]
                            cc, stdout, stderr = self._run_sas_program(src, dd_map, step_env)
                            if cc != 0:
                                step_not_run = (stderr or "").strip()
                        elif reason and reason.startswith("__OMF_EZT__::"):
                            src = reason.split("::", 1)[1]
                            cc, stdout, stderr = self._run_easytrieve_program(src, dd_map, step_env)
                            if cc != 0:
                                step_not_run = (stderr or "").strip()
                        elif reason and reason.startswith("__OMF_REXX__::"):
                            src = reason.split("::", 1)[1]
                            cc, stdout, stderr = self._run_rexx_program(src, dd_map, step_env)
                            if cc != 0:
                                step_not_run = (stderr or "").strip()
                        elif reason:
                            cc, stdout, stderr = 8, "", reason
                            step_not_run = reason
                        else:
                            cc, stdout, stderr = self._run_cobol_program(pgm, step.parm, dd_map, step_env)
                            if cc == 8 and "not found" in (stderr or "").lower():
                                step_not_run = stderr.strip()

                except Exception as e:
                    cc = 12
                    stderr = f"Job step execution error: {e}"

                duration = time.time() - start_time
                step_ccs[step.step_name] = cc
                max_cc = max(max_cc, cc)

                # 4. Post-step DD disposition handling (saving output files back to DatasetManager)
                self._handle_post_step_disposition(dd_map, dd_file_map)

                # Clean up step-level temp resources
                for c in cleanups:
                    try:
                        if c.is_file():
                            c.unlink()
                    except Exception:
                        pass

                step_status = "not-run" if step_not_run else ""
                if step_not_run:
                    not_run.append({"kind": "jcl", "statement": pgm or step.step_name, "reason": step_not_run})
                elif cc == 0:
                    ran_codes.append("0")
                else:
                    ran_codes.append(str(cc))
                spool.log_step(step.step_name, pgm, cc, stdout, stderr, duration, status=step_status)

                # If severe abend (CC >= 16), terminate job
                if cc >= 16:
                    break

        result = spool.finalize(max_cc)
        result["not_run"] = not_run
        result["ran_codes"] = ran_codes
        return result

    def _log_not_run(self, spool, step, program, reason, step_ccs, not_run) -> None:
        step_ccs[step.step_name] = 8
        not_run.append({"kind": "jcl", "statement": program or step.step_name, "reason": reason})
        spool.log_step(step.step_name, program or step.step_name, 8, stdout=reason, status="not-run")

    def _should_skip_step(self, step: JclStep, step_ccs: Dict[str, int]) -> bool:
        """Evaluates COND=(code, operator) on the step."""
        if not step.cond:
            return False

        # Parse COND=(code, op) or stored "code,op" e.g. (4, LT) -> skip if 4 < previous_cc
        m = re.search(r"\(?\s*(\d+)\s*,\s*([A-Z]{2})\s*\)?", step.cond, re.IGNORECASE)
        if not m:
            return False

        threshold = int(m.group(1))
        op = m.group(2).upper()

        for prev_step, prev_cc in step_ccs.items():
            if op == "EQ" and threshold == prev_cc:
                return True
            elif op == "NE" and threshold != prev_cc:
                return True
            elif op == "GT" and threshold > prev_cc:
                return True
            elif op == "LT" and threshold < prev_cc:
                return True
            elif op == "GE" and threshold >= prev_cc:
                return True
            elif op == "LE" and threshold <= prev_cc:
                return True

        return False

    def _pds_search_roots(self) -> List[Path]:
        roots: List[Path] = []
        if self.air is not None:
            src = getattr(self.air, "source_root", None)
            if src:
                roots.append(Path(src))
        roots.append(self.base_dir)
        # Dedupe while preserving order
        seen = set()
        out: List[Path] = []
        for r in roots:
            key = str(r.resolve()) if r.exists() else str(r)
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
        return out

    def _setup_step_dds(
        self, dd_map: Dict[str, JclDdStatement], job_tmp_dir: Path
    ) -> Tuple[Dict[str, str], Dict[str, Path], List[Path]]:
        """Maps step DDs to physical files, environment variables, and buffers."""
        env = dict(os.environ)
        dd_file_map: Dict[str, Path] = {}
        cleanups: List[Path] = []
        member_notes: List[Dict[str, str]] = []

        # Ensure GnuCOBOL library path includes build directory and native bridge
        build_str = str(self.build_dir)
        cur_cob_lib = env.get("COB_LIBRARY_PATH", "")
        cob_parts = [p for p in cur_cob_lib.split(os.pathsep) if p]
        if build_str not in cob_parts:
            env["COB_LIBRARY_PATH"] = os.pathsep.join([build_str] + cob_parts) if cob_parts else build_str
        else:
            env["COB_LIBRARY_PATH"] = cur_cob_lib
        env["DYLD_LIBRARY_PATH"] = f"{self.build_dir}:{env.get('DYLD_LIBRARY_PATH', '')}"
        env["LD_LIBRARY_PATH"] = f"{self.build_dir}:{env.get('LD_LIBRARY_PATH', '')}"

        for name_upper, dd in dd_map.items():
            # 1. Resolve target physical file
            target_file: Optional[Path] = None

            # Prefer instream DD * when present (even if DSN also set)
            if dd.is_instream and dd.instream_data:
                target_file = job_tmp_dir / f"{name_upper}.in"
                target_file.write_text(dd.instream_data, encoding="latin-1")
                dd_file_map[name_upper] = target_file
                cleanups.append(target_file)

            elif dd.dsn:
                _base, member = parse_dsn_reference(dd.dsn)
                if member:
                    path, reason = resolve_pds_member_file(
                        _base, member, self._pds_search_roots()
                    )
                    target_file = job_tmp_dir / f"{name_upper}.dat"
                    if path is not None:
                        target_file.write_bytes(path.read_bytes())
                    else:
                        target_file.write_bytes(b"")
                        member_notes.append(
                            {
                                "dd": name_upper,
                                "dsn": dd.dsn.upper(),
                                "reason": reason or "pds member not resolved",
                            }
                        )
                    dd_file_map[name_upper] = target_file
                else:
                    resolved_dsn = self.dataset_mgr.resolve_dsn(dd.dsn)
                    records = self.dataset_mgr.browse_records(resolved_dsn)
                    target_file = job_tmp_dir / f"{name_upper}.dat"
                    ds_info = {}
                    try:
                        ds_info = self.dataset_mgr.get_dataset(resolved_dsn) or {}
                    except Exception:
                        ds_info = {}
                    org = (ds_info.get("organization") or "").upper()
                    key_len = int(ds_info.get("primary_key_length") or 0)
                    if org in ("KSDS", "INDEXED") and key_len > 0:
                        # GnuCOBOL INDEXED OPEN needs a real BDB indexed file, not
                        # newline-delimited sequential export (that yields FS 30).
                        from omf.runtime.jes.indexed_export import materialize_indexed_file

                        lrecl = int(ds_info.get("lrecl") or 0) or max(
                            (len(p) for _k, p in records), default=80
                        )
                        key_off = int(ds_info.get("primary_key_offset") or 0)
                        materialize_indexed_file(
                            records,
                            lrecl=lrecl,
                            key_offset=key_off,
                            key_length=key_len,
                            out_path=target_file,
                            work_dir=job_tmp_dir / f"{name_upper}.idxwork",
                        )
                    else:
                        with open(target_file, "wb") as fp:
                            for r in records:
                                fp.write(r[1] + b"\n")
                    dd_file_map[name_upper] = target_file

            else:
                # Sequential scratch / temporary file
                target_file = job_tmp_dir / f"{name_upper}.tmp"
                target_file.touch(exist_ok=True)
                dd_file_map[name_upper] = target_file

            if target_file:
                # Set both standard and DD_ prefixed environment variables for GnuCOBOL
                env[name_upper] = str(target_file)
                env[f"DD_{name_upper}"] = str(target_file)
                # Expose resolved temp path for utilities that inspect DD objects
                dd.path = str(target_file)

        # Stash unresolved PDS member diagnostics for the current step
        self._last_pds_member_notes = member_notes
        return env, dd_file_map, cleanups

    def _handle_post_step_disposition(
        self, dd_map: Dict[str, JclDdStatement], dd_file_map: Dict[str, Path]
    ) -> None:
        """Saves generated file records back to the DatasetManager for cataloged datasets."""
        for name_upper, dd in dd_map.items():
            target_file = dd_file_map.get(name_upper)
            if not target_file or not target_file.is_file():
                continue

            # If DD had DSN and was created or modified
            if dd.dsn and target_file.stat().st_size > 0:
                _base, member = parse_dsn_reference(dd.dsn)
                if member:
                    # PDS member control cards are inputs — do not write back as PS keys
                    continue
                resolved_dsn = self.dataset_mgr.resolve_dsn(dd.dsn)
                # Load records back into DatasetManager
                with open(target_file, "rb") as fp:
                    lines = fp.read().splitlines()
                for line in lines:
                    if line.strip():
                        self.dataset_mgr.write_record(resolved_dsn, line)

    def _get_sysin_text(self, dd_map: Dict[str, JclDdStatement]) -> str:
        sysin_dd = dd_map.get("SYSIN") or dd_map.get("SYSTSIN")
        if not sysin_dd:
            return ""
        if sysin_dd.instream_data:
            return sysin_dd.instream_data
        path = getattr(sysin_dd, "path", None)
        if path:
            try:
                return Path(path).read_text(encoding="latin-1", errors="replace")
            except OSError:
                return ""
        return ""

    def _run_cobol_program(
        self, pgm: str, parm: Optional[str], dd_map: Dict[str, JclDdStatement], env: Dict[str, str]
    ) -> Tuple[int, str, str]:
        """Executes compiled COBOL binary or module using cobcrun."""
        bin_path = self.build_dir / pgm
        mod_path = self.build_dir / f"{pgm}.so"

        sysin_data = self._get_sysin_text(dd_map)
        input_bytes = sysin_data.encode("latin-1") if sysin_data else None

        # Pass JCL PARM if specified
        parm_args = [parm] if parm else []

        if bin_path.is_file() and os.access(bin_path, os.X_OK):
            cmd = [str(bin_path)] + parm_args
        elif mod_path.is_file() or bin_path.is_file():
            cobcrun = shutil.which("cobcrun") or "cobcrun"
            cmd = [cobcrun, "-M", str(self.build_dir), pgm] + parm_args
        else:
            return 8, "", f"Program executable or module '{pgm}' not found in {self.build_dir}"

        res = subprocess.run(cmd, env=env, input=input_bytes, capture_output=True)
        return res.returncode, res.stdout.decode("latin-1", errors="replace"), res.stderr.decode("latin-1", errors="replace")

    def _run_ikjeft01(
        self, dd_map: Dict[str, JclDdStatement], env: Dict[str, str]
    ) -> Tuple[int, str, str]:
        """Runs TSO runner IKJEFT01, parsing SYSTSIN for RUN PROGRAM(...) / CALL/DSN admin."""
        systsin_dd = dd_map.get("SYSTSIN")
        systsin = ""
        if systsin_dd and systsin_dd.instream_data:
            systsin = systsin_dd.instream_data
        elif systsin_dd and getattr(systsin_dd, "path", None):
            try:
                p = Path(getattr(systsin_dd, "path"))
                if p.is_file():
                    systsin = p.read_text(encoding="latin-1", errors="replace")
            except Exception:
                systsin = ""
        if not systsin:
            systsin = self._get_sysin_text(dd_map)

        sysin_dd = dd_map.get("SYSIN")
        sysin = ""
        if sysin_dd and sysin_dd.instream_data:
            sysin = sysin_dd.instream_data
        elif sysin_dd and getattr(sysin_dd, "path", None):
            try:
                p = Path(getattr(sysin_dd, "path"))
                if p.is_file():
                    sysin = p.read_text(encoding="latin-1", errors="replace")
            except Exception:
                sysin = ""

        # DB2 admin compatibility (DSNTIAD/BIND/DSN). Generic, explicit, no fabricated success.
        try:
            from omf.runtime.sql.db2_admin import run_ikjeft01_db2_admin

            admin = run_ikjeft01_db2_admin(
                systsin,
                sysin,
                self.dataset_mgr.db,
                db2_backend=getattr(getattr(getattr(self, "config", None), "services", None), "db2", None).backend
                if getattr(getattr(getattr(self, "config", None), "services", None), "db2", None)
                else "sqlite-runtime",
            )
        except Exception:
            admin = None
        if admin is not None:
            self._last_ikjeft01_not_run = list(getattr(admin, "not_run", []) or [])
            return admin.cc, admin.stdout, admin.stderr

        m_run = re.search(r"RUN\s+PROGRAM\s*\(\s*([A-Z0-9_\-]+)\s*\)", systsin, re.IGNORECASE)
        m_call = re.search(r"CALL\s+['\"]?([A-Z0-9_\-]+)['\"]?", systsin, re.IGNORECASE)

        target_pgm = ""
        if m_run:
            target_pgm = m_run.group(1).upper()
        elif m_call:
            target_pgm = m_call.group(1).upper()

        if target_pgm:
            self._last_ikjeft01_not_run = []
            return self._run_cobol_program(target_pgm, None, dd_map, env)

        self._last_ikjeft01_not_run = []
        return 8, "", "IKJEFT01: No target program specified in SYSTSIN"

    def _run_dfsrrc00(
        self, parm: str, dd_map: Dict[str, JclDdStatement], env: Dict[str, str]
    ) -> Tuple[int, str, str]:
        """Runs IMS region controller DFSRRC00, parsing PARM for target program."""
        parts = [p.strip() for p in parm.split(",") if p.strip()]
        target_pgm = parts[1].upper() if len(parts) >= 2 else (parts[0].upper() if parts else "")

        if target_pgm:
            return self._run_cobol_program(target_pgm, parm, dd_map, env)

        return 8, "", "DFSRRC00: No target program identified in PARM"

    def _find_source_by_program(self, pgm: str):
        if not pgm or self.air is None:
            return None
        for info in (self.air.source_files or {}).values():
            rel = getattr(info, "relative_path", "") or ""
            if Path(rel).stem.upper() != pgm.upper():
                continue
            return info
        return None

    def _run_sas_program(self, source_path: str, dd_map: Dict[str, JclDdStatement], env: Dict[str, str]) -> Tuple[int, str, str]:
        import subprocess, tempfile, shutil
        from pathlib import Path as _P
        cfg = getattr(self, "config", None)
        opensas = "opensas"
        if cfg is not None:
            opensas = getattr(getattr(cfg, "tools", None), "opensas", "opensas") or "opensas"
        if not shutil.which(opensas) and not _P(opensas).exists():
            return 8, "", f"SAS step not run: OpenSAS binary not found ('{opensas}'). Configure [tools].opensas or install opensas."
        src = _P(source_path)
        if not src.exists():
            return 8, "", f"SAS step not run: source file not found: {source_path}"
        with tempfile.TemporaryDirectory(prefix="omf_sas_") as td:
            work = _P(td)
            # Map simple DDs: write SYSIN if present; expose DSN-backed DDs as files in workdir.
            sysin = dd_map.get("SYSIN")
            if sysin and getattr(sysin, "inline_data", None):
                (work / "SYSIN.txt").write_text(sysin.inline_data, encoding="utf-8")
            # If program source itself contains cards, run it directly; also copy to workdir.
            prog = work / src.name
            prog.write_text(src.read_text(encoding="latin-1", errors="ignore"), encoding="utf-8")
            cmd = [opensas, str(prog)]
            try:
                res = subprocess.run(cmd, cwd=str(work), capture_output=True, text=True, encoding="utf-8", errors="backslashreplace", timeout=120)
            except Exception as e:
                return 12, "", f"SAS execution error: {e}"
            stdout = res.stdout or ""
            stderr = res.stderr or ""
            if res.returncode == 0:
                return 0, stdout, stderr
            if res.returncode == 2:
                msg = (stderr.strip().splitlines() or ["OpenSAS reported unsupported feature"])[0]
                return 8, stdout, f"SAS unsupported feature (OpenSAS exit 2): {msg}"
            msg = (stderr.strip().splitlines() or [stdout.strip().splitlines()[-1] if stdout.strip() else "SAS program failed"])[0]
            return 8, stdout, f"SAS program error (exit {res.returncode}): {msg}"

    def _run_rexx_program(self, source_path: str, dd_map: Dict[str, JclDdStatement], env: Dict[str, str]) -> Tuple[int, str, str]:
        import subprocess, shutil
        from pathlib import Path as _P
        src = _P(source_path)
        if not src.exists():
            return 8, "", f"REXX step not run: source file not found: {source_path}"
        cfg = getattr(self, "config", None)
        rexx = "rexx"
        timeout_s = 120
        if cfg is not None:
            rexx = getattr(getattr(cfg, "tools", None), "rexx", "") or "rexx"
            timeout_s = int(getattr(getattr(cfg, "tools", None), "timeout_seconds", 120) or 120)
        if not shutil.which(rexx) and not _P(rexx).exists():
            return 8, "", (
                f"REXX step not run: interpreter not found ('{rexx}'). "
                "Install a REXX interpreter (e.g. Regina REXX) or set [tools].rexx."
            )
        cmd = [rexx, str(src)]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="backslashreplace", timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return 12, "", f"REXX timed out after {timeout_s}s"
        except Exception as e:
            return 12, "", f"REXX execution error: {e}"
        if res.returncode == 0:
            return 0, res.stdout or "", res.stderr or ""
        msg = (res.stderr or res.stdout or "REXX failed").strip().splitlines()
        return 8, res.stdout or "", f"REXX error (exit {res.returncode}): {msg[0] if msg else 'failed'}"

    def _run_easytrieve_program(self, source_path: str, dd_map: Dict[str, JclDdStatement], env: Dict[str, str]) -> Tuple[int, str, str]:
        import subprocess, tempfile, shutil
        from pathlib import Path as _P
        cfg = getattr(self, "config", None)
        ezt = ""
        if cfg is not None:
            ezt = getattr(getattr(cfg, "tools", None), "easytrieve", "") or ""
        # Optional external runner override (if explicitly configured).
        if ezt:
            if not shutil.which(ezt) and not _P(ezt).exists():
                return 8, "", f"Easytrieve step not run: configured runner not found ('{ezt}')."
            src = _P(source_path)
            cmd = [ezt, str(src)]
            timeout_s = int(getattr(getattr(getattr(self, 'config', None), 'tools', None), 'timeout_seconds', 120) or 120)
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="backslashreplace", timeout=timeout_s)
            except subprocess.TimeoutExpired:
                return 12, "", f"Easytrieve timed out after {timeout_s}s"
            except Exception as e:
                return 12, "", f"Easytrieve execution error: {e}"
            out = res.stdout or ""
            err = res.stderr or ""
            if res.returncode == 0:
                return 0, out, err
            msg = (err.strip().splitlines() or [out.strip().splitlines()[-1] if out.strip() else "Easytrieve failed"])[0]
            return 8, out, f"Easytrieve error (exit {res.returncode}): {msg}"

        # Built-in Easytrieve interpreter (subset, evidence/common-syntax based).
        try:
            from omf.runtime.easytrieve.interpreter import EasytrieveInterpreter, EasytrieveError
        except Exception as e:
            return 8, "", f"Easytrieve interpreter unavailable: {e}"

        src = _P(source_path)
        if not src.exists():
            return 8, "", f"Easytrieve step not run: source file not found: {source_path}"
        try:
            source = src.read_text(encoding="latin-1", errors="ignore")
        except Exception as e:
            return 8, "", f"Easytrieve step not run: cannot read source: {e}"

        # Map DD names to local files where possible.
        dd_files: Dict[str, str] = {}
        for name, dd in (dd_map or {}).items():
            try:
                if getattr(dd, "dataset_name", None):
                    _, path = self.dataset_mgr.resolve(dd)
                    if path and _P(path).exists():
                        dd_files[str(name).upper()] = str(path)
                        # also map by DSN leaf
                        leaf = str(dd.dataset_name).split(".")[-1].upper()
                        dd_files.setdefault(leaf, str(path))
                if getattr(dd, "path", None) and _P(dd.path).exists():
                    dd_files[str(name).upper()] = str(dd.path)
            except Exception:
                continue

        try:
            out = EasytrieveInterpreter(source, dd_files=dd_files).run()
            return 0, out, ""
        except EasytrieveError as e:
            return 8, "", f"Easytrieve error: {e}"
        except Exception as e:
            return 8, "", f"Easytrieve execution error: {e}"

    def _non_cobol_reason(self, pgm: str) -> Optional[str]:
        if not pgm or self.air is None:
            return None
        if pgm in (self.air.programs or {}):
            return None

        asm_source = None
        is_assembler = False
        for info in (self.air.source_files or {}).values():
            rel = getattr(info, "relative_path", "") or ""
            if Path(rel).stem.upper() != pgm:
                continue
            ext = Path(rel).suffix.lower()
            ftype = (getattr(info, "file_type", "") or "").lower()
            if ext in (".pli", ".pl1") or ftype == "pli":
                return f"{pgm} is PL/I and was not run"
            if ext in (".sas",) or ftype == "sas":
                return f"__OMF_SAS__::{getattr(info, 'file_path', rel)}"
            if ext in (".ezt", ".ez", ".easy") or ftype == "easytrieve":
                return f"__OMF_EZT__::{getattr(info, 'file_path', rel)}"
            if ext in (".rexx", ".rex", ".exec") or ftype == "rexx":
                return f"__OMF_REXX__::{getattr(info, 'file_path', rel)}"
            if ext in (".asm", ".mac") or ftype == "assembler":
                is_assembler = True
                asm_source = rel
                break

        if not is_assembler:
            # Check for other known source types that are not runnable as COBOL.
            for info in (self.air.source_files or {}).values():
                rel = getattr(info, "relative_path", "") or ""
                if Path(rel).stem.upper() != pgm:
                    continue
                ext = Path(rel).suffix.lower()
                ftype = (getattr(info, "file_type", "") or "").lower()
                if ext in (".c", ".h") or ftype == "c":
                    return f"{pgm} is C source and is not a runnable JCL program type"
                if ext in (".py",) or ftype == "python":
                    return f"{pgm} is Python source and is not a runnable JCL program type"
                if ext not in (".cbl", ".cob", ".cpy", ".jcl", ".bms", "") and ftype not in ("cobol", "copybook", "jcl", "bms", "unknown", ""):
                    return f"{pgm} has unsupported JCL program type '{ftype or ext}' and was not run"
            # Also catch registry-known assembler routines referenced as PGM with no source file match.
            try:
                from omf.runtime.assembler_registry import resolve_binding

                binding = resolve_binding(pgm, target_profile="host-gnucobol")
            except Exception:
                binding = None
            if binding is not None and binding.routine_type == "assembler" and binding.kind == "native_adapter":
                return (
                    f"{pgm} is an assembler routine with a host CALL adapter but is not a runnable "
                    f"JCL step entrypoint on host-gnucobol"
                )
            return None

        try:
            from omf.runtime.assembler_registry import resolve_binding

            binding = resolve_binding(pgm, target_profile="host-gnucobol")
        except Exception:
            binding = None

        source_note = f" (source: {asm_source})" if asm_source else ""
        if binding is None or binding.kind != "native_adapter":
            return f"{pgm} is assembler; no host executor bound for target 'host-gnucobol'{source_note}"
        return (
            f"{pgm} is an assembler routine with a host CALL adapter but is not a runnable "
            f"JCL step entrypoint on host-gnucobol{source_note}"
        )
