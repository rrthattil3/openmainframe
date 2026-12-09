"""Application Discovery Engine orchestrating recursive scanners into the AIR model."""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Set

from omf.config.schema import OMFConfig
from omf.discovery.bms.parser import BmsParser
from omf.discovery.cics_resources.parser import CsdParser
from omf.discovery.cobol.scanner import CobolScanner
from omf.discovery.datasets.parser import DatasetCatalogParser
from omf.discovery.ims.parser import ImsParser
from omf.discovery.jcl.parser import JclParser
from omf.discovery.sql.parser import DdlParser
from omf.model.air import (
    AIRModel,
    ConstructStatus,
    Copybook,
    ExternalRoutine,
    MqQueue,
    SourceFileInfo,
)


_APP_PROGRAM_EXTS = {".cbl", ".cob", ".cobol"}
_APP_RESOURCE_EXTS = {".jcl", ".csd", ".bms"}
_APP_MARKER_EXTS = _APP_PROGRAM_EXTS | _APP_RESOURCE_EXTS


class MultiApplicationRootError(RuntimeError):
    """Raised when a source root is a parent of more than one application."""

    def __init__(self, source_root: Path, children: List[Path]):
        self.source_root = source_root
        self.children = children
        listed = "\n".join(f"  - {child}" for child in children)
        super().__init__(
            f"Source root '{source_root}' contains multiple application roots. "
            f"Pass one application directory. Candidates:\n{listed}"
        )


class DiscoveryEngine:
    """Discovers application assets recursively and builds the Application Intermediate Representation (AIR)."""

    def __init__(self, source_root: Path, config: Optional[OMFConfig] = None, application_id: Optional[str] = None):
        self.source_root = source_root.resolve()
        self.config = config or OMFConfig()
        self._application_id = application_id

    @staticmethod
    def child_application_roots(source_root: Path) -> List[Path]:
        """Immediate children that are themselves application roots.

        A child counts when it contains COBOL and at least one of JCL, CSD, or BMS.
        A single application whose sources sit in type folders (cbl/, jcl/, bms/) is
        not a multi-application parent and may still be scanned recursively.
        """
        root = Path(source_root)
        if not root.is_dir():
            return []
        found: List[Path] = []
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            kinds: Set[str] = set()
            for dirpath, dirnames, filenames in os.walk(child):
                dirnames[:] = [d for d in dirnames if d not in {".git", ".omf", ".venv"}]
                for name in filenames:
                    ext = Path(name).suffix.lower()
                    if ext in _APP_MARKER_EXTS:
                        kinds.add(ext)
                if kinds & _APP_PROGRAM_EXTS and kinds & _APP_RESOURCE_EXTS:
                    break
            if kinds & _APP_PROGRAM_EXTS and kinds & _APP_RESOURCE_EXTS:
                found.append(child)
        return found

    @classmethod
    def assert_single_application(cls, source_root: Path) -> None:
        children = cls.child_application_roots(source_root)
        if len(children) >= 2:
            raise MultiApplicationRootError(Path(source_root), children)

    def discover(self) -> AIRModel:
        self.assert_single_application(self.source_root)
        from omf.config.manager import ConfigManager

        app_id = self._application_id or ConfigManager.resolve_application_id(self.config, source_root=self.source_root)
        air = AIRModel(
            application_id=app_id,
            source_root=str(self.source_root),
        )

        exclude_dirs = set(self.config.application.exclude_directories)

        # 1. Inventory all files and calculate SHA-256 hashes
        all_files: List[Path] = []
        for root, dirs, files in os.walk(self.source_root):
            # Prune excluded directories
            dirs[:] = [d for d in dirs if d not in exclude_dirs]
            for f in files:
                p = Path(root) / f
                all_files.append(p)

        for p in all_files:
            rel = str(p.relative_to(self.source_root))
            try:
                content_bytes = p.read_bytes()
                sha = hashlib.sha256(content_bytes).hexdigest()
                ftype = self._classify_file(p)
                air.source_files[rel] = SourceFileInfo(
                    file_path=str(p),
                    relative_path=rel,
                    file_type=ftype,
                    size_bytes=len(content_bytes),
                    content_hash_sha256=sha,
                )
            except Exception:
                continue

        # 2. Parse CICS resource definitions (CSD) first so we know transactions and mapsets
        for p in all_files:
            ext = p.suffix.lower()
            if ext == ".csd":
                txs, cfiles, tdqs, msets = CsdParser.parse_file(str(p))
                for tx in txs:
                    air.transactions[tx.trans_id] = tx
                for cf in cfiles:
                    air.cics_files[cf.file_name] = cf
                for tdq in tdqs:
                    air.cics_tdqueues[tdq.queue_name] = tdq

        # 3. Parse BMS mapsets
        for p in all_files:
            rel = str(p.relative_to(self.source_root))
            ftype = (air.source_files.get(rel).file_type if air.source_files.get(rel) else self._classify_file(p))
            if ftype == "bms" or p.suffix.lower() == ".bms":
                mset = BmsParser.parse_file(str(p))
                if mset:
                    air.mapsets[mset.name] = mset
            elif ftype == "copybook" and p.suffix.lower() == ".data":
                # Symbolic BMS map copybooks (no DFHMSD macros) - synthesize mapset for terminal rendering.
                mset = BmsParser.parse_symbolic_map_copybook(str(p))
                if mset:
                    air.mapsets.setdefault(mset.name, mset)

        # 4. Parse JCL jobs and procedures
        for p in all_files:
            ext = p.suffix.lower()
            if ext in (".jcl", ".prc"):
                jobs, procs = JclParser.parse_file(str(p))
                for j in jobs:
                    air.jobs[j.job_name] = j
                for pr in procs:
                    air.procs[pr.proc_name] = pr

        # 5. Parse DB2 DDL files
        for p in all_files:
            ext = p.suffix.lower()
            if ext == ".ddl":
                tables = DdlParser.parse_file(str(p))
                for t in tables:
                    air.db2_tables[t.table_name] = t

        # 6. Parse IMS DBD and PSB files, including DBD/PSBGEN/PCB macros in .asm
        for p in all_files:
            ext = p.suffix.lower()
            if ext in (".dbd", ".asm", ".mac"):
                dbd = ImsParser.parse_dbd(str(p))
                if dbd:
                    air.ims_databases[dbd.dbd_name] = dbd
            if ext in (".psb", ".asm", ".mac"):
                psb = ImsParser.parse_psb(str(p))
                if psb:
                    air.ims_psbs[psb.psb_name] = psb

        # 7. Parse Catalogs and Datasets
        for p in all_files:
            if p.name.upper() == "LISTCAT.TXT":
                datasets = DatasetCatalogParser.parse_listcat(str(p))
                for k, v in datasets.items():
                    air.datasets[k] = v

        # 8. Inventory Copybooks
        for p in all_files:
            rel = str(p.relative_to(self.source_root))
            ftype = (air.source_files.get(rel).file_type if air.source_files.get(rel) else self._classify_file(p))
            ext = p.suffix.lower()
            if ftype in ("copybook", "dclgen") or ext in (".cpy", ".dcl"):
                cname = p.stem.upper()
                air.copybooks[cname] = Copybook(name=cname, source_file=str(p))

        # 9. Scan COBOL programs
        for p in all_files:
            ext = p.suffix.lower()
            if ext in (".cbl", ".cob", ".cobol"):
                prog = CobolScanner.scan_file(str(p))
                if prog:
                    # Determine entry point type
                    if prog.program_id in [tx.program_name for tx in air.transactions.values()]:
                        prog.entry_point_type = "cics_transaction"
                    else:
                        # Check if executed in JCL
                        for job in air.jobs.values():
                            for st in job.steps:
                                if st.exec_pgm == prog.program_id:
                                    prog.entry_point_type = "batch_job_step"
                                    break
                    air.programs[prog.program_id] = prog

                    # Link copybook usage
                    for c_ref in prog.copies:
                        if c_ref.copybook_name in air.copybooks:
                            air.copybooks[c_ref.copybook_name].referenced_by_programs.append(prog.program_id)

        # 10. External Routines & MQ Queues
        # Discover MQ queue resources from CSD TDQUEUE/queue definitions and explicit mappings only.
        # (Do not inject application-specific default queue names.)
        for prog in air.programs.values():
            for call in prog.calls:
                target = (call.target_program or "").upper()
                if not target:
                    continue
                # Register commonly-adapted system/environment routines when referenced
                if target in ("MVSWAIT", "COBDATFT", "CEEDAYS", "CEE3ABD", "CBLTDLI"):
                    if target not in air.external_routines:
                        routine_type = "system_utility" if target in ("CEEDAYS", "CEE3ABD") else "assembler"
                        if target == "CBLTDLI":
                            routine_type = "ims_dli"
                        air.external_routines[target] = ExternalRoutine(
                            name=target,
                            routine_type=routine_type,
                            called_by_programs=[],
                            adapter_available=True,
                        )
                    if prog.program_id not in air.external_routines[target].called_by_programs:
                        air.external_routines[target].called_by_programs.append(prog.program_id)

        return air

    @staticmethod
    def _classify_file(path: Path) -> str:
        ext = path.suffix.lower()
        if ext in (".cbl", ".cob", ".cobol"):
            return "cobol"
        if ext in (".cpy", ".copy"):
            return "copybook"
        if ext == ".jcl":
            return "jcl"
        if ext == ".prc":
            return "proc"
        if ext == ".bms":
            return "bms"
        if ext == ".csd":
            return "csd"
        if ext == ".ddl":
            return "ddl"
        if ext == ".dcl":
            return "dclgen"
        if ext == ".dbd":
            return "ims_dbd"
        if ext == ".psb":
            return "ims_psb"
        if ext in (".asm", ".mac"):
            return "assembler"
        if ext in (".ps", ".dat", ".txt"):
            return "data"
        if ext == ".ctl":
            return "control_cards"
        if ext == ".data":
            sniffed = DiscoveryEngine._sniff_data_file(path)
            if sniffed:
                return sniffed
        return "other"

    @staticmethod
    def _sniff_data_file(path: Path) -> Optional[str]:
        """Classify ambiguous .data files by content (generic, deterministic).

        Some exports store BMS symbolic-map copybooks as *.data (copybook text) or
        BMS macro sources as *.data. Detect those safely without affecting data files.
        """
        try:
            if path.stat().st_size > 2_000_000:
                return None
            with open(path, "r", encoding="latin-1", errors="ignore") as fp:
                sample = fp.read(8192)
        except Exception:
            return None
        upper = sample.upper()
        if "DFHMSD" in upper or "DFHMDI" in upper or "DFHMDF" in upper:
            return "bms"
        # COBOL copybook heuristic: level-number items in area A/B (fixed or free-form).
        for line in sample.splitlines()[:200]:
            s = line.rstrip("\n\r")
            if not s.strip():
                continue
            # fixed-form: skip sequence/indicator, look for level number
            code = s[6:] if len(s) > 7 else s
            stripped = code.lstrip()
            if re.match(r"(0[1-9]|[1-4][0-9]|66|77|88)\s+[A-Z0-9#@$-]", stripped, re.IGNORECASE):
                return "copybook"
            if stripped.upper().startswith("EXEC SQL") or stripped.upper().startswith("EXEC CICS"):
                return "copybook"
        return None

