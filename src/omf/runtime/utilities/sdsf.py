"""SDSF (System Display and Search Facility) batch utility emulation."""

from typing import Any, Dict
from omf.runtime.utilities.base import BaseUtility


class SdsfUtility(BaseUtility):
    """MVS SDSF utility - executes batch commands (such as CEMT SET FILE CLOSE/OPEN)."""

    def execute(
        self,
        step_name: str,
        parm: str,
        dd_map: Dict[str, Any],
        sysin_data: str,
    ) -> int:
        isfin_dd = dd_map.get("ISFIN") or dd_map.get("SYSIN")
        text = (sysin_data or "").strip()
        if not text and isfin_dd is not None:
            text = (getattr(isfin_dd, "instream_data", None) or "").strip()
        self.last_not_run = ""
        if not text:
            self.last_not_run = "SDSF had no commands to run"
            return 8
        self.last_not_run = "SDSF commands were not executed"
        return 8

