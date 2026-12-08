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
        }
        self.manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest

