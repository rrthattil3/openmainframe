"""Deterministic Dataset and Catalog parser for AIR model generation."""

import os
import re
from pathlib import Path
from typing import Dict, List, Optional

from omf.model.air import DatasetDefinition


class DatasetCatalogParser:
    """Parses IDCAMS LISTCAT output and IDCAMS DEFINE commands into DatasetDefinitions."""

    @classmethod
    def parse_listcat(cls, file_path: str) -> Dict[str, DatasetDefinition]:
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw_content = fp.read()
        except Exception:
            return {}

        datasets: Dict[str, DatasetDefinition] = {}

        # 1. Parse CLUSTER entries
        cluster_pat = re.compile(
            r"0?CLUSTER\s+-+\s+([A-Z0-9#@\$\.]+).*?"
            r"KEYLEN\s*-+\s*([0-9]+)\s+AVGLRECL\s*-+\s*([0-9]+).*?"
            r"RKP\s*-+\s*([0-9]+)\s+MAXLRECL\s*-+\s*([0-9]+)",
            re.IGNORECASE | re.DOTALL,
        )
        for m in cluster_pat.finditer(raw_content):
            dsn = m.group(1).upper()
            keylen = int(m.group(2))
            avglrecl = int(m.group(3))
            rkp = int(m.group(4))
            maxlrecl = int(m.group(5))

            datasets[dsn] = DatasetDefinition(
                dsn=dsn,
                organization="KSDS",
                record_format="F" if avglrecl == maxlrecl else "V",
                lrecl=maxlrecl,
                primary_key_offset=rkp,
                primary_key_length=keylen,
            )

        # 2. Parse AIX entries
        aix_pat = re.compile(
            r"0?AIX\s+-+\s+([A-Z0-9#@\$\.]+).*?"
            r"CLUSTER--([A-Z0-9#@\$\.]+).*?"
            r"KEYLEN\s*-+\s*([0-9]+)\s+AVGLRECL\s*-+\s*([0-9]+).*?"
            r"RKP\s*-+\s*([0-9]+)",
            re.IGNORECASE | re.DOTALL,
        )
        for m in aix_pat.finditer(raw_content):
            aix_dsn = m.group(1).upper()
            base_cluster = m.group(2).upper()
            keylen = int(m.group(3))
            rkp = int(m.group(5))
            # AXRKP is the alternate key position in the base record; prefer it for base lookups.
            axrkp = None
            tail = raw_content[m.end(): m.end() + 4000]
            ax = re.search(r"AXRKP\s*-+\s*([0-9]+)", tail, re.IGNORECASE)
            if ax:
                axrkp = int(ax.group(1))
            key_offset = axrkp if axrkp is not None else rkp

            if base_cluster in datasets:
                datasets[base_cluster].alternate_indexes.append(
                    {"aix_dsn": aix_dsn, "key_offset": key_offset, "key_length": keylen}
                )

        # 3. Parse PATH entries
        path_pat = re.compile(
            r"0?PATH\s+-+\s+([A-Z0-9#@\$\.]+).*?AIX\s+---([A-Z0-9#@\$\.]+)",
            re.IGNORECASE | re.DOTALL,
        )
        for m in path_pat.finditer(raw_content):
            path_dsn = m.group(1).upper()
            aix_dsn = m.group(2).upper()
            for ds in datasets.values():
                for aix in ds.alternate_indexes:
                    if aix.get("aix_dsn") == aix_dsn:
                        ds.paths.append(path_dsn)

        # 4. Parse NONVSAM entries
        nonvsam_pat = re.compile(r"0?NONVSAM\s+-+\s+([A-Z0-9#@\$\.]+)", re.IGNORECASE)
        for m in nonvsam_pat.finditer(raw_content):
            dsn = m.group(1).upper()
            # Check if this is a GDG generation (e.g. .G0022V00)
            gdg_m = re.match(r"^(.+)\.G([0-9]{4})V([0-9]{2})$", dsn)
            if gdg_m:
                base_name = gdg_m.group(1)
                if base_name not in datasets:
                    datasets[base_name] = DatasetDefinition(
                        dsn=base_name,
                        organization="GDG_BASE",
                        record_format="F",
                        lrecl=80,
                    )
                if dsn not in datasets[base_name].current_generations:
                    datasets[base_name].current_generations.append(dsn)
            else:
                if dsn not in datasets:
                    datasets[dsn] = DatasetDefinition(
                        dsn=dsn,
                        organization="SEQUENTIAL",
                        record_format="F",
                        lrecl=80,
                    )

        return datasets


    # ---------------- IDCAMS DEFINE CLUSTER control cards ----------------

    _IDCAMS_DEFINE_RE = re.compile(r"\bDEFINE\s+(?:CLUSTER|CL)\b", re.IGNORECASE)

    @classmethod
    def parse_idcams_define_file(cls, file_path: str) -> Dict[str, DatasetDefinition]:
        """Parse IDCAMS ``DEFINE CLUSTER`` statements in a control-card member or JCL."""
        try:
            with open(file_path, "r", encoding="latin-1") as fp:
                raw = fp.read()
        except Exception:
            return {}
        return cls.parse_idcams_define_text(raw)

    @classmethod
    def parse_idcams_define_text(cls, raw: str) -> Dict[str, DatasetDefinition]:
        """Extract KSDS/ESDS/RRDS definitions from IDCAMS ``DEFINE CLUSTER`` text.

        Uses only evidenced parameters: NAME, INDEXED/NONINDEXED/NUMBERED,
        KEYS(length offset) and RECORDSIZE(average maximum). Parameters may sit on
        the CLUSTER or the DATA component. Columns 73-80 and JCL statements are ignored.
        """
        if not raw or not re.search(r"\bDEFINE\b", raw, re.IGNORECASE):
            return {}
        cards: List[str] = []
        for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            if line.startswith("//") or line.startswith("/*"):
                cards.append(" ; ")  # a JCL statement ends any IDCAMS command
                continue
            body = line[:72]
            if body.lstrip().startswith(("/*", "*")):
                continue
            cards.append(body.rstrip())
        text = " ".join(cards)
        # Continuation hyphens / pluses join the command; drop them.
        text = re.sub(r"\s[-+](?=\s|$)", " ", text)

        datasets: Dict[str, DatasetDefinition] = {}
        starts = [m.start() for m in cls._IDCAMS_DEFINE_RE.finditer(text)]
        for idx, start in enumerate(starts):
            end = starts[idx + 1] if idx + 1 < len(starts) else len(text)
            stmt = text[start:end]
            stop = re.search(
                r"\b(DELETE|REPRO|LISTCAT|PRINT|VERIFY|ALTER|BLDINDEX|IF|SET)\b|;",
                stmt[6:],
                re.IGNORECASE,
            )
            if stop:
                stmt = stmt[: 6 + stop.start()]
            name_m = re.search(r"\bNAME\s*\(\s*([A-Z0-9#@$.&]+)\s*\)", stmt, re.IGNORECASE)
            if not name_m:
                continue
            dsn = name_m.group(1).upper().rstrip(".")
            if re.search(r"\bNONINDEXED\b", stmt, re.IGNORECASE):
                org = "ESDS"
            elif re.search(r"\bNUMBERED\b", stmt, re.IGNORECASE):
                org = "RRDS"
            else:
                org = "KSDS"
            keys_m = re.search(r"\bKEYS\s*\(\s*(\d+)[\s,]+(\d+)\s*\)", stmt, re.IGNORECASE)
            rec_m = re.search(r"\b(?:RECORDSIZE|RECSZ)\s*\(\s*(\d+)[\s,]+(\d+)\s*\)", stmt, re.IGNORECASE)
            avg = int(rec_m.group(1)) if rec_m else None
            mx = int(rec_m.group(2)) if rec_m else None
            key_len = int(keys_m.group(1)) if keys_m else 0
            key_off = int(keys_m.group(2)) if keys_m else 0
            if org == "KSDS" and not keys_m:
                key_len, key_off = 64, 0  # IDCAMS default KEYS(64 0)
            datasets[dsn] = DatasetDefinition(
                dsn=dsn,
                organization=org,
                record_format="F" if (avg is None or avg == mx) else "V",
                lrecl=mx or 80,
                primary_key_offset=key_off if org == "KSDS" else 0,
                primary_key_length=key_len if org == "KSDS" else 0,
            )
        return datasets
