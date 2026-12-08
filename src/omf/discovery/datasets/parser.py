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

