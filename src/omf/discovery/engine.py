"""Application Discovery Engine orchestrating recursive scanners into the AIR model."""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Set

from omf.config.schema import OMFConfig
from omf.discovery.bms.parser import BmsParser
from omf.discovery.cics_resources.crb import parse_crb_file, parse_crb_file_full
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

    # Folder name -> canonical extension for folder-scan mode.
    _FOLDER_EXT = {
        "cbl": ".cbl", "cob": ".cbl", "cobol": ".cbl", "program": ".cbl", "programs": ".cbl",
        "cpy": ".cpy", "copy": ".cpy", "copybook": ".cpy", "copybooks": ".cpy", "copylib": ".cpy",
        "jcl": ".jcl", "jobs": ".jcl", "job": ".jcl",
        "prc": ".prc", "proc": ".prc", "procs": ".prc",
        "bms": ".bms", "map": ".bms", "maps": ".bms", "mapset": ".bms", "mapsets": ".bms",
        "ddl": ".ddl", "dcl": ".dcl", "dclgen": ".dcl",
        "asm": ".asm", "assembler": ".asm", "mac": ".mac", "macro": ".mac",
        "sas": ".sas", "ezt": ".ezt", "easytrieve": ".ezt",
        "ctl": ".ctl", "control": ".ctl",
    }
    _KNOWN_EXTS = {
        ".cbl", ".cob", ".cobol", ".cpy", ".copy", ".jcl", ".prc", ".bms", ".csd",
        ".ddl", ".dcl", ".dbd", ".psb", ".asm", ".mac", ".ps", ".dat", ".txt", ".data",
        ".sql", ".ctl", ".sas", ".ezt", ".ez", ".xml", ".json", ".yaml", ".yml", ".md",
        ".csv", ".tsv", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".zip", ".gz", ".jar",
        ".class", ".exe", ".dll", ".so", ".dylib", ".py", ".sh", ".bat", ".toml",
    }

    def _folder_scan_rename(self, all_files: List[Path]) -> List[Path]:
        """In folder-scan mode, rename extensionless files in known folders in-place.

        User-approved source mutation for this mode.
        """
        if not bool(getattr(self.config.application, "folder_scan", False)):
            return all_files
        renamed: List[Path] = []
        for p in all_files:
            new_path = p
            try:
                if not p.is_file():
                    renamed.append(p); continue
                ext = p.suffix.lower()
                # leave files that already have an extension
                if ext:
                    renamed.append(p); continue
                # determine by parent folder name
                folder = p.parent.name.lower()
                target_ext = self._FOLDER_EXT.get(folder)
                if not target_ext:
                    # also try grandparent folder hints (e.g. src/cbl/NAME)
                    parts = [x.lower() for x in p.parts]
                    for part in reversed(parts[:-1]):
                        if part in self._FOLDER_EXT:
                            target_ext = self._FOLDER_EXT[part]
                            break
                if not target_ext:
                    renamed.append(p); continue
                candidate = p.with_name(p.name + target_ext)
                if candidate.exists():
                    renamed.append(p); continue
                p.rename(candidate)
                new_path = candidate
            except Exception:
                new_path = p
            renamed.append(new_path)
        return renamed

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

        # Optional folder-scan mode: normalize extensionless files by folder (in-place).
        all_files = self._folder_scan_rename(all_files)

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

        # 2. Parse CICS resource definitions (CSD + CRB YAML) first so we know transactions and mapsets
        for p in all_files:
            ext = p.suffix.lower()
            if ext == ".csd":
                r = CsdParser.parse_file_full(str(p))
                for tx in r.transactions:
                    air.transactions[tx.trans_id] = tx
                for cf in r.files:
                    air.cics_files[cf.file_name] = cf
                for tdq in r.tdqueues:
                    air.cics_tdqueues[tdq.queue_name] = tdq
                for pr in r.programs:
                    if pr.name not in air.cics_programs:
                        air.cics_programs[pr.name] = pr
                for de in r.db2entries:
                    if de.name not in air.cics_db2entries:
                        air.cics_db2entries[de.name] = de
                for dt in r.db2trans:
                    if dt.name not in air.cics_db2trans:
                        air.cics_db2trans[dt.name] = dt
                for lib in getattr(r, "libraries", []):
                    if lib.name not in air.cics_libraries:
                        air.cics_libraries[lib.name] = lib
                for gr in getattr(r, "resources", []):
                    k = f"{gr.resource_type}:{gr.name}"
                    if k not in air.cics_resources:
                        air.cics_resources[k] = gr

        for p in all_files:
            ext = p.suffix.lower()
            if ext not in (".yaml", ".yml"):
                continue
            # Evidenced CRB / CICS resource builder defs (name or content heuristic)
            name_u = p.name.upper()
            looks_crb = "CICS" in name_u or "RESOURCE" in name_u or "CRB" in name_u
            if not looks_crb:
                try:
                    probe = p.read_text(encoding="utf-8", errors="ignore")[:4000]
                except Exception:
                    probe = ""
                looks_crb = "resourceDefinitions" in probe or "transaction:" in probe
            if not looks_crb:
                continue
            r = parse_crb_file_full(str(p))
            for tx in r.transactions:
                if tx.trans_id not in air.transactions:
                    air.transactions[tx.trans_id] = tx
            for cf in r.files:
                if cf.file_name not in air.cics_files:
                    air.cics_files[cf.file_name] = cf
            for tdq in r.tdqueues:
                if tdq.queue_name not in air.cics_tdqueues:
                    air.cics_tdqueues[tdq.queue_name] = tdq
            for pr in r.programs:
                if pr.name not in air.cics_programs:
                    air.cics_programs[pr.name] = pr
            for de in r.db2entries:
                if de.name not in air.cics_db2entries:
                    air.cics_db2entries[de.name] = de
            for dt in r.db2trans:
                if dt.name not in air.cics_db2trans:
                    air.cics_db2trans[dt.name] = dt

        # 3. Parse BMS mapsets (physical macros first; symbolic DSECTs only when no .bms)
        for p in all_files:
            ext = p.suffix.lower()
            if ext == ".bms":
                mset = BmsParser.parse_file(str(p))
                if mset:
                    air.mapsets[mset.name] = mset

        for p in all_files:
            ext = p.suffix.lower()
            if ext not in (".data", ".cpy", ".copy", ".cpb", ".cobcopy"):
                continue
            try:
                probe = p.read_text(encoding="latin-1", errors="ignore")
            except Exception:
                continue
            if not BmsParser.looks_like_symbolic_map(probe):
                continue
            mset = BmsParser.parse_symbolic_copybook(str(p))
            if not mset:
                continue
            # Physical .bms wins for POS/INITIAL/ATTRB, but companion symbolic DSECTs
            # still supply I/O block geometry (data_offset / block_overhead) so the
            # terminal packer matches the copybook the program was compiled against.
            if mset.name in air.mapsets and not getattr(air.mapsets[mset.name], "symbolic_only", False):
                self._merge_symbolic_io_geometry(air.mapsets[mset.name], mset)
            elif mset.name not in air.mapsets:
                air.mapsets[mset.name] = mset
            # Also inventory as a BMS symbolic copybook when not already present.
            cname = p.stem.upper()
            if cname not in air.copybooks:
                air.copybooks[cname] = Copybook(
                    name=cname,
                    source_file=str(p),
                    category="bms_symbolic",
                )

        # 4. Parse JCL jobs and procedures
        for p in all_files:
            ext = p.suffix.lower()
            if ext in (".jcl", ".prc"):
                jobs, procs = JclParser.parse_file(str(p))
                for j in jobs:
                    air.jobs[j.job_name] = j
                for pr in procs:
                    air.procs[pr.proc_name] = pr
                    # JOBLIB/PDS member name may differ from the PROC card name
                    # (e.g. TRANREPT.prc defines //REPROC PROC).
                    stem = p.stem.upper()
                    if stem and stem != (pr.proc_name or "").upper():
                        air.procs[stem] = pr

        # 5. Parse DB2 DDL / SQL / DCLGEN / JCL-embedded CREATE TABLE artifacts
        for p in all_files:
            ext = p.suffix.lower()
            tables = []
            if ext in (".ddl", ".sql"):
                tables = DdlParser.parse_file(str(p))
            elif ext in (".jcl", ".j2"):
                # Evidenced CREATE TABLE in install/setup JCL or Jinja templates
                upper_name = p.name.upper()
                if any(tok in upper_name for tok in ("DB2", "CRETB", "DDL", "SQL")) or ext == ".j2":
                    tables = DdlParser.parse_jcl_or_template(str(p))
                else:
                    # Still try a cheap scan — only keep results if CREATE TABLE present
                    try:
                        probe = p.read_text(encoding="latin-1", errors="ignore")
                    except Exception:
                        probe = ""
                    if re.search(r"CREATE\s+TABLE\b", probe, re.IGNORECASE):
                        tables = DdlParser.parse_jcl_or_template(str(p))
            for t in tables:
                existing = air.db2_tables.get(t.table_name)
                if existing is None:
                    air.db2_tables[t.table_name] = t
                else:
                    # Merge: prefer richer column lists; append indexes
                    if t.columns and (not existing.columns or len(t.columns) > len(existing.columns)):
                        existing.columns = t.columns
                        existing.schema_name = existing.schema_name or t.schema_name
                        existing.source_ddl = existing.source_ddl or t.source_ddl
                        if t.primary_keys:
                            existing.primary_keys = t.primary_keys
                    for idx in t.indexes:
                        if idx not in existing.indexes:
                            existing.indexes.append(idx)

        # 5b. DCLGEN DECLARE TABLE from copybooks when CREATE artifacts are incomplete
        for p in all_files:
            ext = p.suffix.lower()
            if ext not in (".cpy", ".copy", ".dcl", ".data"):
                continue
            try:
                text = p.read_text(encoding="latin-1", errors="ignore")
            except Exception:
                continue
            if "DECLARE" not in text.upper() or "TABLE" not in text.upper():
                continue
            for t in DdlParser.parse_dclgen_text(text, source=str(p)):
                existing = air.db2_tables.get(t.table_name)
                if existing is None:
                    air.db2_tables[t.table_name] = t
                elif not existing.columns and t.columns:
                    existing.columns = t.columns
                    existing.schema_name = existing.schema_name or t.schema_name
                    existing.source_ddl = existing.source_ddl or t.source_ddl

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
        # IDCAMS DEFINE CLUSTER cards (control-card members / JCL SYSIN) supply
        # KEYS and RECORDSIZE when no LISTCAT entry exists for the cluster.
        for p in all_files:
            if p.suffix.lower() not in (".ctl", ".jcl", ".prc"):
                continue
            for k, v in DatasetCatalogParser.parse_idcams_define_file(str(p)).items():
                if k not in air.datasets:
                    air.datasets[k] = v

        # 8. Inventory Copybooks
        for p in all_files:
            ext = p.suffix.lower()
            if ext in (".cpy", ".dcl"):
                cname = p.stem.upper()
                air.copybooks[cname] = Copybook(name=cname, source_file=str(p))

        # 9. Scan COBOL programs.
        # Key by load-module/member name (file stem), as z/OS invokes by member name
        # (EXEC PGM/CALL/LINK/XCTL/CSD PROGRAM). Keep PROGRAM-ID as written.
        cobol_files = sorted(
            (p for p in all_files if p.suffix.lower() in (".cbl", ".cob", ".cobol")),
            key=lambda p: str(p.relative_to(self.source_root)).lower(),
        )
        member_files: Dict[str, List[str]] = {}
        program_id_members: Dict[str, Set[str]] = {}
        tx_programs = {tx.program_name for tx in air.transactions.values()}

        for p in cobol_files:
            prog = CobolScanner.scan_file(str(p))
            if not prog:
                continue
            member = p.stem.upper()
            prog.member_name = member
            member_files.setdefault(member, []).append(str(p))
            program_id_members.setdefault(prog.program_id, set()).add(member)
            if member in air.programs:
                continue  # same member in another folder: keep first in path order, report below

            if member in tx_programs:
                prog.entry_point_type = "cics_transaction"
            else:
                for job in air.jobs.values():
                    for st in job.steps:
                        if st.exec_pgm == member:
                            prog.entry_point_type = "batch_job_step"
                            break

            air.programs[member] = prog

            # Link copybook usage
            for c_ref in prog.copies:
                if c_ref.copybook_name in air.copybooks:
                    air.copybooks[c_ref.copybook_name].referenced_by_programs.append(member)

        air.duplicate_program_ids = {
            pid: sorted(members)
            for pid, members in program_id_members.items()
            if len(members) > 1
        }
        air.duplicate_program_members = {
            member: paths
            for member, paths in member_files.items()
            if len(paths) > 1
        }

        # 10. External Routines & MQ Queues
        # Discover MQ queue resources from CSD TDQUEUE/queue definitions and explicit mappings only.
        # (Do not inject application-specific default queue names.)
        from omf.runtime.assembler_registry import resolve_binding

        asm_sources_by_name: Dict[str, str] = {}
        for rel, info in (air.source_files or {}).items():
            ftype = (getattr(info, "file_type", "") or "").lower()
            ext = Path(rel).suffix.lower()
            if ftype == "assembler" or ext in (".asm", ".mac"):
                asm_sources_by_name.setdefault(Path(rel).stem.upper(), rel)

        for prog in air.programs.values():
            for call in prog.calls:
                target = (call.target_program or "").upper()
                if not target:
                    continue
                if target in (air.programs or {}):
                    continue

                binding = resolve_binding(target, target_profile="host-gnucobol")
                asm_source = asm_sources_by_name.get(target)
                if binding is None and asm_source is None:
                    continue

                if target not in air.external_routines:
                    if binding is not None:
                        routine_type = binding.routine_type
                        adapter_available = binding.kind == "native_adapter"
                        air.external_routines[target] = ExternalRoutine(
                            name=target,
                            routine_type=routine_type,
                            called_by_programs=[],
                            adapter_available=adapter_available,
                            target_profile=binding.target_profile,
                            executor=binding.kind,
                            source_file=asm_source,
                            evidence=list(binding.evidence),
                            contract=binding.contract,
                        )
                    else:
                        air.external_routines[target] = ExternalRoutine(
                            name=target,
                            routine_type="assembler",
                            called_by_programs=[],
                            adapter_available=False,
                            target_profile="host-gnucobol",
                            executor="",
                            source_file=asm_source,
                            evidence=[asm_source] if asm_source else [],
                            contract="No host assembler adapter binding registered.",
                        )
                caller = getattr(prog, "member_name", None) or prog.program_id
                if caller not in air.external_routines[target].called_by_programs:
                    air.external_routines[target].called_by_programs.append(caller)

        # 10b. Optional: extract evidenced MQ queue name string literals from COBOL
        # (still does not invent QMGR names).
        for prog in air.programs.values():
            if not prog.is_mq:
                continue
            try:
                src = Path(prog.source_file).read_text(encoding="latin-1", errors="ignore")
            except Exception:
                continue
            for m in re.finditer(
                r"['\"]([A-Z0-9][A-Z0-9._\-]{2,47})['\"]",
                src,
                re.IGNORECASE,
            ):
                qname = m.group(1).upper()
                # Heuristic: queue-like names contain a dot or QUEUE token
                if "." not in qname and "QUEUE" not in qname:
                    continue
                if qname not in air.mq_queues:
                    air.mq_queues[qname] = MqQueue(queue_name=qname, queue_type="QLOCAL")

        return air

    @staticmethod
    def _merge_symbolic_io_geometry(physical, symbolic) -> None:
        """Copy data_offset/block_overhead from a companion symbolic DSECT onto physical maps.

        Display metadata (POS/INITIAL/ATTRB) from DFHMDF is preserved. Only I/O packing
        geometry is updated so RECEIVE MAP buffers match the staged app copybook.
        """
        if not physical or not symbolic:
            return
        sym_by_name = {m.name.upper(): m for m in (symbolic.maps or []) if getattr(m, "name", None)}
        phys_maps = list(physical.maps or [])
        for pmap in phys_maps:
            smap = sym_by_name.get((pmap.name or "").upper())
            if smap is None and len(sym_by_name) == 1 and len(phys_maps) == 1:
                smap = next(iter(sym_by_name.values()))
            if smap is None:
                continue
            pmap.data_offset = int(getattr(smap, "data_offset", 3) or 3)
            pmap.block_overhead = int(getattr(smap, "block_overhead", 5) or 5)
            sym_fields = {
                (f.name or "").upper(): f
                for f in (smap.fields or [])
                if getattr(f, "name", None)
            }
            for f in pmap.fields or []:
                if not f.name:
                    continue
                sf = sym_fields.get(f.name.upper())
                if sf is None:
                    # Apply map-level defaults to named fields even without a 1:1 match
                    f.data_offset = pmap.data_offset
                    f.block_overhead = pmap.block_overhead
                    continue
                f.data_offset = int(getattr(sf, "data_offset", pmap.data_offset) or pmap.data_offset)
                f.block_overhead = int(
                    getattr(sf, "block_overhead", pmap.block_overhead) or pmap.block_overhead
                )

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
        if ext == ".data":
            return "data"
        if ext == ".sql":
            return "sql"
        if ext == ".ctl":
            return "control_cards"
        if ext in (".sas",):
            return "sas"
        if ext in (".ezt", ".ez", ".easy"):
            return "easytrieve"
        if ext in (".rexx", ".rex", ".exec"):
            return "rexx"

        # Conservative content sniff for extensionless/unknown files (no guessing).
        try:
            text = path.read_text(encoding="latin-1", errors="ignore")[:8000]
        except Exception:
            text = ""
        up = text.upper()
        if re.search(r"(?m)^\s*//[A-Z0-9$#@]+\s+(JOB|EXEC|DD|PROC|PEND)\b", up):
            return "jcl"
        if "IDENTIFICATION DIVISION" in up or re.search(r"(?m)^\s*ID\s+DIVISION\b", up) or re.search(r"(?m)^\s*PROGRAM-ID\s*\.", up):
            return "cobol"
        if re.search(r"\b(DFHMSD|DFHMDI|DFHMDF)\b", up):
            return "bms"
        if re.search(r"(?m)^\s*DEFINE\s+(TRANSACTION|PROGRAM|FILE|TDQUEUE|MAPSET|CONNECTION)\b", up):
            return "csd"
        if re.search(r"(?m)^\s*DEFINE\s+(CLUSTER|AIX|PATH)\b", up):
            return "control_cards"
        if re.search(r"(?m)^\s*CREATE\s+(TABLE|VIEW|INDEX)\b", up):
            return "ddl"
        if "EXEC SQL" in up:
            return "sql"
        return "other"

