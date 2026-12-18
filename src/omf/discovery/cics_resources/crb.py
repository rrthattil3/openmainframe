"""Parse CICS Resource Builder (CRB) YAML resource definitions into AIR resources.

Deterministic extraction of TRANSACTION/PROGRAM/MAPSET/FILE/TDQUEUE entries from
evidenced `cics-resourcesDef.yaml`-style documents. No app-specific hardcoding.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from omf.model.air import (
    CicsFileResource,
    CicsTdQueueResource,
    CicsTransaction,
    ConstructStatus,
)


def parse_crb_file(
    file_path: str,
) -> Tuple[List[CicsTransaction], List[CicsFileResource], List[CicsTdQueueResource], List[str]]:
    try:
        text = Path(file_path).read_text(encoding="utf-8")
    except Exception:
        try:
            text = Path(file_path).read_text(encoding="latin-1")
        except Exception:
            return [], [], [], []
    return parse_crb_text(text, source=file_path)


def parse_crb_text(
    text: str,
    *,
    source: str = "",
) -> Tuple[List[CicsTransaction], List[CicsFileResource], List[CicsTdQueueResource], List[str]]:
    """Parse CRB YAML without requiring PyYAML (subset of mapping keys we need)."""
    transactions: List[CicsTransaction] = []
    files: List[CicsFileResource] = []
    tdqueues: List[CicsTdQueueResource] = []
    mapsets: List[str] = []

    # Prefer PyYAML when available for full fidelity
    data = _load_yaml(text)
    if data is not None:
        defs = data.get("resourceDefinitions") or data.get("resources") or []
        if isinstance(defs, dict):
            defs = [defs]
        for item in defs:
            if not isinstance(item, dict):
                continue
            if "transaction" in item:
                tx = item["transaction"] or {}
                name = str(tx.get("name") or "").upper()
                program = str(tx.get("program") or "").upper()
                group = str(tx.get("group") or "").upper() or None
                if name and program:
                    transactions.append(
                        CicsTransaction(
                            trans_id=name,
                            program_name=program,
                            source_file=source or None,
                            group=group,
                            status=ConstructStatus.DETECTED,
                        )
                    )
            if "file" in item:
                f = item["file"] or {}
                fname = str(f.get("name") or "").upper()
                if fname:
                    files.append(
                        CicsFileResource(
                            file_name=fname,
                            dsname=str(f.get("dsname") or f.get("dataset") or "").upper() or None,
                        )
                    )
            if "tdqueue" in item or "tdQueue" in item:
                t = item.get("tdqueue") or item.get("tdQueue") or {}
                qname = str(t.get("name") or "").upper()
                if qname:
                    tdqueues.append(CicsTdQueueResource(queue_name=qname))
            if "mapset" in item:
                m = item["mapset"] or {}
                mname = str(m.get("name") or "").upper()
                if mname and mname not in mapsets:
                    mapsets.append(mname)
        return transactions, files, tdqueues, mapsets

    # Fallback: lightweight line-oriented extract for evidenced CRB shape
    return _parse_crb_lines(text, source=source)


def _load_yaml(text: str) -> Optional[Dict[str, Any]]:
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _parse_crb_lines(
    text: str, *, source: str = ""
) -> Tuple[List[CicsTransaction], List[CicsFileResource], List[CicsTdQueueResource], List[str]]:
    """Parse the common CRB list shape without a YAML library."""
    transactions: List[CicsTransaction] = []
    files: List[CicsFileResource] = []
    tdqueues: List[CicsTdQueueResource] = []
    mapsets: List[str] = []

    current_kind: Optional[str] = None
    fields: Dict[str, str] = {}

    def flush() -> None:
        nonlocal current_kind, fields
        if not current_kind:
            fields = {}
            return
        if current_kind == "transaction":
            name = fields.get("name", "").upper()
            program = fields.get("program", "").upper()
            group = fields.get("group", "").upper() or None
            if name and program:
                transactions.append(
                    CicsTransaction(
                        trans_id=name,
                        program_name=program,
                        source_file=source or None,
                        group=group,
                        status=ConstructStatus.DETECTED,
                    )
                )
        elif current_kind == "file":
            fname = fields.get("name", "").upper()
            if fname:
                files.append(
                    CicsFileResource(
                        file_name=fname,
                        dsname=(fields.get("dsname") or fields.get("dataset") or "").upper() or None,
                    )
                )
        elif current_kind == "tdqueue":
            qname = fields.get("name", "").upper()
            if qname:
                tdqueues.append(CicsTdQueueResource(queue_name=qname))
        elif current_kind == "mapset":
            mname = fields.get("name", "").upper()
            if mname and mname not in mapsets:
                mapsets.append(mname)
        current_kind = None
        fields = {}

    for raw in split_source_lines(text or ""):
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        kind_m = re.match(r"^-\s*(transaction|program|mapset|file|tdqueue|tdQueue)\s*:\s*$", line.strip(), re.I)
        if kind_m:
            flush()
            kind = kind_m.group(1).lower()
            current_kind = "tdqueue" if kind == "tdqueue" else kind
            continue
        # Indented key: value under current resource
        kv_m = re.match(r"^\s+([A-Za-z0-9_]+)\s*:\s*(.*?)\s*$", line)
        if kv_m and current_kind:
            key = kv_m.group(1).lower()
            val = kv_m.group(2).strip().strip("'\"")
            fields[key] = val
            continue
        # Top-level keys (resourceDefinitions:) — ignore
        if re.match(r"^[A-Za-z]", line):
            flush()
    flush()
    return transactions, files, tdqueues, mapsets
