"""Utility Registry mapping program names to utility handlers or COBOL runners."""

from pathlib import Path
from typing import Any, Dict, Optional
from omf.runtime.datasets.manager import DatasetManager
from omf.runtime.utilities.base import BaseUtility
from omf.runtime.utilities.idcams import IdcamsUtility
from omf.runtime.utilities.iebgener import IebgenerUtility
from omf.runtime.utilities.iefbr14 import Iefbr14Utility
from omf.runtime.utilities.sdsf import SdsfUtility
from omf.runtime.utilities.sort import SortUtility


class UtilityRegistry:
    """Dispatches execution to standard MVS utility emulators or external programs."""

    def __init__(self, dataset_mgr: DatasetManager, spool: Optional[Any] = None, base_dir: Optional[Path] = None):
        self.dataset_mgr = dataset_mgr
        self.spool = spool
        self.base_dir = base_dir or Path.cwd()

        self._utilities: Dict[str, BaseUtility] = {
            "IDCAMS": IdcamsUtility(dataset_mgr, spool, self.base_dir),
            "IEFBR14": Iefbr14Utility(dataset_mgr, spool),
            "IEBGENER": IebgenerUtility(dataset_mgr, spool),
            "SORT": SortUtility(dataset_mgr, spool),
            "DFSORT": SortUtility(dataset_mgr, spool),
            "SYNCSORT": SortUtility(dataset_mgr, spool),
            "SDSF": SdsfUtility(dataset_mgr, spool),
            "ISFAFD": SdsfUtility(dataset_mgr, spool),
        }

    def is_utility(self, pgm_name: str) -> bool:
        return pgm_name.upper() in self._utilities

    def get_utility(self, pgm_name: str) -> Optional[BaseUtility]:
        return self._utilities.get(pgm_name.upper())
