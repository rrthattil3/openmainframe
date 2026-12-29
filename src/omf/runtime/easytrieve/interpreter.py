"""Small built-in Easytrieve interpreter.

This is an OMF-native runtime for a common Easytrieve subset (not a no-op).
Unsupported statements fail with an explicit diagnostic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class EasytrieveError(RuntimeError):
    pass


@dataclass
class FieldDef:
    name: str
    start: int = 1
    length: int = 1
    typ: str = "A"
    decimals: int = 0
    value: Any = None
    heading: str = ""


@dataclass
class FileDef:
    name: str
    record_len: int = 0
    fields: Dict[str, FieldDef] = field(default_factory=dict)
    records: List[bytes] = field(default_factory=list)
    index: int = 0
    eof: bool = False
    current: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ReportDef:
    name: str
    linesize: int = 132
    title: str = ""
    headings: Dict[str, str] = field(default_factory=dict)
    line_fields: List[str] = field(default_factory=list)
    sequence: List[str] = field(default_factory=list)
    control: List[str] = field(default_factory=list)
    rows: List[Dict[str, Any]] = field(default_factory=list)


def _to_num(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    if val is None or val == "":
        return Decimal(0)
    try:
        s = str(val).strip().replace(",", "")
        if s == "" or s == "+" or s == "-":
            return Decimal(0)
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return Decimal(0)


def _parse_literal(tok: str) -> Any:
    t = tok.strip()
    if len(t) >= 2 and ((t[0] == "'" and t[-1] == "'") or (t[0] == '"' and t[-1] == '"')):
        return t[1:-1]
    if re.fullmatch(r"[+-]?\d+", t):
        try:
            return int(t)
        except Exception:
            return _to_num(t)
    if re.fullmatch(r"[+-]?\d+\.\d+", t):
        return _to_num(t)
    return None


class EasytrieveInterpreter:
    def __init__(self, source: str, dd_files: Optional[Dict[str, str]] = None):
        self.source = source
        self.dd_files = {str(k).upper(): str(v) for k, v in (dd_files or {}).items()}
        self.files: Dict[str, FileDef] = {}
        self.fields: Dict[str, FieldDef] = {}
        self.reports: Dict[str, ReportDef] = {}
        self.procs: Dict[str, List[Tuple[int, str]]] = {}
        self.lines: List[Tuple[int, str]] = []
        self.output: List[str] = []
        self.last_job_input: Optional[str] = None

    def run(self) -> str:
        self.lines = self._preprocess(self.source)
        self._index_procs()
        self._parse_declarations()
        self._execute_jobs()
        self._render_reports()
        return "\n".join(self.output).rstrip() + ("\n" if self.output else "")

    def _preprocess(self, text: str) -> List[Tuple[int, str]]:
        out = []
        for i, raw in enumerate((text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"), start=1):
            line = raw.rstrip()
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("*") or stripped.startswith("//"):
                continue
            # allow line number prefix sometimes seen
            m = re.match(r"^\s*\d+\s+(.*)$", line)
            body = m.group(1).rstrip() if m else line
            body = body.strip()
            if not body or body.startswith("*"):
                continue
            out.append((i, body))
        return out

    def _index_procs(self) -> None:
        i = 0
        while i < len(self.lines):
            ln, text = self.lines[i]
            m = re.match(r"^([A-Z0-9#@$-]+)\s*\.\s*PROC\b", text, re.IGNORECASE)
            if m:
                name = m.group(1).upper()
                body = []
                i += 1
                while i < len(self.lines):
                    l2, t2 = self.lines[i]
                    if re.match(r"^(END-PROC|ENDP)\b", t2, re.IGNORECASE):
                        break
                    body.append((l2, t2))
                    i += 1
                self.procs[name] = body
            i += 1

    def _parse_declarations(self) -> None:
        current_file: Optional[str] = None
        for ln, text in self.lines:
            up = text.upper()
            if up.startswith("FILE "):
                m = re.match(r"^FILE\s+([A-Z0-9#@$-]+)(?:\s+.*)?$", text, re.IGNORECASE)
                if not m:
                    raise EasytrieveError(f"Line {ln}: invalid FILE statement: {text}")
                name = m.group(1).upper()
                rec_m = re.search(r"\b[FA-Z]*\((\d+)", text, re.IGNORECASE)
                rec_len = int(rec_m.group(1)) if rec_m else 0
                fd = self.files.setdefault(name, FileDef(name=name, record_len=rec_len))
                if rec_len:
                    fd.record_len = rec_len
                current_file = name
                continue

            # DEFINE name start len type [decimals] ...
            m = re.match(r"^(?:DEFINE\s+)?([A-Z0-9#@$-]+)\s+(\d+)\s+(\d+)\s+([ABNPUI])(?:\s+(\d+))?(?:\s+.*)?$", text, re.IGNORECASE)
            if m and not up.startswith("JOB ") and not up.startswith("REPORT "):
                name = m.group(1).upper()
                start = int(m.group(2))
                length = int(m.group(3))
                typ = m.group(4).upper()
                dec = int(m.group(5) or 0)
                fd = FieldDef(name=name, start=start, length=length, typ=typ, decimals=dec)
                self.fields[name] = fd
                if current_file and current_file in self.files:
                    self.files[current_file].fields[name] = fd
                continue

            # Working storage DEFINE: DEFINE NAME W length type [dec]
            m = re.match(r"^DEFINE\s+([A-Z0-9#@$-]+)\s+(?:W|S)\s+(\d+)\s+([ABNPUI])(?:\s+(\d+))?(?:\s+VALUE\s+(.+))?$", text, re.IGNORECASE)
            if m:
                name = m.group(1).upper()
                fd = FieldDef(name=name, start=0, length=int(m.group(2)), typ=m.group(3).upper(), decimals=int(m.group(4) or 0))
                if m.group(5):
                    fd.value = self._eval_expr(m.group(5).strip(), {})
                else:
                    fd.value = "" if fd.typ == "A" else 0
                self.fields[name] = fd
                continue

            if up.startswith("REPORT "):
                parts = text.split()
                name = parts[1].upper() if len(parts) > 1 else f"REPORT{len(self.reports)+1}"
                rep = self.reports.setdefault(name, ReportDef(name=name))
                mls = re.search(r"\bLINESIZE\s+(\d+)\b", text, re.IGNORECASE)
                if mls:
                    rep.linesize = int(mls.group(1))
                continue
            if up.startswith("TITLE "):
                if self.reports:
                    rep = list(self.reports.values())[-1]
                    m = re.search(r"^TITLE\s+\d+\s+(.+)$", text, re.IGNORECASE)
                    if m:
                        rep.title = str(_parse_literal(m.group(1).strip()) or m.group(1).strip().strip("'\""))
                continue
            if up.startswith("LINE "):
                if self.reports:
                    rep = list(self.reports.values())[-1]
                    m = re.match(r"^LINE\s+\d+\s+(.+)$", text, re.IGNORECASE)
                    if m:
                        rep.line_fields = [x.upper() for x in self._split_args(m.group(1)) if x]
                continue
            if up.startswith("SEQUENCE "):
                if self.reports:
                    rep = list(self.reports.values())[-1]
                    rep.sequence = [x.upper() for x in self._split_args(text.split(None,1)[1]) if x.upper() not in ('D','A')]
                continue
            if up.startswith("CONTROL "):
                if self.reports:
                    rep = list(self.reports.values())[-1]
                    rep.control = [x.upper() for x in self._split_args(text.split(None,1)[1])]
                continue
            if up.startswith("HEADING "):
                if self.reports:
                    rep = list(self.reports.values())[-1]
                    m = re.match(r"^HEADING\s+([A-Z0-9#@$-]+)\s+(.+)$", text, re.IGNORECASE)
                    if m:
                        rep.headings[m.group(1).upper()] = str(_parse_literal(m.group(2).strip()) or m.group(2).strip().strip("'\""))
                continue

    def _load_file_records(self, name: str) -> None:
        f = self.files.get(name.upper())
        if not f:
            raise EasytrieveError(f"Unknown FILE '{name}'")
        if f.records:
            return
        path = self.dd_files.get(name.upper())
        if not path:
            # try by same name
            path = self.dd_files.get(Path(name).stem.upper())
        if not path or not Path(path).exists():
            f.records = []
            f.eof = True
            return
        data = Path(path).read_bytes()
        rec_len = f.record_len
        if rec_len > 0:
            # fixed-length records; support newline-delimited too
            if b"\n" in data:
                lines = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
                f.records = [l.ljust(rec_len)[:rec_len] for l in lines if l != b""]
            else:
                f.records = [data[i:i+rec_len] for i in range(0, len(data), rec_len) if data[i:i+rec_len]]
        else:
            lines = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
            f.records = [l for l in lines if l != b""]
        f.index = 0
        f.eof = len(f.records) == 0

    def _decode_record(self, file_name: str) -> Dict[str, Any]:
        f = self.files[file_name.upper()]
        rec = f.records[f.index] if f.index < len(f.records) else b""
        out: Dict[str, Any] = {}
        for name, fd in f.fields.items():
            raw = rec[fd.start-1:fd.start-1+fd.length] if fd.start > 0 else b""
            out[name] = self._decode_field(raw, fd)
        f.current = out
        return out

    def _decode_field(self, raw: bytes, fd: FieldDef) -> Any:
        if fd.typ == "P":
            return self._decode_packed(raw, fd.decimals)
        if fd.typ in ("U",):
            return self._decode_packed(raw, fd.decimals, signed=False)
        if fd.typ in ("B",):
            n = int.from_bytes(raw, byteorder="big", signed=True) if raw else 0
            if fd.decimals:
                return Decimal(n) / (Decimal(10) ** fd.decimals)
            return n
        txt = raw.decode("latin-1", errors="ignore")
        if fd.typ in ("N",):
            s = txt.strip()
            if s == "" or not re.fullmatch(r"[+-]?\d+", s):
                # try zoned-like last digit
                digits = re.sub(r"\D", "", s)
                val = int(digits) if digits else 0
                if fd.decimals:
                    return Decimal(val) / (Decimal(10) ** fd.decimals)
                return val
            val = int(s)
            if fd.decimals:
                return Decimal(val) / (Decimal(10) ** fd.decimals)
            return val
        return txt.rstrip()

    def _decode_packed(self, raw: bytes, decimals: int, signed: bool = True) -> Any:
        if not raw:
            return Decimal(0) if decimals else 0
        nibbles = []
        for b in raw:
            nibbles.append((b >> 4) & 0xF)
            nibbles.append(b & 0xF)
        if not nibbles:
            return 0
        sign_nib = nibbles[-1]
        digits = "".join(str(n) for n in nibbles[:-1] if n <= 9)
        if digits == "":
            val = 0
        else:
            val = int(digits)
        if signed and sign_nib in (0xD, 0xB):
            val = -val
        if decimals:
            return Decimal(val) / (Decimal(10) ** decimals)
        return val

    def _encode_field(self, val: Any, fd: FieldDef) -> bytes:
        """Encode a Python value into fixed-width field bytes (deterministic)."""
        length = max(0, fd.length)
        if getattr(fd, 'kind', 'A') == 'P':
            try:
                dec = _to_num(val)
            except Exception:
                dec = Decimal(0)
            decimals = getattr(fd, 'decimals', 0) or 0
            if decimals:
                dec = (dec * (Decimal(10) ** decimals)).to_integral_value()
            else:
                dec = dec.to_integral_value()
            sign = 0xC if dec >= 0 else 0xD
            digits = list(str(abs(int(dec))))
            nibbles_len = length * 2
            digits_needed = max(1, nibbles_len - 1)
            digits = (['0'] * max(0, digits_needed - len(digits)) + digits)[-digits_needed:]
            nibbles = [int(d) if d.isdigit() else 0 for d in digits] + [sign]
            out = bytearray()
            for i in range(0, len(nibbles), 2):
                hi = nibbles[i] if i < len(nibbles) else 0
                lo = nibbles[i+1] if i + 1 < len(nibbles) else 0xF
                out.append(((hi & 0xF) << 4) | (lo & 0xF))
            return bytes(out[:length]).ljust(length, b'\x00')
        if getattr(fd, 'kind', 'A') == 'N':
            s = '' if val is None else str(val).strip()
            try:
                n = _to_num(s)
                decimals = getattr(fd, 'decimals', 0) or 0
                if decimals:
                    s = str(abs(int((n * (Decimal(10) ** decimals)).to_integral_value())))
                else:
                    s = str(abs(int(n.to_integral_value())))
            except Exception:
                s = re.sub(r'[^0-9]', '', s) or '0'
            return s.rjust(length, '0')[-length:].encode('latin-1', errors='replace')
        s = '' if val is None else str(val)
        return s.encode('latin-1', errors='replace')[:length].ljust(length, b' ')

    def _current_scope(self) -> Dict[str, Any]:
        scope: Dict[str, Any] = {}
        for name, fd in self.fields.items():
            if fd.start == 0:
                scope[name] = fd.value
        if self.last_job_input and self.last_job_input in self.files:
            scope.update(self.files[self.last_job_input].current)
        for f in self.files.values():
            scope[f"EOF-{f.name}"] = f.eof
            scope[f"EOF_{f.name}"] = f.eof
        return scope

    def _write_scope_back(self, scope: Dict[str, Any]) -> None:
        for name, fd in self.fields.items():
            if fd.start == 0 and name in scope:
                fd.value = scope[name]
        if self.last_job_input and self.last_job_input in self.files:
            for k in list(self.files[self.last_job_input].current.keys()):
                if k in scope:
                    self.files[self.last_job_input].current[k] = scope[k]

    def _eval_expr(self, expr: str, scope: Dict[str, Any]) -> Any:
        e = expr.strip()
        lit = _parse_literal(e)
        if lit is not None:
            return lit
        # string concat with + not handled except arithmetic; keep simple
        parts = [p.strip() for p in re.split(r"\s+", e) if p.strip()]
        if len(parts) == 1:
            name = parts[0].upper()
            if name in scope:
                return scope[name]
            if name in self.fields and self.fields[name].start == 0:
                return self.fields[name].value
            return name
        # simple binary arithmetic
        m = re.match(r"^(.+?)\s*([\+\-\*/])\s*(.+)$", e)
        if m:
            a = _to_num(self._eval_expr(m.group(1), scope))
            op = m.group(2)
            b = _to_num(self._eval_expr(m.group(3), scope))
            if op == '+': return a + b
            if op == '-': return a - b
            if op == '*': return a * b
            if op == '/': return (a / b) if b != 0 else Decimal(0)
        # fallback: unresolved name
        name = e.upper()
        if name in scope:
            return scope[name]
        return e

    def _eval_condition(self, cond: str, scope: Dict[str, Any]) -> bool:
        c = cond.strip()
        m = re.match(r"^(.+?)\s*(EQ|NE|GT|GE|LT|LE|=|<>|><|>=|<=|>|<)\s*(.+)$", c, re.IGNORECASE)
        if m:
            left = self._eval_expr(m.group(1), scope)
            op = m.group(2).upper()
            right = self._eval_expr(m.group(3), scope)
            # numeric compare when possible
            try:
                ln = _to_num(left); rn = _to_num(right)
                numeric = True
            except Exception:
                numeric = False
            if op in ('EQ', '='):
                return ln == rn if numeric else str(left).strip() == str(right).strip()
            if op in ('NE', '<>', '><'):
                return ln != rn if numeric else str(left).strip() != str(right).strip()
            if op in ('GT', '>'):
                return ln > rn if numeric else str(left).strip() > str(right).strip()
            if op in ('GE', '>='):
                return ln >= rn if numeric else str(left).strip() >= str(right).strip()
            if op in ('LT', '<'):
                return ln < rn if numeric else str(left).strip() < str(right).strip()
            if op in ('LE', '<='):
                return ln <= rn if numeric else str(left).strip() <= str(right).strip()
        # EOF file
        m = re.match(r"^EOF\s+([A-Z0-9#@$-]+)$", c, re.IGNORECASE)
        if m:
            f = self.files.get(m.group(1).upper())
            return bool(f.eof) if f else True
        # truthy
        v = self._eval_expr(c, scope)
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, Decimal)):
            return v != 0
        return str(v).strip() not in ("", "0", "FALSE", "N")

    def _execute_jobs(self) -> None:
        # collect JOB blocks
        i = 0
        while i < len(self.lines):
            ln, text = self.lines[i]
            if re.match(r"^JOB\b", text, re.IGNORECASE):
                # parse JOB
                m_in = re.search(r"\bINPUT\s+([A-Z0-9#@$-]+|NULL)\b", text, re.IGNORECASE)
                input_name = None
                if m_in:
                    name = m_in.group(1).upper()
                    input_name = None if name == "NULL" else name
                elif self.files:
                    input_name = next(iter(self.files.keys()))
                self.last_job_input = input_name
                # gather statements until next JOB/REPORT/SORT at top-level
                body: List[Tuple[int, str]] = []
                i += 1
                while i < len(self.lines):
                    l2, t2 = self.lines[i]
                    if re.match(r"^(JOB|REPORT|SORT)\b", t2, re.IGNORECASE):
                        break
                    # skip report declaration lines
                    body.append((l2, t2))
                    i += 1
                self._run_job_body(body, input_name)
                continue
            i += 1

    def _run_job_body(self, body: List[Tuple[int, str]], input_name: Optional[str]) -> None:
        if input_name:
            self._load_file_records(input_name)
            f = self.files[input_name]
            while not f.eof:
                if f.index >= len(f.records):
                    f.eof = True
                    break
                self._decode_record(input_name)
                self._exec_statements(body, 0)
                self._write_scope_back(self._current_scope())
                f.index += 1
                if f.index >= len(f.records):
                    f.eof = True
                    break
        else:
            self._exec_statements(body, 0)

    def _exec_statements(self, stmts: List[Tuple[int, str]], depth: int) -> None:
        i = 0
        scope = self._current_scope()
        while i < len(stmts):
            ln, text = stmts[i]
            up = text.upper().strip()
            if up == '' or up.startswith('*'):
                i += 1; continue
            if re.match(r"^(END-PROC|ENDP)\b", up):
                return
            if re.match(r"^STOP\b", up):
                # mark eof on all files
                for f in self.files.values():
                    f.eof = True
                return
            if re.match(r"^GOTO\s+JOB\b", up):
                return
            m = re.match(r"^(?:GO\s+TO|GOTO)\s+([A-Z0-9#@$-]+)\b", text, re.IGNORECASE)
            if m:
                label = m.group(1).upper()
                # find label in same body
                for j,(l2,t2) in enumerate(stmts):
                    if re.match(rf"^{re.escape(label)}\s*\.?\s*$", t2.strip(), re.IGNORECASE):
                        i = j + 1
                        break
                else:
                    # treat as no-op if label is PROC (handled by PERFORM)
                    raise EasytrieveError(f"Line {ln}: GOTO target not found: {label}")
                continue

            m = re.match(r"^PERFORM\s+([A-Z0-9#@$-]+)\b", text, re.IGNORECASE)
            if m:
                name = m.group(1).upper()
                proc = self.procs.get(name)
                if proc is None:
                    raise EasytrieveError(f"Line {ln}: PERFORM target not found: {name}")
                self._write_scope_back(scope)
                self._exec_statements(proc, depth+1)
                scope = self._current_scope()
                i += 1
                continue

            m = re.match(r"^DISPLAY\s+(.*)$", text, re.IGNORECASE)
            if m:
                rest = m.group(1).strip()
                # handle DISPLAY file, ... or DISPLAY 'lit' field
                parts = self._split_args(rest)
                vals = []
                for p in parts:
                    if p.upper() in ("SKIP", "COL", "POS", "TITLE", "NOTITLE", "HEX"):
                        continue
                    if p.upper() in self.files:
                        continue
                    lit = _parse_literal(p)
                    if lit is not None:
                        vals.append(str(lit))
                    else:
                        vals.append(str(self._eval_expr(p, scope)))
                self.output.append(" ".join(vals))
                i += 1; continue

            m = re.match(r"^PRINT\s+([A-Z0-9#@$-]+)\b", text, re.IGNORECASE)
            if m:
                rname = m.group(1).upper()
                rep = self.reports.setdefault(rname, ReportDef(name=rname))
                row = dict(scope)
                rep.rows.append(row)
                i += 1; continue

            m = re.match(r"^GET\s+([A-Z0-9#@$-]+)\b", text, re.IGNORECASE)
            if m:
                fname = m.group(1).upper()
                f = self.files.get(fname)
                if not f:
                    raise EasytrieveError(f"Line {ln}: unknown file {fname}")
                if f.index >= len(f.records):
                    f.eof = True
                else:
                    # advance to next record on GET
                    f.index += 1
                    if f.index >= len(f.records):
                        f.eof = True
                    else:
                        self._decode_record(fname)
                        scope.update(f.current)
                i += 1; continue

            m = re.match(r"^MOVE\s+(.+?)\s+TO\s+([A-Z0-9#@$-]+)\s*$", text, re.IGNORECASE)
            if m:
                scope[m.group(2).upper()] = self._eval_expr(m.group(1), scope)
                self._write_scope_back(scope)
                i += 1; continue

            # assignment: NAME = expr
            m = re.match(r"^([A-Z0-9#@$-]+)\s*=\s*(.+)$", text)
            if m and m.group(1).upper() not in ("IF", "FILE", "DEFINE", "JOB", "REPORT", "PRINT", "DISPLAY", "GET", "PUT"):
                scope[m.group(1).upper()] = self._eval_expr(m.group(2), scope)
                self._write_scope_back(scope)
                i += 1; continue

            # IF block
            m = re.match(r"^IF\s+(.+)$", text, re.IGNORECASE)
            if m:
                cond_text = m.group(1).strip()
                # collect block
                true_block, false_block, next_i = self._collect_if(stmts, i)
                # condition is on first IF line
                cond = true_block[0][1]
                cond = re.sub(r"^IF\s+", "", cond, flags=re.IGNORECASE).strip()
                taken = False
                if self._eval_condition(cond, scope):
                    self._exec_statements(true_block[1:], depth+1)
                    taken = True
                else:
                    # check else-if chain in false_block
                    self._exec_else_chain(false_block, scope, depth+1)
                scope = self._current_scope()
                i = next_i
                continue

            # PUT file - write current record buffer to output file
            m = re.match(r"^PUT\s+([A-Z0-9#@$-]+)\b", text, re.IGNORECASE)
            if m:
                fname = m.group(1).upper()
                f = self.files.get(fname)
                if not f:
                    raise EasytrieveError(f"Line {ln}: unknown file {fname}")
                # encode record from scope/field values
                rec = bytearray(f.lrecl)
                for nm, fd in self.fields.items():
                    if fd.file != fname:
                        continue
                    val = scope.get(nm, "")
                    raw = self._encode_field(val, fd)
                    end = min(fd.start - 1 + len(raw), len(rec))
                    rec[fd.start - 1:end] = raw[:end - (fd.start - 1)]
                f.records.append(bytes(rec))
                i += 1; continue

            # READ alias for GET (sequential)
            m = re.match(r"^READ\s+([A-Z0-9#@$-]+)\b", text, re.IGNORECASE)
            if m:
                fname = m.group(1).upper()
                f = self.files.get(fname)
                if not f:
                    raise EasytrieveError(f"Line {ln}: unknown file {fname}")
                if f.index >= len(f.records):
                    f.eof = True
                else:
                    self._decode_record(fname)
                    scope.update(f.current)
                    f.index += 1
                    if f.index >= len(f.records):
                        f.eof = True
                i += 1; continue

            # MOVE LIKE source TO target (copy same-named fields)
            m = re.match(r"^MOVE\s+LIKE\s+([A-Z0-9#@$-]+)\s+TO\s+([A-Z0-9#@$-]+)\s*$", text, re.IGNORECASE)
            if m:
                src, dst = m.group(1).upper(), m.group(2).upper()
                # copy matching field names by file/record prefix
                for nm, fd in self.fields.items():
                    if fd.file == src or src == nm:
                        # find destination field with same short name
                        pass
                # simple fallback: copy scope keys that exist in both file field sets
                src_fields = {n for n,fd in self.fields.items() if fd.file == src}
                dst_fields = {n for n,fd in self.fields.items() if fd.file == dst}
                common = src_fields & dst_fields
                if not common:
                    # try prefix-stripped match
                    for n,fd in self.fields.items():
                        if fd.file == src:
                            suffix = n
                            for dn,dfd in self.fields.items():
                                if dfd.file == dst and (dn == n or dn.endswith(suffix) or suffix.endswith(dn)):
                                    scope[dn] = scope.get(n)
                else:
                    for n in common:
                        scope[n] = scope.get(n)
                self._write_scope_back(scope)
                i += 1; continue

            # Basic arithmetic verbs
            m = re.match(r"^(ADD|SUBTRACT|MULTIPLY|DIVIDE)\s+(.+)$", text, re.IGNORECASE)
            if m:
                verb = m.group(1).upper()
                rest = m.group(2).strip()
                # ADD a TO b / ADD a b GIVING c / SUBTRACT a FROM b / MULTIPLY a BY b / DIVIDE a INTO b
                m2 = re.match(r"(.+?)\s+TO\s+([A-Z0-9#@$-]+)\s*$", rest, re.IGNORECASE)
                if m2 and verb == 'ADD':
                    scope[m2.group(2).upper()] = _to_num(self._eval_expr(m2.group(1), scope)) + _to_num(scope.get(m2.group(2).upper(), 0))
                    self._write_scope_back(scope); i += 1; continue
                m2 = re.match(r"(.+?)\s+FROM\s+([A-Z0-9#@$-]+)\s*$", rest, re.IGNORECASE)
                if m2 and verb == 'SUBTRACT':
                    scope[m2.group(2).upper()] = _to_num(scope.get(m2.group(2).upper(), 0)) - _to_num(self._eval_expr(m2.group(1), scope))
                    self._write_scope_back(scope); i += 1; continue
                m2 = re.match(r"(.+?)\s+BY\s+([A-Z0-9#@$-]+)\s*$", rest, re.IGNORECASE)
                if m2 and verb == 'MULTIPLY':
                    scope[m2.group(2).upper()] = _to_num(self._eval_expr(m2.group(1), scope)) * _to_num(scope.get(m2.group(2).upper(), 0))
                    self._write_scope_back(scope); i += 1; continue
                m2 = re.match(r"(.+?)\s+INTO\s+([A-Z0-9#@$-]+)\s*$", rest, re.IGNORECASE)
                if m2 and verb == 'DIVIDE':
                    denom = _to_num(self._eval_expr(m2.group(1), scope))
                    if denom == 0:
                        raise EasytrieveError(f"Line {ln}: division by zero")
                    scope[m2.group(2).upper()] = _to_num(scope.get(m2.group(2).upper(), 0)) / denom
                    self._write_scope_back(scope); i += 1; continue
                raise EasytrieveError(f"Line {ln}: unsupported {verb} form: {text}")

            # DO WHILE/UNTIL ... END-DO
            m = re.match(r"^DO\s+(WHILE|UNTIL)\s+(.+)$", text, re.IGNORECASE)
            if m:
                kind = m.group(1).upper()
                cond = m.group(2).strip()
                # collect body
                body = []
                depth_do = 0
                j = i + 1
                while j < len(stmts):
                    u2 = stmts[j][1].upper().strip()
                    if re.match(r"^DO\b", u2):
                        depth_do += 1
                    if re.match(r"^(END-DO|ENDDO)\b", u2):
                        if depth_do == 0:
                            break
                        depth_do -= 1
                    body.append(stmts[j])
                    j += 1
                if j >= len(stmts) or not re.match(r"^(END-DO|ENDDO)\b", stmts[j][1].upper().strip()):
                    raise EasytrieveError(f"Line {ln}: DO without END-DO")
                limit = 100000
                n = 0
                while True:
                    cond_val = self._eval_condition(cond, scope)
                    if kind == 'WHILE' and not cond_val:
                        break
                    if kind == 'UNTIL' and cond_val:
                        break
                    self._exec_statements(body, depth+1)
                    scope = self._current_scope()
                    n += 1
                    if n > limit:
                        raise EasytrieveError(f"Line {ln}: DO loop exceeded safety limit ({limit})")
                    if kind == 'UNTIL':
                        # evaluate after body
                        cond_val = self._eval_condition(cond, scope)
                        if cond_val:
                            break
                i = j + 1
                continue

            # NEWPAGE / SKIP - report/output controls (no-op when no printer context)
            if re.match(r"^(NEWPAGE|SKIP)\b", up):
                if up.startswith('SKIP'):
                    self.output.append("")
                i += 1; continue

            # REPORT sub-statements inside body - collect when seen in top-level parse? ignore here
            if re.match(r"^(TITLE|LINE|SEQUENCE|CONTROL|HEADING|SUM|PAGE-BREAK)\b", up):
                self._apply_report_stmt(text)
                i += 1; continue

            # PROC label line
            if re.match(r"^[A-Z0-9#@$-]+\s*\.\s*PROC\b", up):
                # skip body
                i += 1
                while i < len(stmts) and not re.match(r"^(END-PROC|ENDP)\b", stmts[i][1], re.IGNORECASE):
                    i += 1
                i += 1
                continue

            # label
            if re.match(r"^[A-Z0-9#@$-]+\s*\.?\s*$", text):
                i += 1; continue

            raise EasytrieveError(f"Line {ln}: unsupported Easytrieve statement: {text}")

    def _split_args(self, s: str) -> List[str]:
        args = []
        cur = ''
        q = None
        for ch in s:
            if q:
                cur += ch
                if ch == q:
                    q = None
                continue
            if ch in ("'", '"'):
                q = ch; cur += ch; continue
            if ch.isspace() or ch == ',':
                if cur:
                    args.append(cur); cur=''
                continue
            cur += ch
        if cur: args.append(cur)
        return args

    def _collect_if(self, stmts: List[Tuple[int, str]], start: int) -> Tuple[List[Tuple[int,str]], List[Tuple[int,str]], int]:
        # returns (true_block including IF line, false_block starting at ELSE/ELSE-IF, next_index_after_end)
        depth = 0
        true_block = []
        false_block = []
        i = start
        in_false = False
        while i < len(stmts):
            ln, text = stmts[i]
            up = text.upper().strip()
            if re.match(r"^IF\b", up):
                depth += 1
                if in_false: false_block.append((ln,text))
                else: true_block.append((ln,text))
                i += 1; continue
            if depth == 1 and re.match(r"^(ELSE\b|ELSE-IF\b)", up):
                in_false = True
                false_block.append((ln,text))
                i += 1; continue
            if re.match(r"^END-IF\b", up):
                depth -= 1
                if depth == 0:
                    i += 1
                    return true_block, false_block, i
                if in_false: false_block.append((ln,text))
                else: true_block.append((ln,text))
                i += 1; continue
            if in_false: false_block.append((ln,text))
            else: true_block.append((ln,text))
            i += 1
        return true_block, false_block, i

    def _exec_else_chain(self, false_block: List[Tuple[int,str]], scope: Dict[str,Any], depth:int) -> None:
        if not false_block:
            return
        ln, text = false_block[0]
        up = text.upper().strip()
        if up == 'ELSE':
            self._exec_statements(false_block[1:], depth)
            return
        if up.startswith('ELSE-IF'):
            cond = re.sub(r"^ELSE-IF\s+", "", text, flags=re.IGNORECASE).strip()
            # find nested else
            # reuse collect_if-like split
            rest = false_block
            # build a pseudo-if
            # split at next ELSE/ELSE-IF at same depth
            true_part = []
            false_part = []
            d = 0
            in_false = False
            for j,(l2,t2) in enumerate(rest):
                u2 = t2.upper().strip()
                if re.match(r"^(IF|ELSE-IF)\b", u2) and j == 0:
                    d = 1; true_part.append((l2,t2)); continue
                if re.match(r"^IF\b", u2):
                    d += 1
                if d == 1 and re.match(r"^(ELSE\b|ELSE-IF\b)", u2) and j != 0:
                    in_false = True
                if re.match(r"^END-IF\b", u2):
                    d -= 1
                if in_false: false_part.append((l2,t2))
                else: true_part.append((l2,t2))
            if self._eval_condition(cond, scope):
                self._exec_statements(true_part[1:], depth)
            else:
                self._exec_else_chain(false_part, scope, depth)
            return
        # plain else body
        self._exec_statements(false_block, depth)

    def _apply_report_stmt(self, text: str) -> None:
        # apply to last report if exists
        if not self.reports:
            return
        rep = list(self.reports.values())[-1]
        up = text.upper()
        m = re.search(r"^TITLE\s+\d+\s+(.+)$", text, re.IGNORECASE)
        if m:
            rep.title = _parse_literal(m.group(1).strip()) or m.group(1).strip().strip("'\"")
            return
        m = re.match(r"^LINE\s+\d+\s+(.+)$", text, re.IGNORECASE)
        if m:
            rep.line_fields = [x.upper() for x in self._split_args(m.group(1)) if x]
            return
        m = re.match(r"^SEQUENCE\s+(.+)$", text, re.IGNORECASE)
        if m:
            rep.sequence = [x.upper() for x in self._split_args(m.group(1)) if x.upper() not in ('D','A')]
            return
        m = re.match(r"^CONTROL\s+(.+)$", text, re.IGNORECASE)
        if m:
            rep.control = [x.upper() for x in self._split_args(m.group(1))]
            return
        m = re.match(r"^HEADING\s+([A-Z0-9#@$-]+)\s+(.+)$", text, re.IGNORECASE)
        if m:
            rep.headings[m.group(1).upper()] = str(_parse_literal(m.group(2).strip()) or m.group(2).strip().strip("'\""))
            return

    def _render_reports(self) -> None:
        for rep in self.reports.values():
            if not rep.rows and not rep.line_fields:
                continue
            if rep.title:
                self.output.append(rep.title)
            fields = rep.line_fields or (list(rep.rows[0].keys()) if rep.rows else [])
            if fields:
                headers = [rep.headings.get(f, f) for f in fields]
                self.output.append(" ".join(headers))
            for row in rep.rows:
                vals = []
                for f in fields:
                    v = row.get(f, row.get(f.upper(), ""))
                    vals.append(str(v))
                self.output.append(" ".join(vals))
