"""JES Spool manager storing SYSOUT datasets and job step execution logs."""

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class JobSpool:
    """Manages SYSOUT spool storage, step output logs, and job status records."""

    def __init__(self, spool_dir: Path, job_name: str, job_id: Optional[str] = None):
        self.job_name = job_name
        self.job_id = job_id or f"JOB{int(time.time() * 1000) % 1000000:06d}"
        self.job_dir = spool_dir / self.job_id
        self.job_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_file = self.job_dir / "job_manifest.json"
        self.steps: List[Dict[str, Any]] = []

    def log_step(
        self,
        step_name: str,
        program: str,
        return_code: int,
        stdout: str = "",
        stderr: str = "",
        duration_sec: float = 0.0,
        status: str = "",
    ) -> None:
        step_status = status or ("not-run" if return_code == 8 else ("ran" if return_code == 0 else "failed"))
        step_log_file = self.job_dir / f"{step_name}.log"
        content = f"STEP: {step_name} | PROGRAM: {program} | CC: {return_code:04d} | STATUS: {step_status}\n"
        if stdout:
            content += f"\n--- SYSOUT ---\n{stdout}\n"
        if stderr:
            content += f"\n--- SYSERR ---\n{stderr}\n"

        step_log_file.write_text(content, encoding="latin-1")

        self.steps.append(
            {
                "step_name": step_name,
                "program": program,
                "return_code": return_code,
                "status": step_status,
                "duration_seconds": round(duration_sec, 3),
                "log_file": str(step_log_file),
            }
        )

    def finalize(self, max_cc: int) -> Dict[str, Any]:
        manifest = {
            "job_name": self.job_name,
            "job_id": self.job_id,
            "max_return_code": max_cc,
            "status": "COMPLETED" if max_cc <= 4 else ("FAILED" if max_cc <= 12 else "ABENDED"),
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "steps": self.steps,
            "spool_dir": str(self.job_dir),
        }
        self.manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest

    def format_sysout_summary(self, max_chars: int = 8000) -> str:
        """Compact SYSOUT for CLI/terminal after job completion."""
        lines = [
            f"Job {self.job_name} ({self.job_id})",
            "",
            "SYSOUT",
            "----------",
        ]
        for step in self.steps:
            log_file = step.get("log_file")
            header = (
                f"STEP {step.get('step_name')} {step.get('program')} "
                f"CC={int(step.get('return_code') or 0):04d}"
            )
            lines.append(header)
            if log_file and Path(log_file).is_file():
                text = Path(log_file).read_text(encoding="latin-1", errors="replace")
                # Prefer the SYSOUT section body when present
                if "--- SYSOUT ---" in text:
                    body = text.split("--- SYSOUT ---", 1)[1]
                    if "--- SYSERR ---" in body:
                        body = body.split("--- SYSERR ---", 1)[0]
                    body = body.strip("\n")
                    if body:
                        lines.append(body)
                else:
                    # Fall back to full step log minus the header line
                    rest = "\n".join(text.splitlines()[1:]).strip()
                    if rest:
                        lines.append(rest)
        lines.append("")
        lines.append(f"Spool: {self.job_dir}")
        out = "\n".join(lines)
        if len(out) > max_chars:
            out = out[: max_chars - 20] + "\n... (truncated)\n"
        return out


def format_job_result_sysout(result: Dict[str, Any], max_chars: int = 8000) -> str:
    """Build a SYSOUT summary from a ``run_job`` result dict."""
    spool_dir = result.get("spool_dir")
    job_name = result.get("job_name") or "JOB"
    job_id = result.get("job_id") or ""
    if spool_dir:
        spool = JobSpool(Path(spool_dir).parent, job_name, job_id=job_id)
        spool.job_dir = Path(spool_dir)
        spool.steps = list(result.get("steps") or [])
        return spool.format_sysout_summary(max_chars=max_chars)
    # Reconstruct from step log paths alone
    lines = [f"Job {job_name} ({job_id})", "", "SYSOUT", "----------"]
    for step in result.get("steps") or []:
        lines.append(
            f"STEP {step.get('step_name')} {step.get('program')} "
            f"CC={int(step.get('return_code') or 0):04d}"
        )
        log_file = step.get("log_file")
        if log_file and Path(log_file).is_file():
            text = Path(log_file).read_text(encoding="latin-1", errors="replace")
            if "--- SYSOUT ---" in text:
                body = text.split("--- SYSOUT ---", 1)[1]
                if "--- SYSERR ---" in body:
                    body = body.split("--- SYSERR ---", 1)[0]
                body = body.strip("\n")
                if body:
                    lines.append(body)
    if spool_dir:
        lines.extend(["", f"Spool: {spool_dir}"])
    out = "\n".join(lines)
    if len(out) > max_chars:
        out = out[: max_chars - 20] + "\n... (truncated)\n"
    return out

