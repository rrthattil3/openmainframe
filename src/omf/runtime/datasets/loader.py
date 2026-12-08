"""Load discovered datasets for one source root. No sample-named loader."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from omf.runtime.encoding import decode_record


_GENERIC = {
    "AWS", "VSAM", "KSDS", "ESDS", "RRDS", "PS", "DATA", "M2",
    "FILE", "CLUSTER", "GDG", "BASE",
}
_DATA_EXTS = {".dat", ".ps", ".txt", ".bin", ".data"}


def load_discovered_datasets(
    air: Any,
    dataset_mgr: Any,
    encoding_profile: str = "ascii",
) -> Dict[str, Any]:
    """Create catalog datasets and load matching data files. Unmatched datasets are reported."""
    loaded: List[Dict[str, Any]] = []
    unmatched: List[str] = []
    not_loaded: List[Dict[str, str]] = []
    files = _data_files(air)
    datasets = getattr(air, "datasets", {}) or {}
    for dsn, definition in datasets.items():
        name = str(getattr(definition, "dsn", None) or dsn).upper()
        _define(dataset_mgr, name, definition)
        match = _match_file(name, files, encoding_profile)
        if match is None:
            unmatched.append(name)
            continue
        try:
            # Reload replaces existing records for the matched dataset.
            dataset_mgr.db.execute("DELETE FROM omf_dataset_records WHERE dsn = ?;", (name,))
            dataset_mgr.db.commit()
            count = _load_file(dataset_mgr, name, match, encoding_profile, definition)
        except Exception as exc:
            not_loaded.append({"dataset": name, "reason": str(exc)[:160]})
            continue
        if count <= 0:
            not_loaded.append({"dataset": name, "reason": "encoding or file produced no records"})
            continue
        loaded.append({"dataset": name, "file": str(match), "records": count})
    return {"loaded": loaded, "unmatched": unmatched, "not_loaded": not_loaded}


def _define(dataset_mgr: Any, dsn: str, definition: Any) -> None:
    if dataset_mgr.get_dataset(dsn):
        return
    org = str(getattr(definition, "organization", "") or "KSDS")
    if org == "GDG_BASE":
        dataset_mgr.define_gdg(dsn, int(getattr(definition, "gdg_limit", None) or 5))
        return
    dataset_mgr.define_cluster(
        dsn,
        organization=org,
        lrecl=int(getattr(definition, "lrecl", None) or 80),
        recfm=str(getattr(definition, "record_format", None) or "F"),
        key_offset=int(getattr(definition, "primary_key_offset", None) or 0),
        key_length=int(getattr(definition, "primary_key_length", None) or 0),
    )


def _data_files(air: Any) -> List[Path]:
    found: List[Path] = []
    for info in (getattr(air, "source_files", {}) or {}).values():
        path = Path(getattr(info, "file_path", "") or "")
        if not path.is_file():
            continue
        if path.name.upper() == "LISTCAT.TXT":
            continue
        ext = path.suffix.lower()
        ftype = str(getattr(info, "file_type", "") or "")
        if ext in _DATA_EXTS or ftype == "data":
            found.append(path)
    return found


def _tokens(dsn: str) -> List[str]:
    parts = re.split(r"[.\-_/]", dsn.upper())
    return [part for part in parts if len(part) >= 4 and part not in _GENERIC]


def _encoding_preference(path: Path, encoding_profile: str) -> int:
    mode = (encoding_profile or "ascii").strip().lower()
    parts = {p.lower() for p in path.parts}
    stem = path.stem.lower()
    has_ascii = "ascii" in parts or stem.endswith(".ascii") or ".ascii." in stem
    has_ebcdic = "ebcdic" in parts or stem.endswith(".ebcdic") or ".ebcdic." in stem
    if mode in ("ascii", "latin-1", "latin1", "auto", ""):
        if has_ascii and not has_ebcdic:
            return 1
        if has_ebcdic and not has_ascii:
            return -1
        return 0
    if mode == "ebcdic":
        if has_ebcdic and not has_ascii:
            return 1
        if has_ascii and not has_ebcdic:
            return -1
        return 0
    return 0


def _match_file(dsn: str, files: List[Path], encoding_profile: str = "ascii") -> Optional[Path]:
    tokens = _tokens(dsn)
    if not tokens:
        return None

    stems: List[Tuple[Path, str, set[str]]] = []
    for path in files:
        stem = path.stem.upper()
        stem_parts = {p for p in re.split(r"[.\-_/]", stem) if p}
        stems.append((path, stem, stem_parts))

    # Token frequency across candidate files: common tokens (e.g. app prefix)
    # are less discriminating than dataset-specific tokens.
    df: Dict[str, int] = {t: 0 for t in tokens}
    for _path, stem, stem_parts in stems:
        for t in tokens:
            if t in stem_parts or t == stem or t in stem or stem in t:
                df[t] += 1

    scored: List[Tuple[int, float, int, int, int, str, Path]] = []
    for path, stem, stem_parts in stems:
        matched = [t for t in tokens if t in stem_parts or t == stem or t in stem or stem in t]
        if not matched:
            continue
        exact = [t for t in matched if t in stem_parts or t == stem]
        # Weighted specificity primary, then exact component matches, then raw count/overlap.
        weight = sum(1.0 / max(1, df.get(t, 1)) for t in matched)
        overlap = sum(len(t) for t in matched)
        pref = _encoding_preference(path, encoding_profile)
        scored.append((pref, weight, len(exact), len(matched), overlap, str(path), path))

    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3], -x[4], x[5]))
    best = scored[0]
    if len(scored) > 1:
        second = scored[1]
        # Ambiguous only when candidates are indistinguishable on all evidence.
        if best[:5] == second[:5]:
            return None
    return best[6]


def _load_file(dataset_mgr: Any, dsn: str, path: Path, profile: str, definition: Any) -> int:
    raw = path.read_bytes()
    mode = (profile or "ascii").strip().lower()
    try:
        # 'auto' safely handles mixed ASCII/EBCDIC data files in generic deployments.
        decoded = decode_record(raw, "auto" if mode in ("ascii", "latin-1", "latin1", "") else profile)
    except Exception as exc:
        raise RuntimeError(f"encoding '{profile}' cannot be applied: {exc}") from exc
    lrecl = int(getattr(definition, "lrecl", None) or 80)
    key_len = int(getattr(definition, "primary_key_length", None) or 0)
    key_off = int(getattr(definition, "primary_key_offset", None) or 0)
    records = _split_records(decoded, lrecl)
    if not records and (profile or "").strip().lower() not in ("auto", "ebcdic"):
        # Generic fallback: some datasets ship as EBCDIC while profile is ASCII.
        try:
            decoded = decode_record(raw, "auto")
            records = _split_records(decoded, lrecl)
        except Exception:
            pass
    if not records:
        return 0
    alt_defs = _alt_index_defs(definition)
    count = 0
    for rec in records:
        key = None
        if key_len > 0 and key_off + key_len <= len(rec):
            key = rec[key_off:key_off + key_len].decode("latin-1", errors="replace")
        alt_keys = _extract_alt_keys(rec, alt_defs)
        dataset_mgr.write_record(
            dsn,
            rec,
            primary_key=key,
            alt_key_1=alt_keys[0] if len(alt_keys) > 0 else None,
            alt_key_2=alt_keys[1] if len(alt_keys) > 1 else None,
        )
        count += 1
    return count


def _alt_index_defs(definition: Any) -> List[Dict[str, int]]:
    alt_defs: List[Dict[str, int]] = []
    raw = getattr(definition, "alternate_indexes", None)
    if raw is None and isinstance(definition, dict):
        raw = definition.get("alternate_indexes")
    for aix in (raw or []):
        if isinstance(aix, dict):
            key_off = int(aix.get("key_offset") or 0)
            key_len = int(aix.get("key_length") or 0)
        else:
            key_off = int(getattr(aix, "key_offset", 0) or 0)
            key_len = int(getattr(aix, "key_length", 0) or 0)
        if key_len > 0:
            alt_defs.append({"key_offset": key_off, "key_length": key_len})
    return alt_defs


def _extract_alt_keys(rec: bytes, alt_defs: List[Dict[str, int]]) -> List[str]:
    keys: List[str] = []
    for alt in alt_defs[:2]:
        off = int(alt.get("key_offset") or 0)
        ln = int(alt.get("key_length") or 0)
        if ln > 0 and off + ln <= len(rec):
            keys.append(rec[off:off + ln].decode("latin-1", errors="replace"))
        else:
            keys.append("")
    return keys


def _split_records(data: bytes, lrecl: int) -> List[bytes]:
    if not data:
        return []
    if b"\n" in data:
        lines = [line for line in data.splitlines() if line.strip()]
        return [line.ljust(lrecl, b" ")[:lrecl] for line in lines]
    if lrecl <= 0:
        return []
    chunks = []
    for offset in range(0, len(data), lrecl):
        chunk = data[offset:offset + lrecl]
        if not chunk.strip():
            continue
        chunks.append(chunk.ljust(lrecl, b" ")[:lrecl])
    return chunks
