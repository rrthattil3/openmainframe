"""Parse CICS Resource Builder (CRB) YAML resource definitions into AIR resources.

Deterministic extraction of TRANSACTION/PROGRAM/MAPSET/FILE/TDQUEUE entries from
evidenced `cics-resourcesDef.yaml`-style documents. No app-specific hardcoding.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from omf.model.air import (
    CicsDb2EntryResource,
    CicsDb2TranResource,
    CicsFileResource,
    CicsProgramResource,
    CicsGenericResource,
    CicsTdQueueResource,
    CicsTransaction,
    ConstructStatus,
)


@dataclass
class CrbParseResult:
    transactions: List[CicsTransaction] = field(default_factory=list)
    files: List[CicsFileResource] = field(default_factory=list)
    tdqueues: List[CicsTdQueueResource] = field(default_factory=list)
    mapsets: List[str] = field(default_factory=list)
    programs: List[CicsProgramResource] = field(default_factory=list)
    db2entries: List[CicsDb2EntryResource] = field(default_factory=list)
    db2trans: List[CicsDb2TranResource] = field(default_factory=list)
    resources: List[CicsGenericResource] = field(default_factory=list)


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


def parse_crb_file_full(file_path: str) -> CrbParseResult:
    try:
        text = Path(file_path).read_text(encoding="utf-8")
    except Exception:
        try:
            text = Path(file_path).read_text(encoding="latin-1")
        except Exception:
            return CrbParseResult()
    return parse_crb_text_full(text, source=file_path)


def parse_crb_text(
    text: str,
    *,
    source: str = "",
) -> Tuple[List[CicsTransaction], List[CicsFileResource], List[CicsTdQueueResource], List[str]]:
    """Backward-compatible 4-tuple parse."""
    r = parse_crb_text_full(text, source=source)
    return r.transactions, r.files, r.tdqueues, r.mapsets


def parse_crb_text_full(text: str, *, source: str = "") -> CrbParseResult:
    """Parse CRB YAML without requiring PyYAML (subset of mapping keys we need)."""
    out = CrbParseResult()

    # Prefer PyYAML when available for full fidelity
    data = _load_yaml(text)
    if data is not None:
        defs = data.get("resourceDefinitions") or data.get("resources") or []
        if isinstance(defs, dict):
            defs = [defs]
        for item in defs:
            if not isinstance(item, dict):
                continue
            # Generic capture for any CRB resource kind (no guessing).
            for k, v in item.items():
                if isinstance(v, dict):
                    rname = str(v.get("name") or "").upper()
                    if rname:
                        out.resources.append(CicsGenericResource(
                            resource_type=str(k).upper(),
                            name=rname,
                            group=str(v.get("group") or "").upper() or None,
                            source_file=source or None,
                        ))
            if "transaction" in item:
                tx = item["transaction"] or {}
                name = str(tx.get("name") or "").upper()
                program = str(tx.get("program") or "").upper()
                group = str(tx.get("group") or "").upper() or None
                if name and program:
                    out.transactions.append(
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
                    out.files.append(
                        CicsFileResource(
                            file_name=fname,
                            dsname=str(f.get("dsname") or f.get("dataset") or "").upper() or None,
                        )
                    )
            if "tdqueue" in item or "tdQueue" in item:
                t = item.get("tdqueue") or item.get("tdQueue") or {}
                qname = str(t.get("name") or "").upper()
                if qname:
                    out.tdqueues.append(CicsTdQueueResource(queue_name=qname))
            if "mapset" in item:
                m = item["mapset"] or {}
                mname = str(m.get("name") or "").upper()
                if mname and mname not in out.mapsets:
                    out.mapsets.append(mname)
            if "program" in item:
                p = item["program"] or {}
                pname = str(p.get("name") or "").upper()
                if pname:
                    out.programs.append(
                        CicsProgramResource(
                            name=pname,
                            group=str(p.get("group") or "").upper() or None,
                            language=str(p.get("language") or "").upper() or None,
                            transid=str(p.get("transid") or "").upper() or None,
                            source_file=source or None,
                        )
                    )
            if "db2entry" in item or "db2Entry" in item:
                d = item.get("db2entry") or item.get("db2Entry") or {}
                dname = str(d.get("name") or "").upper()
                if dname:
                    out.db2entries.append(
                        CicsDb2EntryResource(
                            name=dname,
                            group=str(d.get("group") or "").upper() or None,
                            plan=str(d.get("plan") or "").upper() or None,
                            source_file=source or None,
                        )
                    )
            if "db2tran" in item or "db2Tran" in item:
                d = item.get("db2tran") or item.get("db2Tran") or {}
                dname = str(d.get("name") or "").upper()
                if dname:
                    out.db2trans.append(
                        CicsDb2TranResource(
                            name=dname,
                            group=str(d.get("group") or "").upper() or None,
                            entry=str(d.get("entry") or "").upper() or None,
                            transid=str(d.get("transid") or d.get("transId") or "").upper() or None,
                            source_file=source or None,
                        )
                    )
        return out

    # Fallback: lightweight line-oriented extract for evidenced CRB shape
    return _parse_crb_lines_full(text, source=source)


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
    r = _parse_crb_lines_full(text, source=source)
    return r.transactions, r.files, r.tdqueues, r.mapsets


def _parse_crb_lines_full(text: str, *, source: str = "") -> CrbParseResult:
    """Parse the common CRB list shape without a YAML library."""
    out = CrbParseResult()

    current_kind: Optional[str] = None
    fields: Dict[str, str] = {}

    def flush() -> None:
        nonlocal current_kind, fields
        if not current_kind:
            fields = {}
            return
        # Generic capture (no guessing, no silent drop).
        gname = fields.get("name", "").upper()
        if gname:
            out.resources.append(CicsGenericResource(
                resource_type=current_kind.upper(),
                name=gname,
                group=fields.get("group", "").upper() or None,
                source_file=source or None,
            ))
        if current_kind == "transaction":
            name = fields.get("name", "").upper()
            program = fields.get("program", "").upper()
            group = fields.get("group", "").upper() or None
            if name and program:
                out.transactions.append(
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
                out.files.append(
                    CicsFileResource(
                        file_name=fname,
                        dsname=(fields.get("dsname") or fields.get("dataset") or "").upper() or None,
                    )
                )
        elif current_kind == "tdqueue":
            qname = fields.get("name", "").upper()
            if qname:
                out.tdqueues.append(CicsTdQueueResource(queue_name=qname))
        elif current_kind == "mapset":
            mname = fields.get("name", "").upper()
            if mname and mname not in out.mapsets:
                out.mapsets.append(mname)
        elif current_kind == "program":
            pname = fields.get("name", "").upper()
            if pname:
                out.programs.append(
                    CicsProgramResource(
                        name=pname,
                        group=fields.get("group", "").upper() or None,
                        language=fields.get("language", "").upper() or None,
                        transid=fields.get("transid", "").upper() or None,
                        source_file=source or None,
                    )
                )
        elif current_kind == "db2entry":
            dname = fields.get("name", "").upper()
            if dname:
                out.db2entries.append(
                    CicsDb2EntryResource(
                        name=dname,
                        group=fields.get("group", "").upper() or None,
                        plan=fields.get("plan", "").upper() or None,
                        source_file=source or None,
                    )
                )
        elif current_kind == "db2tran":
            dname = fields.get("name", "").upper()
            if dname:
                out.db2trans.append(
                    CicsDb2TranResource(
                        name=dname,
                        group=fields.get("group", "").upper() or None,
                        entry=fields.get("entry", "").upper() or None,
                        transid=fields.get("transid", "").upper() or None,
                        source_file=source or None,
                    )
                )
        current_kind = None
        fields = {}

    for raw in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        kind_m = re.match(r"^-\s*([A-Za-z][A-Za-z0-9_]*)\s*:\s*$", line.strip())
        if kind_m:
            flush()
            kind = kind_m.group(1)
            kind_l = kind.lower()
            if kind_l == "tdqueue":
                current_kind = "tdqueue"
            elif kind_l == "db2entry":
                current_kind = "db2entry"
            elif kind_l == "db2tran":
                current_kind = "db2tran"
            else:
                current_kind = kind_l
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
    return out
