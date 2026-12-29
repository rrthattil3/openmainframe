"""IDCAMS utility emulation (Access Method Services)."""

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from omf.runtime.datasets.manager import DatasetManager
from omf.runtime.utilities.base import BaseUtility


class IdcamsUtility(BaseUtility):
    """MVS IDCAMS utility handling DEFINE CLUSTER, AIX, PATH, GDG, REPRO, DELETE, and LISTCAT."""

    def __init__(self, dataset_mgr: DatasetManager, spool: Optional[Any] = None, base_dir: Optional[Path] = None):
        super().__init__(dataset_mgr, spool)
        self.base_dir = base_dir or Path.cwd()

    def execute(
        self,
        step_name: str,
        parm: str,
        dd_map: Dict[str, Any],
        sysin_data: str,
    ) -> int:
        self.last_not_run = ""
        if not sysin_data:
            return 0

        maxcc = 0
        commands = self._parse_sysin_commands(sysin_data)

        for cmd_text in commands:
            cmd_upper = " ".join(cmd_text.upper().split())

            # 1. DELETE
            if cmd_upper.startswith("DELETE "):
                cc = self._handle_delete(cmd_text)
                maxcc = max(maxcc, cc)

            # 2. DEFINE CLUSTER
            elif cmd_upper.startswith("DEFINE CLUSTER") or "DEFINE CLUSTER" in cmd_upper:
                cc = self._handle_define_cluster(cmd_text)
                maxcc = max(maxcc, cc)

            # 3. DEFINE AIX / ALTERNATEINDEX
            elif "DEFINE AIX" in cmd_upper or "DEFINE ALTERNATEINDEX" in cmd_upper:
                cc = self._handle_define_aix(cmd_text)
                maxcc = max(maxcc, cc)

            # 4. DEFINE PATH
            elif "DEFINE PATH" in cmd_upper:
                cc = self._handle_define_path(cmd_text)
                maxcc = max(maxcc, cc)

            # 5. DEFINE GDG
            elif "DEFINE GDG" in cmd_upper or "DEFINE GENERATIONDATAGROUP" in cmd_upper:
                cc = self._handle_define_gdg(cmd_text)
                maxcc = max(maxcc, cc)

            # 6. REPRO
            elif cmd_upper.startswith("REPRO") or " REPRO " in f" {cmd_upper} ":
                cc = self._handle_repro(cmd_text, dd_map)
                maxcc = max(maxcc, cc)

            # 6b. BLDINDEX
            elif cmd_upper.startswith("BLDINDEX"):
                cc = self._handle_bldindex(cmd_text, dd_map)
                maxcc = max(maxcc, cc)

            # 7. SET MAXCC
            elif "SET MAXCC" in cmd_upper:
                m_set = re.search(r"SET\s+MAXCC\s*=\s*(\d+)", cmd_upper)
                if m_set:
                    maxcc = int(m_set.group(1))
            elif cmd_upper.startswith(("IF ", "ELSE", "END")):
                continue
            elif cmd_upper.split(" ", 1)[0] in ("ALTER", "PRINT", "EXPORT", "IMPORT", "VERIFY", "DIAGNOSE"):
                if self.spool:
                    try:
                        self.spool.write_sysprint(f"UNSUPPORTED IDCAMS COMMAND: {cmd_upper[:80]}\n")
                    except Exception:
                        pass
                maxcc = max(maxcc, 12)

        return maxcc

    def _parse_sysin_commands(self, sysin: str) -> List[str]:
        """Combines hyphenated continuation lines into complete commands."""
        raw_lines = str(sysin or '').replace('\r\n','\n').replace('\r','\n').split('\n')
        clean_lines = []
        for line in raw_lines:
            stripped = line.strip()
            if stripped.startswith("/*") or stripped.startswith("//*"):
                continue
            clean_lines.append(stripped)

        commands = []
        current_cmd = []
        for line in clean_lines:
            if not line:
                continue
            if line.endswith("-"):
                current_cmd.append(line[:-1].strip())
            else:
                current_cmd.append(line)
                commands.append(" ".join(current_cmd))
                current_cmd = []

        if current_cmd:
            commands.append(" ".join(current_cmd))

        return commands

    def _handle_delete(self, cmd: str) -> int:
        """Handles DELETE <dsn> [CLUSTER|PURGE]."""
        m_name = re.search(r"DELETE\s+([A-Z0-9_\.\-]+)", cmd, re.IGNORECASE)
        if not m_name:
            return 0
        dsn = m_name.group(1).strip().upper()
        # Delete from DB
        self.dataset_mgr.db.execute("DELETE FROM omf_datasets WHERE dsn = ?;", (dsn,))
        self.dataset_mgr.db.execute("DELETE FROM omf_dataset_records WHERE dsn = ?;", (dsn,))
        self.dataset_mgr.db.execute("DELETE FROM omf_dataset_relations WHERE dsn = ?;", (dsn,))
        self.dataset_mgr.db.commit()
        return 0

    def _handle_define_cluster(self, cmd: str) -> int:
        """Parses DEFINE CLUSTER parameters."""
        m_name = re.search(r"NAME\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        if not m_name:
            return 8
        dsn = m_name.group(1).strip().upper()

        # KEYS(len off) - accept space or comma separator
        key_len, key_off = 0, 0
        m_keys = re.search(r"KEYS\s*\(\s*(\d+)\s*[,\s]\s*(\d+)\s*\)", cmd, re.IGNORECASE)
        if m_keys:
            key_len = int(m_keys.group(1))
            key_off = int(m_keys.group(2))

        # RECORDSIZE(avg max) - accept space or comma separator
        lrecl = 80
        m_rec = re.search(r"RECORDSIZE\s*\(\s*(\d+)\s*[,\s]\s*(\d+)\s*\)", cmd, re.IGNORECASE)
        if m_rec:
            lrecl = int(m_rec.group(2))

        cmd_upper = cmd.upper()
        if "INDEXED" in cmd_upper or key_len > 0:
            org = "KSDS"
        elif "NUMBERED" in cmd_upper:
            org = "RRDS"
        else:
            org = "ESDS"
        self.dataset_mgr.define_cluster(dsn, org, lrecl, "F", key_off, key_len)
        return 0

    def _handle_define_aix(self, cmd: str) -> int:
        m_name = re.search(r"NAME\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        m_relate = re.search(r"RELATE\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        m_keys = re.search(r"KEYS\s*\(\s*(\d+)\s*[,\s]\s*(\d+)\s*\)", cmd, re.IGNORECASE)

        if not m_name:
            return 8
        dsn = m_name.group(1).strip().upper()
        base = m_relate.group(1).strip().upper() if m_relate else ""
        k_len = int(m_keys.group(1)) if m_keys else 0
        k_off = int(m_keys.group(2)) if m_keys else 0

        self.dataset_mgr.define_cluster(dsn, "AIX", 80, "F", k_off, k_len)
        if base and hasattr(self.dataset_mgr, "define_aix"):
            self.dataset_mgr.define_aix(dsn, base, k_off, k_len)
        return 0

    def _handle_define_path(self, cmd: str) -> int:
        m_name = re.search(r"NAME\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        m_entry = re.search(r"PATHENTRY\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        if not m_name:
            return 8
        dsn = m_name.group(1).strip().upper()
        entry = m_entry.group(1).strip().upper() if m_entry else ""
        self.dataset_mgr.define_cluster(dsn, "PATH", 80, "F", 0, 0)
        if entry and hasattr(self.dataset_mgr, "define_path"):
            self.dataset_mgr.define_path(dsn, entry)
        return 0

    def _handle_define_gdg(self, cmd: str) -> int:
        m_name = re.search(r"NAME\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        m_lim = re.search(r"LIMIT\s*\(\s*(\d+)\s*\)", cmd, re.IGNORECASE)
        if not m_name:
            return 8
        dsn = m_name.group(1).strip().upper()
        lim = int(m_lim.group(1)) if m_lim else 5
        self.dataset_mgr.define_gdg(dsn, lim)
        return 0

    def _handle_bldindex(self, cmd: str, dd_map: Dict[str, Any]) -> int:
        """Builds an alternate index from base dataset records (generic AIX support)."""
        m_in = re.search(r"INDATASET\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        m_out = re.search(r"OUTDATASET\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        in_dsn = m_in.group(1).strip().upper() if m_in else ""
        out_dsn = m_out.group(1).strip().upper() if m_out else ""
        # Also accept DDNAME forms
        if not in_dsn:
            m = re.search(r"INFILE\s*\(\s*([A-Z0-9_\-]+)\s*\)", cmd, re.IGNORECASE)
            if m:
                dd = dd_map.get(m.group(1).strip().upper())
                in_dsn = (getattr(dd, "dsn", None) or "").upper() if dd else ""
        if not out_dsn:
            m = re.search(r"OUTFILE\s*\(\s*([A-Z0-9_\-]+)\s*\)", cmd, re.IGNORECASE)
            if m:
                dd = dd_map.get(m.group(1).strip().upper())
                out_dsn = (getattr(dd, "dsn", None) or "").upper() if dd else ""

        if not out_dsn:
            self.last_not_run = "BLDINDEX missing OUTDATASET"
            return 12
        # Ensure relation exists (if only out_dsn given, try to resolve)
        if not in_dsn and hasattr(self.dataset_mgr, "resolve_aix"):
            info = self.dataset_mgr.resolve_aix(out_dsn)
            if info:
                in_dsn = info.get("base_dsn") or ""
        if not in_dsn:
            # best effort: cannot determine base
            self.last_not_run = "BLDINDEX missing INDATASET"
            return 12
        # Make sure AIX relation knows base (in case DEFINE AIX didn't capture RELATE)
        if hasattr(self.dataset_mgr, "get_relation") and hasattr(self.dataset_mgr, "define_aix"):
            rel = self.dataset_mgr.get_relation(out_dsn)
            if rel and rel.get("relation_type") == "AIX" and not rel.get("base_dsn"):
                self.dataset_mgr.define_aix(out_dsn, in_dsn, int(rel.get("key_offset") or 0), int(rel.get("key_length") or 0))
        built = 0
        if hasattr(self.dataset_mgr, "build_aix"):
            built = self.dataset_mgr.build_aix(out_dsn, in_dsn)
        if self.spool:
            try:
                self.spool.write_sysprint(f"BLDINDEX BUILT {built} RECORD(S) FOR {out_dsn} FROM {in_dsn}\n")
            except Exception:
                pass
        return 0

    def _handle_repro(self, cmd: str, dd_map: Dict[str, Any]) -> int:
        """Copies records between datasets, files, or DDs."""
        m_in_dd = re.search(r"INFILE\s*\(\s*([A-Z0-9_\-]+)\s*\)", cmd, re.IGNORECASE)
        m_in_ds = re.search(r"INDATASET\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)
        m_out_dd = re.search(r"OUTFILE\s*\(\s*([A-Z0-9_\-]+)\s*\)", cmd, re.IGNORECASE)
        m_out_ds = re.search(r"OUTDATASET\s*\(\s*([A-Z0-9_\.\-]+)\s*\)", cmd, re.IGNORECASE)

        # Resolve input source
        in_dsn = m_in_ds.group(1).strip().upper() if m_in_ds else None
        in_file = None
        in_dd_entry = None

        if m_in_dd:
            dd_name = m_in_dd.group(1).strip().upper()
            in_dd_entry = dd_map.get(dd_name)
            if in_dd_entry:
                in_file = getattr(in_dd_entry, "path", None)
                if not in_dsn:
                    in_dsn = getattr(in_dd_entry, "dsn", None)

        # Resolve output destination
        out_dsn = m_out_ds.group(1).strip().upper() if m_out_ds else None
        out_dd_entry = None
        if m_out_dd:
            dd_name = m_out_dd.group(1).strip().upper()
            out_dd_entry = dd_map.get(dd_name)
        if not out_dsn and out_dd_entry:
            out_dsn = getattr(out_dd_entry, "dsn", None)

        if not out_dsn:
            return 8

        # 1. Prefer reading from input DSN in DatasetManager if present
        records = []
        if in_dsn:
            recs = self.dataset_mgr.browse_records(in_dsn)
            if recs:
                records = [r[1] for r in recs]

        # 2. If not found in DB, try explicit DD/temp file path
        if not records:
            candidate_files = []
            if in_file and Path(str(in_file)).is_file():
                candidate_files.append(Path(str(in_file)))

            # Fallback: match DSN tokens against discovered files under the project root.
            # Do not assume a fixed application folder layout.
            if in_dsn and not candidate_files:
                parts = [p.lower() for p in in_dsn.split('.') if len(p) >= 4 and p.upper() not in ('AWS', 'VSAM', 'KSDS', 'ESDS', 'RRDS', 'PS', 'DATA')]
                skip = {".git", ".omf", ".venv", "build", "dist", "vendor-cache"}
                for root, dirnames, filenames in os.walk(self.base_dir):
                    dirnames[:] = [d for d in dirnames if d not in skip]
                    for fn in filenames:
                        stem = Path(fn).stem.lower()
                        if parts and any(p in stem or stem in p for p in parts):
                            candidate_files.append(Path(root) / fn)

            for cf in candidate_files:
                if cf.is_file():
                    loaded = self.dataset_mgr.load_from_file(out_dsn, cf)
                    if loaded > 0:
                        return 0

        # 3. Copy records read from dataset DB
        if records:
            for rec in records:
                self.dataset_mgr.write_record(out_dsn, rec)
            self.last_not_run = ""
            return 0

        self.last_not_run = "REPRO copied zero records"
        return 8
