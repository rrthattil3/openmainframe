"""Local mimic run reports. Not a mainframe capture."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional


DISCLAIMER = "Local mimic of screens, records, and codes. Not a mainframe capture."


def new_run_id() -> str:
    return time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]


def build_run_report(
    *,
    run_id: str,
    source_root: str,
    application_id: str,
    screens: Optional[List[str]] = None,
    records: Optional[List[str]] = None,
    codes: Optional[List[str]] = None,
    not_run: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    return {
        "kind": "omf-local-mimic",
        "disclaimer": DISCLAIMER,
        "run_id": run_id,
        "source_root": source_root or "",
        "application_id": application_id or "",
        "ran": {
            "screens": list(screens or []),
            "records": list(records or []),
            "codes": [str(code) for code in (codes or [])],
        },
        "not_run": list(not_run or []),
    }


def write_run_report(base_dir: Path, report: Dict[str, Any]) -> Path:
    run_id = str(report.get("run_id") or new_run_id())
    report["run_id"] = run_id
    dest = Path(base_dir) / ".omf" / "reports" / "runs" / f"{run_id}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return dest
