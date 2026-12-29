"""Preprocessor rule engine.

Deterministic translators run first. Constructs outside the known verb set are
unresolved and must be mapped via the keyword cache or AI provider. Output is a
compiler intermediate, never an application-source replacement.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from omf.preproc.abi import ABI_VERSION
from omf.preproc.signature import canonicalize_statement, clean_exec_statement, content_hash, first_verb
from omf.transform.cics import CicsTranslator
from omf.transform.dli import DliTranslator
from omf.transform.sql import SqlTranslator


KNOWN_VERBS = {
    "CICS": {
        "SEND",
        "RECEIVE",
        "READ",
        "WRITE",
        "REWRITE",
        "DELETE",
        "STARTBR",
        "READNEXT",
        "READPREV",
        "ENDBR",
        "WRITEQ",
        "READQ",
        "DELETEQ",
        "RETURN",
        "XCTL",
        "LINK",
        "PUT",
        "GET",
        "SYNCPOINT",
        "ROLLBACK",
        "ASKTIME",
        "FORMATTIME",
        "HANDLE",
        "IGNORE",
        "ASSIGN",
        "ABEND",
        "DELAY",
        "START",
        "RETRIEVE",
        "INQUIRE",
        "SET",
        "BIF",
        "ENQ",
        "DEQ",
        "DUMP",
        "PUSH",
        "POP",
        "FETCH",
        "RUN",
        "EXTRACT",
        "GETMAIN",
        "FREEMAIN",
    },
    "SQL": {
        "INCLUDE",
        "DECLARE",
        "WHENEVER",
        "COMMIT",
        "ROLLBACK",
        "OPEN",
        "FETCH",
        "CLOSE",
        "INSERT",
        "UPDATE",
        "DELETE",
        "SELECT",
        "CALL",
        "LOCK",
    },
    "DLI": {"SCHD", "TERM", "CHKP", "GU", "GN", "GNP", "ISRT", "REPL", "DLET", "SCHEDULE", "TERMINATE"},
}

KNOWN_MQ = {"MQCONN", "MQOPEN", "MQPUT", "MQPUT1", "MQGET", "MQCLOSE", "MQDISC", "MQCMIT", "MQBACK", "MQINQ", "MQSET", "MQSUB", "MQSUBRQ", "MQCRTMH", "MQDLTMH"}

EXEC_RE = re.compile(r"EXEC\s+(CICS|SQL|DLI)\s+(.*?)\s+END-EXEC(\.)?", re.IGNORECASE | re.DOTALL)
MQ_CALL_RE = re.compile(r"CALL\s+['\"]([A-Z0-9]+)['\"]", re.IGNORECASE)

Resolver = Callable[[str, str, str], Optional[Dict[str, Any]]]


@dataclass
class PreprocessResult:
    text: str
    reports: List[Dict[str, Any]] = field(default_factory=list)
    rule_ids: List[str] = field(default_factory=list)
    unresolved: List[Dict[str, Any]] = field(default_factory=list)
    original_hash: str = ""
    intermediate_hash: str = ""
    abi_version: str = ABI_VERSION
    artifact_role: str = "compiler-intermediate"


class PreprocessorEngine:
    def __init__(self, resolver: Optional[Resolver] = None, dialect: str = "auto"):
        self.resolver = resolver
        self.dialect = dialect or "auto"

    def preprocess(
        self,
        source: str,
        source_path: str = "",
        *,
        fragment: bool = False,
        program_uses_cics: bool = False,
    ) -> PreprocessResult:
        """Translate EXEC CICS/DLI/SQL.

        fragment=True is for copybook fragments: translate statements only, do not
        inject program-level scaffolding. program_uses_cics=True tells CICS
        translation that the including program needs scaffolding even if only its
        copybooks contain EXEC CICS.
        """
        original_hash = content_hash(source)
        reports: List[Dict[str, Any]] = []
        rule_ids: List[str] = []
        unresolved: List[Dict[str, Any]] = []
        text = source

        unknowns = self.find_unresolved(text)
        if unknowns:
            text = self._resolve_unknowns(text, unknowns, source_path, reports, rule_ids, unresolved)

        if "EXEC CICS" in text.upper() or (program_uses_cics and not fragment):
            text, cics_reports = CicsTranslator.translate_reported(
                text, fragment=fragment, program_uses_cics=program_uses_cics
            )
            rule_ids.append("cics.deterministic.v3")
            for item in cics_reports:
                item = dict(item)
                item.setdefault("mapping_source", "deterministic")
                item.setdefault("rule_id", "cics.deterministic.v3")
                item.setdefault("file", source_path)
                item.setdefault("construct_kind", "CICS")
                reports.append(item)
        if "EXEC DLI" in text.upper():
            text, dli_reports = DliTranslator.translate_reported(text, fragment=fragment)
            rule_ids.append("dli.deterministic.v3")
            for item in dli_reports:
                item = dict(item)
                item.setdefault("mapping_source", "deterministic")
                item.setdefault("rule_id", "dli.deterministic.v3")
                item.setdefault("file", source_path)
                item.setdefault("construct_kind", "DLI")
                reports.append(item)
        if "EXEC SQL" in text.upper():
            text, sql_reports = SqlTranslator.translate(text, source_file=source_path)
            rule_ids.append("sql.deterministic.v3")
            for item in sql_reports or []:
                item = dict(item)
                item.setdefault("mapping_source", "deterministic")
                item.setdefault("rule_id", "sql.deterministic.v3")
                item.setdefault("construct_kind", "SQL")
                reports.append(item)

        for match in MQ_CALL_RE.finditer(source):
            name = match.group(1).upper()
            if name in KNOWN_MQ:
                reports.append(
                    {
                        "status": "supported",
                        "construct_kind": "MQ",
                        "statement": f"CALL '{name}'",
                        "file": source_path,
                        "mapping_source": "deterministic",
                        "rule_id": "mq.deterministic.v3",
                        "reason": f"{name} is dispatched to the durable OMF MQ runtime.",
                    }
                )
                if "mq.deterministic.v3" not in rule_ids:
                    rule_ids.append("mq.deterministic.v3")
            elif name.startswith("MQ"):
                unresolved.append(
                    {
                        "construct_kind": "MQ",
                        "statement": f"CALL '{name}'",
                        "file": source_path,
                        "reason": f"{name} has no deterministic MQ rule.",
                    }
                )

        return PreprocessResult(
            text=text,
            reports=reports,
            rule_ids=rule_ids,
            unresolved=unresolved,
            original_hash=original_hash,
            intermediate_hash=content_hash(text),
        )

    def find_unresolved(self, source: str) -> List[Dict[str, str]]:
        found = []
        masked = CicsTranslator._mask_literals_and_comments(source)
        for match in EXEC_RE.finditer(masked):
            kind = match.group(1).upper()
            original = source[match.start() : match.end()]
            inner = re.search(r"EXEC\s+(?:CICS|SQL|DLI)\s+(.*?)\s+END-EXEC", original, re.IGNORECASE | re.DOTALL)
            raw_statement = inner.group(1) if inner else ""
            statement = clean_exec_statement(raw_statement)
            verb = first_verb(statement)
            known = KNOWN_VERBS.get(kind, set())
            if verb and verb not in known:
                found.append(
                    {
                        "construct_kind": kind,
                        "statement": statement,
                        "verb": verb,
                        "line": str(source[: match.start()].count("\n") + 1),
                        "span_start": str(match.start()),
                        "span_end": str(match.end()),
                    }
                )
        return found

    def _resolve_unknowns(
        self,
        source: str,
        unknowns: List[Dict[str, str]],
        source_path: str,
        reports: List[Dict[str, Any]],
        rule_ids: List[str],
        unresolved: List[Dict[str, Any]],
    ) -> str:
        text = source
        # Replace from the end so offsets stay valid.
        ordered = sorted(unknowns, key=lambda item: int(item["span_start"]), reverse=True)
        for item in ordered:
            start = int(item["span_start"])
            end = int(item["span_end"])
            mapping = None
            if self.resolver:
                try:
                    mapping = self.resolver(item["construct_kind"], item["statement"], self.dialect)
                except Exception as exc:
                    mapping = None
                    reports.append(
                        {
                            "status": "unsupported",
                            "construct_kind": item["construct_kind"],
                            "statement": item["statement"],
                            "file": source_path,
                            "mapping_source": "ai-error",
                            "reason": str(exc),
                        }
                    )
            if not mapping:
                reason = "No deterministic rule and no validated cache/AI mapping."
                unresolved.append(
                    {
                        "construct_kind": item["construct_kind"],
                        "statement": canonicalize_statement(item["statement"]),
                        "file": source_path,
                        "line": int(item.get("line") or 0),
                        "verb": item.get("verb", ""),
                        "reason": reason,
                    }
                )
                continue
            emission = str(mapping.get("emission") or "").rstrip()
            if emission and not emission.endswith("."):
                emission += "."
            text = text[:start] + "\n" + emission + "\n" + text[end:]
            source_name = mapping.get("mapping_source") or "ai"
            rule_id = mapping.get("rule_id") or f"{source_name}.validated"
            if rule_id not in rule_ids:
                rule_ids.append(rule_id)
            reports.append(
                {
                    "status": "supported" if mapping.get("supported") else "unsupported",
                    "construct_kind": item["construct_kind"],
                    "statement": canonicalize_statement(item["statement"]),
                    "file": source_path,
                    "mapping_source": source_name,
                    "rule_id": rule_id,
                    "reason": mapping.get("reason") or "",
                    "provider": mapping.get("provider") or "",
                    "model": mapping.get("model") or "",
                    "prompt_version": mapping.get("prompt_version") or "",
                    "abi_version": mapping.get("abi_version") or ABI_VERSION,
                    "validation_status": mapping.get("validation_status") or "",
                }
            )
        return text
