"""Base utility interface for standard MVS utility emulation."""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from omf.runtime.datasets.manager import DatasetManager


class BaseUtility(ABC):
    """Abstract base class for MVS utilities (IDCAMS, SORT, IEBGENER, etc.)."""

    def __init__(self, dataset_mgr: DatasetManager, spool: Optional[Any] = None):
        self.dataset_mgr = dataset_mgr
        self.spool = spool
        self.last_not_run = ""

    @abstractmethod
    def execute(
        self,
        step_name: str,
        parm: str,
        dd_map: Dict[str, Any],
        sysin_data: str,
    ) -> int:
        """Executes utility step and returns standard completion code (0, 4, 8, 12)."""
        pass

