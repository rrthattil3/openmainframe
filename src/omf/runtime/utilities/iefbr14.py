"""IEFBR14 utility emulation (Register 14 return, no-op used for DD disposition)."""

from typing import Any, Dict
from omf.runtime.utilities.base import BaseUtility


class Iefbr14Utility(BaseUtility):
    """MVS IEFBR14 utility - immediately returns return code 0."""

    def execute(
        self,
        step_name: str,
        parm: str,
        dd_map: Dict[str, Any],
        sysin_data: str,
    ) -> int:
        return 0

