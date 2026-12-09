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
from omf.runtime.datasets.manager import DatasetManager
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
    ):
        self.dataset_mgr = dataset_mgr
        self.base_dir = (base_dir or Path.cwd()).resolve()
        self.build_dir = (build_dir or self.base_dir / ".omf" / "build").resolve()
        self.spool_dir = (spool_dir or self.base_dir / ".omf" / "spool").resolve()
        self.air = air
        self.utility_reg = UtilityRegistry(self.dataset_mgr, base_dir=self.base_dir)
        self._last_ikjeft01_not_run: List[Dict[str, str]] = []
        self._sql_host = None
        self._sql_host_port = None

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

                    # Compiled COBOL Program
                    else:
                        reason = self._non_cobol_reason(pgm)
                        if reason:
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

        # Parse COND=(code, op) e.g. (4, LT) -> skip if 4 < previous_cc (i.e. previous_cc > 4)
        m = re.search(r"\((\d+)\s*,\s*([A-Z]{2})\)", step.cond, re.IGNORECASE)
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

    def _setup_step_dds(
        self, dd_map: Dict[str, JclDdStatement], job_tmp_dir: Path
    ) -> Tuple[Dict[str, str], Dict[str, Path], List[Path]]:
        """Maps step DDs to physical files, environment variables, and buffers."""
        env = dict(os.environ)
        dd_file_map: Dict[str, Path] = {}
        cleanups: List[Path] = []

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

            if dd.dsn:
                resolved_dsn = self.dataset_mgr.resolve_dsn(self._resolve_placeholder_dsn(self._substitute_symbols(dd.dsn)))
                # Check if file exists in dataset manager, export to temp file for COBOL file I/O
                records = self.dataset_mgr.browse_records(resolved_dsn)
                target_file = job_tmp_dir / f"{name_upper}.dat"
                with open(target_file, "wb") as fp:
                    for r in records:
                        fp.write(r[1] + b"\n")
                dd_file_map[name_upper] = target_file

            elif dd.is_instream and dd.instream_data:
                target_file = job_tmp_dir / f"{name_upper}.in"
                target_file.write_text(self._substitute_symbols(dd.instream_data), encoding="latin-1")
                dd_file_map[name_upper] = target_file
                cleanups.append(target_file)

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
                try:
                    setattr(dd, "path", str(target_file))
                except Exception:
                    pass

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
                resolved_dsn = self.dataset_mgr.resolve_dsn(self._resolve_placeholder_dsn(self._substitute_symbols(dd.dsn)))
                # Load records back into DatasetManager
                self._copyback_dataset_records(resolved_dsn, target_file, dd.name)

    def _substitute_symbols(self, text: str) -> str:
        """Generic JCL placeholder/symbol substitution (no app-specific mappings)."""
        if not text:
            return text
        inferred: Dict[str, str] = {}
        # Infer unresolved @NAME@.SUFFIX placeholders from discovered CICS file DSNs.
        if self.air is not None and "@" in text:
            for m in re.finditer(r"@([A-Z0-9_]+)@\.([A-Z0-9_\.@-]+)", text, flags=re.IGNORECASE):
                name = m.group(1).upper()
                suffix = m.group(2).upper()
                if name in inferred:
                    continue
                for _k, f in (getattr(self.air, "cics_files", None) or {}).items():
                    ds = (getattr(f, "dsname", None) or "").strip().upper()
                    if ds and ds.endswith("." + suffix):
                        inferred[name] = ds[: -(len(suffix) + 1)]
                        break
        def repl_at(m):
            name = m.group(1)
            for k in (f"OMF_JCL_{name}", f"OMF_{name}", name):
                v = os.environ.get(k)
                if v is not None:
                    return v
            if name.upper() in inferred:
                return inferred[name.upper()]
            return m.group(0)
        out = re.sub(r"@([A-Z0-9_]+)@", repl_at, text, flags=re.IGNORECASE)
        # Also resolve &NAME. / &NAME style when an explicit env override exists.
        def repl_amp(m):
            name = m.group(1)
            for k in (f"OMF_JCL_{name}", f"OMF_{name}", name):
                v = os.environ.get(k)
                if v is not None:
                    return v + (m.group(2) or "")
            if name.upper() in inferred:
                return inferred[name.upper()] + (m.group(2) or "")
            return m.group(0)
        out = re.sub(r"&([A-Z0-9_]+)(\.?)", repl_amp, out)
        return out

    def _resolve_placeholder_dsn(self, dsn: str) -> str:
        """Resolve unresolved @...@ placeholders in DSNs using discovered catalog metadata."""
        if not dsn or "@" not in dsn:
            return dsn
        # Try direct match against discovered CICS file DSNs by suffix/pattern.
        unresolved = dsn
        # Pattern like @BANK_PREFIX@.CUSTOMER -> suffix .CUSTOMER
        m = re.match(r"^@[A-Z0-9_]+@\.(.+)$", unresolved, re.IGNORECASE)
        suffix = m.group(1).upper() if m else None
        if suffix and self.air is not None:
            for _k, f in (getattr(self.air, "cics_files", None) or {}).items():
                ds = (getattr(f, "dsname", None) or "").strip().upper()
                if ds and ds.endswith("." + suffix):
                    return ds
            for _k, d in (getattr(self.air, "datasets", None) or {}).items():
                ds = (getattr(d, "name", None) or getattr(d, "dsn", None) or "").strip().upper()
                if ds and ds.endswith("." + suffix):
                    return ds
        # Fallback: replace @NAME@ tokens with env if present, else drop markers to keep DSN usable.
        def repl(m):
            name = m.group(1)
            for k in (f"OMF_JCL_{name}", f"OMF_{name}", name):
                v = os.environ.get(k)
                if v is not None:
                    return v
            return ""
        cleaned = re.sub(r"@([A-Z0-9_]+)@", repl, unresolved, flags=re.IGNORECASE).strip(".")
        return cleaned or unresolved

    def _copyback_dataset_records(self, dsn: str, target_file: Path, dd_name: str) -> None:
        meta = None
        try:
            meta = self.dataset_mgr.get_dataset(dsn)
        except Exception:
            meta = None
        org = (meta or {}).get("organization", "")
        lrecl = int((meta or {}).get("lrecl") or 0)
        key_off = int((meta or {}).get("primary_key_offset") or 0)
        key_len = int((meta or {}).get("primary_key_length") or 0)
        if str(org).upper() in ("KSDS", "INDEXED", "VSAM") and lrecl > 0:
            records = self._read_indexed_file_records(target_file, lrecl, key_off, key_len)
            if records is None:
                # Fallback: fixed-length chunk read
                try:
                    raw = target_file.read_bytes()
                except Exception:
                    raw = b""
                records = [raw[i:i+lrecl] for i in range(0, len(raw), lrecl)] if raw else []
            if records:
                try:
                    self.dataset_mgr.db.execute("DELETE FROM omf_dataset_records WHERE dsn = ?;", (dsn.upper(),))
                except Exception:
                    pass
                for rec in records:
                    if not rec:
                        continue
                    b = bytes(rec)
                    if len(b) < lrecl:
                        b = b.ljust(lrecl, b" ")
                    if len(b) > lrecl:
                        b = b[:lrecl]
                    try:
                        self.dataset_mgr.write_record(dsn, b)
                    except Exception:
                        pass
                return
        # Sequential/default: line-based
        try:
            with open(target_file, "rb") as fp:
                lines = fp.read().splitlines()
        except Exception:
            lines = []
        for line in lines:
            if line.strip():
                try:
                    self.dataset_mgr.write_record(dsn, line)
                except Exception:
                    pass

    def _read_indexed_file_records(self, path: Path, lrecl: int, key_off: int, key_len: int) -> Optional[List[bytes]]:
        """Read a GnuCOBOL indexed file sequentially via a generated helper."""
        cobc = shutil.which("cobc")
        cobcrun = shutil.which("cobcrun")
        if not cobc or not cobcrun or lrecl <= 0:
            return None
        # Build record layout with explicit key field when available.
        if key_len > 0 and key_off >= 0 and (key_off + key_len) <= lrecl:
            pre = key_off
            post = lrecl - (key_off + key_len)
            rec_def = f"       01  REC.\n           05 FILLER PIC X({pre}).\n           05 REC-KEY PIC X({key_len}).\n           05 FILLER PIC X({post}).\n"
            key_clause = "                  RECORD KEY IS REC-KEY\n"
        else:
            rec_def = f"       01  REC PIC X({lrecl}).\n"
            key_clause = ""
        prog = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OMFIXDMP.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT INFILE ASSIGN TO DYNIN\n"
            "                  ORGANIZATION IS INDEXED\n"
            "                  ACCESS MODE IS SEQUENTIAL\n"
            f"{key_clause}"
            "                  FILE STATUS IS FS.\n"
            "           SELECT OUTFILE ASSIGN TO DYNOUT\n"
            "                  ORGANIZATION IS SEQUENTIAL.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  INFILE.\n"
            f"{rec_def}"
            "       FD  OUTFILE.\n"
            f"       01  OUTREC PIC X({lrecl}).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  FS PIC XX VALUE SPACES.\n"
            "       PROCEDURE DIVISION.\n"
            "           OPEN INPUT INFILE.\n"
            "           IF FS NOT = '00' AND FS NOT = '05'\n"
            "              GOBACK\n"
            "           END-IF.\n"
            "           OPEN OUTPUT OUTFILE.\n"
            "           PERFORM UNTIL 1 = 2\n"
            "              READ INFILE NEXT RECORD\n"
            "                 AT END EXIT PERFORM\n"
            "              END-READ\n"
            "              IF FS = '00'\n"
            "                 MOVE REC TO OUTREC\n"
            "                 WRITE OUTREC\n"
            "              ELSE\n"
            "                 EXIT PERFORM\n"
            "              END-IF\n"
            "           END-PERFORM.\n"
            "           CLOSE INFILE.\n"
            "           CLOSE OUTFILE.\n"
            "           GOBACK.\n"
        )
        try:
            with tempfile.TemporaryDirectory(prefix="omf_ixdump_") as td:
                td_path = Path(td)
                src = td_path / "OMFIXDMP.cbl"
                src.write_text(prog, encoding="utf-8")
                out = td_path / ("OMFIXDMP.dylib" if __import__("platform").system().lower() == "darwin" else "OMFIXDMP.so")
                build = subprocess.run([cobc, "-m", "-O2", "-o", str(out), str(src)], capture_output=True)
                if build.returncode != 0:
                    return None
                alt = out.with_suffix(".so" if out.suffix == ".dylib" else ".dylib")
                try:
                    if not alt.exists():
                        shutil.copy2(out, alt)
                except Exception:
                    pass
                outseq = td_path / "out.seq"
                env = dict(os.environ)
                env["COB_LIBRARY_PATH"] = str(td_path) + os.pathsep + env.get("COB_LIBRARY_PATH", "")
                env["DD_DYNIN"] = str(path)
                env["DYNIN"] = str(path)
                env["DD_DYNOUT"] = str(outseq)
                env["DYNOUT"] = str(outseq)
                res = subprocess.run([cobcrun, "OMFIXDMP"], env=env, capture_output=True)
                if res.returncode != 0 or not outseq.exists():
                    return None
                data = outseq.read_bytes()
                # sequential fixed records: split by lrecl chunks (or lines)
                if b"\n" in data:
                    lines = data.splitlines()
                    return [l[:lrecl].ljust(lrecl, b" ") for l in lines if l]
                return [data[i:i+lrecl] for i in range(0, len(data), lrecl) if data[i:i+lrecl].strip(b"\x00")]
        except Exception:
            return None

    def _get_sysin_text(self, dd_map: Dict[str, JclDdStatement]) -> str:
        sysin_dd = dd_map.get("SYSIN") or dd_map.get("SYSTSIN")
        if sysin_dd and sysin_dd.instream_data:
            return self._substitute_symbols(sysin_dd.instream_data)
        return ""

    def _ensure_bridge_host(self, env: Dict[str, str]) -> None:
        """Start an embedded CICS/SQL host for batch COBOL bridge calls when none is configured."""
        if os.environ.get("OMF_CICS_PORT") or env.get("OMF_CICS_PORT"):
            return
        if self._sql_host is not None and self._sql_host_port:
            env["OMF_CICS_PORT"] = str(self._sql_host_port)
            return
        if self.air is None:
            return
        try:
            from omf.runtime.cics.host import CicsHost
            host = CicsHost(self.air, self.dataset_mgr, host="127.0.0.1", port=0, build_dir=self.build_dir)
            port = host.start()
            self._sql_host = host
            self._sql_host_port = port
            env["OMF_CICS_PORT"] = str(port)
        except Exception:
            pass

    def _run_cobol_program(
        self, pgm: str, parm: Optional[str], dd_map: Dict[str, JclDdStatement], env: Dict[str, str]
    ) -> Tuple[int, str, str]:
        """Executes compiled COBOL binary or module using cobcrun."""
        bin_path = self.build_dir / pgm
        mod_path = self.build_dir / f"{pgm}.so"
        mod_dylib = self.build_dir / f"{pgm}.dylib"

        sysin_data = self._get_sysin_text(dd_map)
        input_bytes = sysin_data.encode("latin-1") if sysin_data else None
        self._ensure_bridge_host(env)

        # Mainframe-style JCL PARM: module expects a PARM-BUFFER (length + data).
        if parm and not (bin_path.is_file() and os.access(bin_path, os.X_OK)):
            return self._run_cobol_program_with_parm(pgm, parm, env, input_bytes)

        # Pass JCL PARM if specified
        parm_args = [parm] if parm else []

        if bin_path.is_file() and os.access(bin_path, os.X_OK):
            cmd = [str(bin_path)] + parm_args
        elif mod_path.is_file() or mod_dylib.is_file() or bin_path.is_file():
            cobcrun = shutil.which("cobcrun") or "cobcrun"
            env = dict(env)
            env["COB_LIBRARY_PATH"] = str(self.build_dir) + os.pathsep + env.get("COB_LIBRARY_PATH", "")
            cmd = [cobcrun, pgm] + parm_args
        else:
            return 8, "", f"Program executable or module '{pgm}' not found in {self.build_dir}"

        res = subprocess.run(cmd, env=env, input=input_bytes, capture_output=True)
        return res.returncode, res.stdout.decode("latin-1", errors="replace"), res.stderr.decode("latin-1", errors="replace")

    def _run_cobol_program_with_parm(
        self, pgm: str, parm: str, env: Dict[str, str], input_bytes: Optional[bytes]
    ) -> Tuple[int, str, str]:
        """Run a COBOL module with a mainframe-style PARM buffer (length + data)."""
        cobc = shutil.which("cobc")
        cobcrun = shutil.which("cobcrun") or "cobcrun"
        if not cobc:
            run_env = dict(env)
            run_env["COB_LIBRARY_PATH"] = str(self.build_dir) + os.pathsep + env.get("COB_LIBRARY_PATH", "")
            cmd = [cobcrun, pgm, parm]
            res = subprocess.run(cmd, env=run_env, input=input_bytes, capture_output=True)
            return res.returncode, res.stdout.decode("latin-1", errors="replace"), res.stderr.decode("latin-1", errors="replace")
        parm_text = str(parm)[:256]
        parm_len = len(parm_text)
        safe = parm_text.replace("'", "''")
        wrapper = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OMFPARML.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            f"       01 P-LEN PIC 9(4) BINARY VALUE {parm_len}.\n"
            f"       01 P-DATA PIC X(256) VALUE '{safe}'.\n"
            "       01 P-BUF.\n"
            "          05 P-BUF-LEN PIC 9(4) BINARY.\n"
            "          05 P-BUF-DATA PIC X(256).\n"
            "       PROCEDURE DIVISION.\n"
            "           MOVE P-LEN TO P-BUF-LEN.\n"
            "           MOVE P-DATA TO P-BUF-DATA.\n"
            f"           CALL '{pgm.upper()}' USING P-BUF.\n"
            "           GOBACK.\n"
        )
        with tempfile.TemporaryDirectory(prefix="omf_parm_") as td:
            td_path = Path(td)
            src = td_path / "OMFPARML.cbl"
            src.write_text(wrapper, encoding="utf-8")
            out = td_path / ("OMFPARML.dylib" if __import__("platform").system().lower() == "darwin" else "OMFPARML.so")
            build = subprocess.run([cobc, "-m", "-O2", "-o", str(out), str(src)], capture_output=True)
            if build.returncode != 0:
                run_env = dict(env)
                run_env["COB_LIBRARY_PATH"] = str(self.build_dir) + os.pathsep + env.get("COB_LIBRARY_PATH", "")
                cmd = [cobcrun, pgm, parm]
                res = subprocess.run(cmd, env=run_env, input=input_bytes, capture_output=True)
                return res.returncode, res.stdout.decode("latin-1", errors="replace"), res.stderr.decode("latin-1", errors="replace")
            if out.suffix == ".dylib":
                alt = out.with_suffix(".so")
            else:
                alt = out.with_suffix(".dylib")
            try:
                if not alt.exists():
                    shutil.copy2(out, alt)
            except Exception:
                pass
            run_env = dict(env)
            run_env["COB_LIBRARY_PATH"] = (
                str(td_path)
                + os.pathsep
                + str(self.build_dir)
                + os.pathsep
                + env.get("COB_LIBRARY_PATH", "")
            )
            # Rely on COB_LIBRARY_PATH; do not use -M with a temp dir path because
            # cobcrun treats the basename as a preload module name.
            cmd = [cobcrun, "OMFPARML"]
            res = subprocess.run(cmd, env=run_env, input=input_bytes, capture_output=True)
            return res.returncode, res.stdout.decode("latin-1", errors="replace"), res.stderr.decode("latin-1", errors="replace")

    def _run_ikjeft01(
        self, dd_map: Dict[str, JclDdStatement], env: Dict[str, str]
    ) -> Tuple[int, str, str]:
        """Runs TSO runner IKJEFT01, parsing SYSTSIN for RUN PROGRAM(...) / CALL/DSN admin."""
        systsin_dd = dd_map.get("SYSTSIN")
        systsin = ""
        if systsin_dd and systsin_dd.instream_data:
            systsin = self._substitute_symbols(systsin_dd.instream_data)
        elif systsin_dd and getattr(systsin_dd, "path", None):
            try:
                p = Path(getattr(systsin_dd, "path"))
                if p.is_file():
                    systsin = self._substitute_symbols(p.read_text(encoding="latin-1", errors="replace"))
            except Exception:
                systsin = ""
        if not systsin:
            systsin = self._get_sysin_text(dd_map)

        sysin_dd = dd_map.get("SYSIN")
        sysin = ""
        if sysin_dd and sysin_dd.instream_data:
            sysin = self._substitute_symbols(sysin_dd.instream_data)
        elif sysin_dd and getattr(sysin_dd, "path", None):
            try:
                p = Path(getattr(sysin_dd, "path"))
                if p.is_file():
                    sysin = self._substitute_symbols(p.read_text(encoding="latin-1", errors="replace"))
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
        m_parm = re.search(r"\bPARMS?\s*\(\s*'([^']*)'\s*\)", systsin, re.IGNORECASE | re.DOTALL)
        if not m_parm:
            m_parm = re.search(r"\bPARMS?\s*\(\s*([^\s\)]+)\s*\)", systsin, re.IGNORECASE)
        parm = m_parm.group(1) if m_parm else None

        target_pgm = ""
        if m_run:
            target_pgm = m_run.group(1).upper()
        elif m_call:
            target_pgm = m_call.group(1).upper()

        if target_pgm:
            self._last_ikjeft01_not_run = []
            return self._run_cobol_program(target_pgm, parm, dd_map, env)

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

    def _non_cobol_reason(self, pgm: str) -> Optional[str]:
        if not pgm or self.air is None:
            return None
        if pgm in (self.air.programs or {}):
            return None
        for info in (self.air.source_files or {}).values():
            rel = getattr(info, "relative_path", "") or ""
            if Path(rel).stem.upper() != pgm:
                continue
            ext = Path(rel).suffix.lower()
            ftype = (getattr(info, "file_type", "") or "").lower()
            if ext in (".pli", ".pl1") or ftype == "pli":
                return f"{pgm} is PL/I and was not run"
            if ext in (".asm", ".mac") or ftype == "assembler":
                return f"{pgm} is assembler and was not run"
        return None
