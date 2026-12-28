"""Deterministic Build & Compiler Engine producing platform-native binaries."""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from omf.config.manager import ConfigManager
from omf.config.schema import OMFConfig
from omf.discovery.bms.parser import BmsParser
from omf.model.air import AIRModel
from omf.preproc.abi import ABI_VERSION
from omf.preproc.engine import PreprocessorEngine
from omf.preproc.gnucobol import select_mechanism
from omf.transform.format import FormatNormalizer, split_source_lines
from omf.transform.sql import SqlTranslator


class BuildEngine:
    """Orchestrates source normalization, translation, copybook staging, and GnuCOBOL compilation."""

    def __init__(
        self,
        air: AIRModel,
        config: Optional[OMFConfig] = None,
        base_dir: Optional[Path] = None,
        mapper: Any = None,
        no_ai: bool = False,
        keep_intermediates: Optional[bool] = None,
    ):
        self.air = air
        self.config = config or OMFConfig()
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(os.getcwd()).resolve()
        self.mapper = mapper
        self.no_ai = no_ai
        self.keep_intermediates = (
            self.config.compiler.keep_intermediates if keep_intermediates is None else keep_intermediates
        )

        self.generated_dir = ConfigManager.resolve_path(self.base_dir, self.config.paths.generated)
        self.build_dir = ConfigManager.resolve_path(self.base_dir, self.config.paths.build)

    def clean(self) -> None:
        """Removes previous build and generated artifacts without touching source or persistent data."""
        for d in (self.generated_dir, self.build_dir):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)

    def build(self) -> Dict[str, Any]:
        """Executes a clean, staged build pipeline for the current application/config."""
        start_time = time.time()

        reports_dir = ConfigManager.resolve_path(self.base_dir, self.config.paths.reports)
        reports_dir.mkdir(parents=True, exist_ok=True)

        parent_gen = self.generated_dir.parent
        parent_build = self.build_dir.parent
        parent_gen.mkdir(parents=True, exist_ok=True)
        parent_build.mkdir(parents=True, exist_ok=True)

        staging_gen = Path(tempfile.mkdtemp(prefix=f"{self.generated_dir.name}.staging.", dir=str(parent_gen)))
        staging_build = Path(tempfile.mkdtemp(prefix=f"{self.build_dir.name}.staging.", dir=str(parent_build)))

        try:
            gen_cpy_dir = staging_gen / "cpy"
            gen_cbl_dir = staging_gen / "cbl"
            gen_cpy_dir.mkdir(parents=True, exist_ok=True)
            gen_cbl_dir.mkdir(parents=True, exist_ok=True)
            (staging_gen / "COMPILER-INTERMEDIATE").write_text(
                "artifact_role=compiler-intermediate\ndisposable=true\n"
                "Copybook staging and symbolic maps are not canonical application sources.\n",
                encoding="utf-8",
            )
            staging_build.mkdir(parents=True, exist_ok=True)

            source_hashes_before = self._snapshot_source_hashes()
            preprocess_choice = select_mechanism(self.config.compiler.preprocess_mode)
            mechanism = str(preprocess_choice.get("mechanism") or "staging")
            mapper = self._mapping_resolver()
            preprocessor = PreprocessorEngine(
                resolver=mapper.resolve if mapper is not None else None,
                dialect=self.config.application.cobol_dialect,
            )

            manifest: Dict[str, Any] = {
                "schema_version": "3.0.0",
                "abi_version": ABI_VERSION,
                "application_id": self.air.application_id,
                "source_root": self.air.source_root,
                "target_os": platform.system().lower() or os.name,
                "compiler": f"{self.config.compiler.engine}-{self.config.compiler.version}",
                "preprocess_mechanism": mechanism,
                "preprocess_requested": preprocess_choice.get("requested"),
                "preprocess_hook_available": bool((preprocess_choice.get("capability") or {}).get("external_hook")),
                "preprocess_detail": ((preprocess_choice.get("capability") or {}).get("detail") or ""),
                "artifact_role": "compiler-intermediate",
                "compiled_programs": {},
                "failed_programs": {},
                "source_hashes": {},
                "intermediates": [],
                "unresolved_constructs": [],
                "hex_literal_rewrites": 0,
                "assign_name_rewrites": 0,
                "sort_register_decls": [],
                "transform_reports": {
                    "sql": [],
                    "cics": [],
                    "dli": [],
                    "mq": [],
                    "other": [],
                },
                "build_timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "generated_dir": str(self.generated_dir),
                "build_dir": str(self.build_dir),
                "reports_dir": str(reports_dir),
                "ai": {
                    "enabled": bool(self.config.ai.enabled) and not self.no_ai,
                    "provider": self.config.ai.provider,
                    "model": self.config.ai.model,
                    "prompt_version": self.config.ai.prompt_version,
                    "cache_mode": self.config.ai.cache_mode,
                    "cache_path": str(ConfigManager.resolve_mapper_cache_path(self.config, self.base_dir)),
                },
            }

            # 1. Stage standard OMF system copybooks
            omf_sys_cpy = Path(__file__).parent.parent / "runtime" / "copybooks"
            if omf_sys_cpy.is_dir():
                for f in omf_sys_cpy.glob("*.cpy"):
                    try:
                        shutil.copy2(f, gen_cpy_dir / f.name)
                    except Exception:
                        pass

            # 2. Stage and normalize application copybooks (expand tabs to spaces)
            #    Also stage copybook-like .data members (e.g. BMS symbolic copybooks stored as *.data)
            #    when they contain COBOL data-description entries.
            def _looks_like_copybook(text: str) -> bool:
                for line in split_source_lines(text or "")[:200]:
                    s = line.strip()
                    if not s:
                        continue
                    if re.match(r"^\d{2}\s+[A-Z0-9\-]+", s, re.IGNORECASE):
                        return True
                    if s.upper().startswith("01 ") or s.upper().startswith("COPY "):
                        return True
                return False

            copybook_refs: Dict[str, List[str]] = {}
            cics_copybooks: set = set()

            for _rel_path, file_info in self.air.source_files.items():
                ftype = getattr(file_info, "file_type", "")
                src_path = Path(file_info.file_path)
                is_data_copybook = False
                if ftype not in ("copybook", "dclgen"):
                    # Generic: some apps store symbolic copybooks as .data/.cpy-like members.
                    if src_path.suffix.lower() in (".data", ".cpy", ".copy", ".cpb", ".cobcopy"):
                        try:
                            raw_probe = src_path.read_text(encoding="latin-1", errors="ignore")
                        except Exception:
                            raw_probe = ""
                        is_data_copybook = _looks_like_copybook(raw_probe)
                    if not is_data_copybook:
                        continue
                try:
                    raw_text = src_path.read_text(encoding="utf-8", errors="backslashreplace")
                    norm_text = FormatNormalizer.normalize_fixed_format(raw_text)
                    from omf.transform.librarian import expand_librarian_includes

                    norm_text, _librarian_members = expand_librarian_includes(norm_text)
                    from omf.transform.literals import hexify_unreadable_literals
                    norm_text, n_hex = hexify_unreadable_literals(norm_text)
                    manifest["hex_literal_rewrites"] = int(manifest.get("hex_literal_rewrites", 0)) + n_hex
                    if not is_data_copybook and ftype not in ("copybook", "dclgen") and not _looks_like_copybook(norm_text):
                        continue

                    cpy_name = src_path.stem.upper()
                    copybook_refs[cpy_name] = self._copy_references(norm_text)
                    from omf.transform.cics import CicsTranslator
                    if CicsTranslator.has_live_exec_cics(norm_text):
                        cics_copybooks.add(cpy_name)

                    if any(token in norm_text.upper() for token in ("EXEC SQL", "EXEC CICS", "EXEC DLI")):
                        # Copybooks are fragments: translate statements only, no program scaffolding.
                        pre_cpy = preprocessor.preprocess(norm_text, source_path=str(src_path), fragment=True)
                        norm_text = pre_cpy.text
                        self._collect_preproc_reports(manifest, pre_cpy.reports)
                        if pre_cpy.unresolved:
                            manifest["unresolved_constructs"].extend(pre_cpy.unresolved)
                    self._stage_copybook_variants(gen_cpy_dir, src_path, norm_text)
                except Exception:
                    continue

            # 3. Generate symbolic map copybooks from BMS definitions.
            #    Do not overwrite a staged application symbolic copybook (e.g. *.data DSECT)
            #    — layouts may differ from OMF-generated overlays (DSATTS +5 vs OMF +3).
            for mset in self.air.mapsets.values():
                try:
                    if getattr(mset, "symbolic_only", False):
                        # Metadata came from the app symbolic itself; already staged above.
                        continue
                    stem = (mset.name or "").upper()
                    already_staged = any(
                        (gen_cpy_dir / f"{stem}{ext}").is_file()
                        for ext in (".cpy", ".CPY", ".data", "")
                    ) or any(gen_cpy_dir.glob(f"{stem}.*"))
                    if already_staged:
                        continue
                    sym_cpy = BmsParser.generate_symbolic_copybook(mset)
                    self._write_copybook_variants(gen_cpy_dir, mset.name, sym_cpy)
                    # A9: some programs COPY the mapset by member/file name, not DFHMSD label.
                    member_name = Path(getattr(mset, "source_file", "") or "").stem.upper()
                    if member_name and member_name != stem:
                        member_exists = any(
                            (gen_cpy_dir / f"{member_name}{ext}").is_file()
                            for ext in (".cpy", ".CPY", ".data", "")
                        ) or any(gen_cpy_dir.glob(f"{member_name}.*"))
                        if not member_exists:
                            self._write_copybook_variants(gen_cpy_dir, member_name, sym_cpy)
                except Exception:
                    continue

            # 4. Compile native C bridge library (staged)
            bridge_lib_path = self._build_native_bridge(staging_build)

            # Re-stage system copybooks last so app copies cannot shadow required runtime copybooks.
            if omf_sys_cpy.is_dir():
                for f in omf_sys_cpy.glob("*.cpy"):
                    try:
                        shutil.copy2(f, gen_cpy_dir / f.name)
                    except Exception:
                        pass

            # 5. Preprocess original sources into disposable compiler intermediates and compile.
            #    Intermediates are never written under the application source root and are not
            #    canonical replacements for app sources. .omf/generated/cbl is not produced.
            intermediate_root = staging_build / "intermediates"
            intermediate_cbl = intermediate_root / "cbl"
            intermediate_cbl.mkdir(parents=True, exist_ok=True)
            (intermediate_root / "COMPILER-INTERMEDIATE").write_text(
                "disposable compiler intermediate\nartifact_role=compiler-intermediate\nnot a canonical application source\n",
                encoding="utf-8",
            )
            if gen_cbl_dir.exists():
                shutil.rmtree(gen_cbl_dir, ignore_errors=True)

            # Mirror copybooks next to intermediates for COBOL compilers that resolve COPY locally.
            try:
                for _cpy in Path(gen_cpy_dir).glob('*'):
                    if _cpy.is_file():
                        dst = intermediate_cbl / _cpy.name
                        if not dst.exists():
                            shutil.copy2(_cpy, dst)
            except Exception:
                pass

            total_programs = len(self.air.programs)
            for idx, (prog_id, prog) in enumerate(self.air.programs.items(), start=1):
                print(f"[{idx}/{total_programs}] compiling {prog_id}...", flush=True)
                src_path = Path(getattr(prog, "source_file", ""))
                try:
                    raw_code = src_path.read_text(encoding="latin-1")
                except Exception as e:
                    manifest["failed_programs"][prog_id] = f"Error reading source: {e}"
                    continue

                original_hash = hashlib.sha256(raw_code.encode("latin-1", errors="replace")).hexdigest()
                code = FormatNormalizer.normalize_fixed_format(raw_code)
                from omf.transform.librarian import expand_librarian_includes

                code, librarian_members = expand_librarian_includes(code)
                from omf.transform.literals import hexify_unreadable_literals
                code, n_hex = hexify_unreadable_literals(code)
                manifest["hex_literal_rewrites"] = int(manifest.get("hex_literal_rewrites", 0)) + n_hex
                from omf.transform.dialect import keep_first_assignment_name, declare_sort_special_registers
                code, n_assign = keep_first_assignment_name(code)
                manifest["assign_name_rewrites"] = int(manifest.get("assign_name_rewrites", 0)) + n_assign
                code, sort_decls = declare_sort_special_registers(code)
                if sort_decls:
                    manifest.setdefault("sort_register_decls", [])
                    for sd in sort_decls:
                        if sd not in manifest["sort_register_decls"]:
                            manifest["sort_register_decls"].append(sd)
                code = self._apply_generic_compat_fixes(code)

                # A3: key by load-module/member name. If source PROGRAM-ID differs,
                # rewrite outer PROGRAM-ID in staged intermediate so GnuCOBOL entry
                # matches the invoked member name. Never edit app source.
                source_program_id = (getattr(prog, "program_id", "") or prog_id).upper()
                entry_rewrite = "not-needed"
                if source_program_id != prog_id.upper():
                    if not self._is_valid_cobol_program_name(prog_id):
                        manifest["failed_programs"][prog_id] = (
                            f"Member name '{prog_id}' is not a valid COBOL module name; "
                            f"cannot safely map PROGRAM-ID {source_program_id} to load-module name"
                        )
                        continue
                    code, done = self._set_outer_program_entry(code, source_program_id, prog_id.upper())
                    entry_rewrite = "applied" if done else "not-applied"

                from omf.transform.cics import CicsTranslator
                refs = self._copy_references(code)
                program_uses_cics = CicsTranslator.has_live_exec_cics(code) or any(
                    self._includes_cics_copybook(r, copybook_refs, cics_copybooks) for r in refs
                )
                pre = preprocessor.preprocess(
                    code,
                    source_path=str(src_path),
                    program_uses_cics=program_uses_cics,
                )
                code = pre.text
                code = self._inline_system_copybooks(code, gen_cpy_dir)
                self._collect_preproc_reports(manifest, pre.reports)
                if pre.unresolved:
                    manifest["unresolved_constructs"].extend(pre.unresolved)

                dest_cbl = intermediate_cbl / f"{prog_id}.cbl"
                dest_cbl.write_text(code, encoding="latin-1")
                intermediate_hash = hashlib.sha256(code.encode("latin-1", errors="replace")).hexdigest()
                provenance = {
                    "program_id": prog_id,
                    "source_program_id": source_program_id,
                    "entry_name_rewrite": entry_rewrite,
                    "artifact_role": "compiler-intermediate",
                    "disposable": True,
                    "original_path": str(src_path),
                    "original_hash": original_hash,
                    "intermediate_hash": intermediate_hash,
                    "rule_ids": list(pre.rule_ids),
                    "abi_version": ABI_VERSION,
                    "preprocess_mechanism": mechanism,
                    "mapping_sources": sorted({str(r.get("mapping_source")) for r in pre.reports if r.get("mapping_source")}),
                    "librarian_includes": librarian_members,
                }
                manifest["intermediates"].append(provenance)
                manifest["source_hashes"][str(src_path)] = original_hash

                if entry_rewrite == "not-applied":
                    manifest["failed_programs"][prog_id] = (
                        f"PROGRAM-ID {source_program_id} could not be set to load-module name "
                        f"{prog_id} in staged intermediate (PROGRAM-ID paragraph not recognised)"
                    )
                    continue

                success, err_msg = self._compile_cobol_program(
                    prog_id, dest_cbl, prog, bridge_lib_path, code, gen_cpy_dir, staging_build
                )
                if success:
                    manifest["compiled_programs"][prog_id] = {
                        "source_program_id": source_program_id,
                        "output_binary": str(self.build_dir / prog_id),
                        "staged_output": str(staging_build / prog_id),
                        "source_hash": original_hash,
                        "intermediate_hash": intermediate_hash,
                        "artifact_role": "compiler-intermediate",
                        "rule_ids": list(pre.rule_ids),
                        "abi_version": ABI_VERSION,
                    }
                else:
                    manifest["failed_programs"][prog_id] = err_msg

            if not self.keep_intermediates:
                for leftover in intermediate_cbl.glob("*.cbl"):
                    try:
                        leftover.unlink()
                    except Exception:
                        pass

            # SQL compatibility report (M1): always emit when SQL detected or translation report exists
            sql_items = manifest["transform_reports"].get("sql", [])
            if sql_items or self._air_has_sql():
                self._write_sql_reports(sql_items, reports_dir, manifest)

                # Fail build by default for unsupported SQL in required/reachable flows unless diagnostic mode
                unsupported = [i for i in sql_items if (i.get("status") == "unsupported")]
                if unsupported and not getattr(self.config.services.db2, "diagnostic_mode", False):
                    manifest["sql_build_blocked"] = True
                    manifest["sql_unsupported_count"] = len(unsupported)

            if manifest["unresolved_constructs"]:
                ai_requested = bool(self.config.ai.enabled) and not self.no_ai
                manifest["ai_requested_for_unresolved"] = ai_requested
                manifest["mapping_blocked"] = True
                if ai_requested:
                    manifest["mapping_blocked_reason"] = (
                        "Unresolved constructs have no deterministic rule and no validated cache/AI mapping. "
                        "AI-assisted mapping was requested but could not resolve them. "
                        "Configure [ai] credentials/provider, or run `omf doctor`."
                    )
                else:
                    manifest["mapping_blocked_reason"] = (
                        "Unresolved constructs have no deterministic rule. "
                        "AI-assisted mapping is disabled; these constructs are unsupported/mapping gaps "
                        "and must be reported explicitly (no fabricated success)."
                    )

            not_run = []
            for bucket in manifest.get("transform_reports", {}).values():
                for item in bucket or []:
                    if item.get("status") in ("not-run", "unsupported"):
                        not_run.append(item)
            manifest["not_run_constructs"] = not_run

            source_hashes_after = self._snapshot_source_hashes()
            manifest["source_immutability"] = "passed" if source_hashes_after == source_hashes_before else "failed"
            if manifest["source_immutability"] != "passed":
                before_keys = set(source_hashes_before)
                after_keys = set(source_hashes_after)
                changed = sorted(
                    [p for p in (before_keys & after_keys) if source_hashes_before.get(p) != source_hashes_after.get(p)]
                )
                added = sorted(after_keys - before_keys)
                removed = sorted(before_keys - after_keys)
                manifest["source_mutations"] = {
                    "changed": changed,
                    "added": added,
                    "removed": removed,
                }

            self._write_compatibility_report(manifest, reports_dir)
            self._write_keymap_report(reports_dir)

            manifest["duration_seconds"] = round(time.time() - start_time, 2)

            if manifest["source_immutability"] != "passed":
                muts = manifest.get("source_mutations") or {}
                changed = (muts.get("changed") or [])[:10]
                added = (muts.get("added") or [])[:10]
                removed = (muts.get("removed") or [])[:10]
                details = []
                if changed: details.append("changed=" + ", ".join(changed))
                if added: details.append("added=" + ", ".join(added))
                if removed: details.append("removed=" + ", ".join(removed))
                suffix = (" (" + "; ".join(details) + ")") if details else ""
                raise RuntimeError("Application source hashes changed during build; refusing to publish artifacts." + suffix)

            # Activate staged outputs only after successful generation/compilation/reporting completes
            self._activate_staged_dirs(staging_gen, staging_build)

            manifest_file = self.build_dir / "build-manifest.json"
            manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            return manifest
        except Exception:
            # On failure, discard staged outputs to avoid partial active build replacement
            shutil.rmtree(staging_gen, ignore_errors=True)
            shutil.rmtree(staging_build, ignore_errors=True)
            raise

    def _translate_sql(self, code: str, source_file: str) -> Tuple[str, List[Dict[str, Any]]]:
        try:
            # New translator API returns (translated_code, report_items)
            translated = SqlTranslator.translate(code, source_file=source_file)
            if isinstance(translated, tuple) and len(translated) == 2:
                return translated[0], list(translated[1] or [])
            # Backward-compatible API
            return str(translated), []
        except TypeError:
            return SqlTranslator.translate(code), []
        except Exception:
            return code, []

    def _write_sql_reports(self, items: List[Dict[str, Any]], reports_dir: Path, manifest: Dict[str, Any]) -> None:
        json_path = reports_dir / "sql-compatibility.json"
        md_path = reports_dir / "sql-compatibility.md"
        payload = {
            "application_id": self.air.application_id,
            "generated_at": manifest.get("build_timestamp"),
            "items": items,
            "unsupported_count": len([i for i in items if i.get("status") == "unsupported"]),
        }
        try:
            json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass
        try:
            lines = ["# SQL Compatibility Report", "", f"- Application: `{self.air.application_id}`", f"- Unsupported: {payload['unsupported_count']}", ""]
            if items:
                lines.extend(["| Status | File | Line | Statement | Reason |", "|---|---|---:|---|---|"])
                for i in items:
                    stmt = str(i.get("statement", "")).replace("|", "\\|").replace("\n", " ")
                    reason = str(i.get("reason", "")).replace("|", "\\|")
                    lines.append(
                        f"| {i.get('status','')} | `{i.get('file','')}` | {i.get('line','')} | {stmt} | {reason} |"
                    )
            else:
                lines.append("No SQL statements detected.")
            md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass

    def _air_has_sql(self) -> bool:
        try:
            return any(getattr(p, "is_sql", False) or getattr(p, "sql_statements", None) for p in self.air.programs.values())
        except Exception:
            return False

    def _mapping_resolver(self):
        if self.mapper is not None:
            return self.mapper
        if self.no_ai or not self.config.ai.enabled:
            return None
        try:
            from omf.ai.mapper import KeywordMapper

            return KeywordMapper(self.config, base_dir=self.base_dir)
        except Exception:
            return None

    def _snapshot_source_hashes(self) -> Dict[str, str]:
        root = Path(self.air.source_root)
        if not root.is_absolute():
            root = (self.base_dir / root).resolve()
        exclude = set(self.config.application.exclude_directories or [])
        exclude.update({".git", ".omf", ".venv"})
        hashes: Dict[str, str] = {}
        if not root.exists():
            return hashes
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in exclude]
            for name in filenames:
                # Ignore OS/editor metadata files that can change during a build (B3).
                if (
                    name in (".DS_Store", "Thumbs.db")
                    or name.startswith("._")
                    or name.startswith(".#")
                    or name.endswith("~")
                    or name.endswith(".swp")
                    or name.endswith(".swo")
                    or name.endswith(".tmp")
                ):
                    continue
                path = Path(dirpath) / name
                try:
                    hashes[str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
                except Exception:
                    continue
        return hashes

    @staticmethod
    def _copy_references(text: str) -> List[str]:
        refs: List[str] = []
        for raw in split_source_lines(text or ""):
            line = raw
            if len(line) > 6 and line[6] in ("*", "/"):
                continue
            code = line[6:72] if len(line) > 6 else line
            for m in re.finditer(r"\bCOPY\s+([A-Z0-9_$#@.-]+)", code, re.IGNORECASE):
                name = m.group(1).upper().rstrip(".")
                if name and name not in refs:
                    refs.append(name)
        return refs

    @staticmethod
    def _includes_cics_copybook(start_name: str, refs: Dict[str, List[str]], cics_copybooks: set) -> bool:
        seen = set()
        stack = [start_name.upper()]
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            for child in refs.get(name, []):
                cu = child.upper()
                if cu in cics_copybooks:
                    return True
                if cu not in seen:
                    stack.append(cu)
        return False

    def _collect_preproc_reports(self, manifest: Dict[str, Any], reports: List[Dict[str, Any]]) -> None:
        for item in reports or []:
            kind = str(item.get("construct_kind") or "").upper()
            bucket = {"CICS": "cics", "SQL": "sql", "DLI": "dli", "MQ": "mq"}.get(kind, "other")
            manifest["transform_reports"].setdefault(bucket, []).append(item)

    def _write_compatibility_report(self, manifest: Dict[str, Any], reports_dir: Path) -> None:
        items: List[Dict[str, Any]] = []
        for bucket in manifest.get("transform_reports", {}).values():
            items.extend(bucket or [])
        payload = {
            "application_id": self.air.application_id,
            "abi_version": ABI_VERSION,
            "generated_at": manifest.get("build_timestamp"),
            "preprocess_mechanism": manifest.get("preprocess_mechanism"),
            "items": items,
            "unresolved": manifest.get("unresolved_constructs") or [],
            "unsupported_count": len([i for i in items if i.get("status") == "unsupported"]),
        }
        try:
            (reports_dir / "compatibility-report.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass
        try:
            lines = [
                "# Compatibility Report",
                "",
                f"- Application: `{self.air.application_id}`",
                f"- ABI: `{ABI_VERSION}`",
                f"- Preprocess: `{manifest.get('preprocess_mechanism')}`",
                f"- Unsupported: {payload['unsupported_count']}",
                f"- Unresolved: {len(payload['unresolved'])}",
                "",
            ]
            if items:
                lines.extend(["| Status | Kind | Source | Statement | Reason |", "|---|---|---|---|---|"])
                for item in items:
                    stmt = str(item.get("statement", "")).replace("|", "\\|").replace("\n", " ")
                    reason = str(item.get("reason", "")).replace("|", "\\|")
                    lines.append(
                        f"| {item.get('status','')} | {item.get('construct_kind','')} | {item.get('mapping_source','')} | {stmt} | {reason} |"
                    )
            else:
                lines.append("No mapped constructs recorded.")
            (reports_dir / "compatibility-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass

    def _write_keymap_report(self, reports_dir: Path) -> None:
        try:
            from omf.runtime.terminal.keymap import legend

            keymap = self.config.terminal.keymap
            payload = {
                "profile": self.config.terminal.keymap_profile,
                "show_keymap_bar": self.config.terminal.show_keymap_bar,
                "keymap": keymap,
                "legend": legend(keymap, profile=self.config.terminal.keymap_profile),
            }
            (reports_dir / "keymap-report.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _file_sha256_from_air(self, abs_path: str) -> str:
        try:
            p = Path(abs_path).resolve()
            for finfo in self.air.source_files.values():
                if Path(getattr(finfo, "file_path", "")).resolve() == p:
                    return getattr(finfo, "content_hash_sha256", "") or ""
        except Exception:
            pass
        return ""

    def _write_copybook_variants(self, gen_cpy_dir: Path, name: str, content: str) -> None:
        stem = Path(name).stem
        variants = {
            name,
            f"{stem}.cpy",
            f"{stem}.CPY",
            stem,
            stem.upper(),
            f"{stem.upper()}.cpy",
            f"{stem.upper()}.CPY",
        }
        for v in variants:
            try:
                (gen_cpy_dir / v).write_text(content, encoding="latin-1")
            except Exception:
                continue

    def _stage_copybook_variants(self, gen_cpy_dir: Path, src_path: Path, content: str) -> None:
        try:
            (gen_cpy_dir / src_path.name).write_text(content, encoding="latin-1")
        except Exception:
            pass
        self._write_copybook_variants(gen_cpy_dir, src_path.name, content)

    @staticmethod
    def _fix_using_redefines(code: str) -> str:
        """GnuCOBOL rejects PROCEDURE DIVISION USING item that REDEFINES another 01.
        IBM COBOL allows it. If a USING name is an 01-level REDEFINES in LINKAGE,
        rewrite USING to the redefined base item (deterministic, same storage).
        """
        if "REDEFINES" not in (code or "").upper() or "USING" not in (code or "").upper():
            return code
        lines = split_source_lines(code)
        def is_comment(line: str) -> bool:
            return len(line) >= 7 and line[6] in "*/"
        def area(line: str) -> str:
            return line[7:72] if len(line) > 7 else line
        # collect 01-level REDEFINES in linkage
        redefines = {}
        in_linkage = False
        for line in lines:
            if is_comment(line): continue
            a = area(line)
            u = a.upper()
            if re.search(r"\bLINKAGE\s+SECTION\b", u):
                in_linkage = True; continue
            if re.search(r"\bPROCEDURE\s+DIVISION\b", u):
                in_linkage = False
            if not in_linkage: continue
            m = re.match(r"\s*01\s+([A-Z0-9-]+)\s+REDEFINES\s+([A-Z0-9-]+)\b", a, re.IGNORECASE)
            if m:
                redefines[m.group(1).upper()] = m.group(2).upper()
        if not redefines:
            return code
        changed = False
        for idx, line in enumerate(lines):
            if is_comment(line): continue
            a = area(line)
            if not re.search(r"\bPROCEDURE\s+DIVISION\b", a, re.IGNORECASE) or "USING" not in a.upper():
                continue
            # replace USING names that are redefines
            def repl(m):
                name = m.group(0).upper()
                if name in redefines:
                    nonlocal_changed = True
                    return redefines[name]
                return m.group(0)
            # simple token replacement in USING clause
            new_a = a
            for nm, base in redefines.items():
                new_a = re.sub(rf"\b{re.escape(nm)}\b", base, new_a, flags=re.IGNORECASE)
            if new_a != a:
                lines[idx] = line[:7] + new_a + line[7+len(a):] if len(line) > 7 else new_a
                changed = True
        if not changed:
            return code
        return "\n".join(lines) + ("\n" if (code or "").endswith("\n") else "")

    def _apply_generic_compat_fixes(self, code: str) -> str:
        """Deterministic source-normalization fixes that preserve semantics.

        - Strip leading compiler-control cards (CBL/PROCESS) that GnuCOBOL rejects.
        - Accept OS/VS COBOL VALUE ARE noise word (blank ARE, keep columns).
        - Add missing period after PROGRAM-ID. <name> when a division follows.
        - Relocate RECORD KEY names that are only defined by a WORKING-STORAGE COPY
          into the FD record layout (compiler-scoping fix; no key-length guessing).
        """
        fixed = self._strip_leading_control_cards(code)
        fixed = self._fix_value_are(fixed)
        fixed = self._fix_integer_division(fixed)
        fixed = self._fix_missing_program_id_period(fixed)
        fixed = self._fix_indexed_record_key_scope(fixed)
        fixed = self._fix_using_redefines(fixed)
        return fixed

    def _inline_system_copybooks(self, code: str, cpy_dir: Path) -> str:
        """Inline OMF system/runtime copybooks to avoid empty COPY expansion issues."""
        names = {
            "DFHAID","DFHBMSCA","DFHEIBLK","DFHATTR","SQLCA","SQLDA",
            "CMQV","CMQMDV","CMQMD2V","CMQODV","CMQPMOV","CMQGMOV",
            "CMQTML","CMQTMV","CMQTMC2V",
        }
        lines = split_source_lines(code or "")
        out = []
        changed = False
        i = 0
        while i < len(lines):
            line = lines[i]
            m = re.match(r"^(\s*)COPY\s+([A-Z0-9\-]+)\s*\.\s*$", line, re.IGNORECASE)
            if m:
                name = m.group(2).upper()
                if name in names:
                    content = self._read_system_copybook(name, cpy_dir)
                    if content is not None:
                        out.append(f"      *COPY {name}.")
                        for cl in split_source_lines(content):
                            out.append(cl)
                        out.append(f"      *END {name}.")
                        changed = True
                        i += 1
                        continue
                out.append(line); i += 1; continue

            # Repair empty GnuCOBOL-style expansion: *COPY NAME. / *END NAME. with no content.
            m2 = re.match(r"^\s*\*COPY\s+([A-Z0-9\-]+)\.\s*$", line, re.IGNORECASE)
            if m2:
                name = m2.group(1).upper()
                if True:
                    j = i + 1
                    has_content = False
                    end_idx = None
                    while j < len(lines):
                        if re.match(rf"^\s*\*END\s+{re.escape(name)}\.\s*$", lines[j], re.IGNORECASE):
                            end_idx = j
                            break
                        if lines[j].strip():
                            has_content = True
                        j += 1
                    if end_idx is not None and not has_content:
                        content = self._read_system_copybook(name, cpy_dir)
                        if content is not None:
                            out.append(f"      *COPY {name}.")
                            for cl in split_source_lines(content):
                                out.append(cl)
                            out.append(f"      *END {name}.")
                            changed = True
                            i = end_idx + 1
                            continue
            out.append(line)
            i += 1
        return "\n".join(out) + ("\n" if (code or "").endswith("\n") else "") if changed else code

    def _read_system_copybook(self, name: str, cpy_dir: Path):
        for cand in (cpy_dir / f"{name}.cpy", cpy_dir / f"{name}.CPY", cpy_dir / name):
            if cand.is_file():
                try:
                    txt = cand.read_text(encoding="latin-1")
                    if txt.strip():
                        return txt
                except Exception:
                    pass
        sysdir = Path(__file__).parent.parent / "runtime" / "copybooks"
        for cand in (sysdir / f"{name}.cpy", sysdir / f"{name}.CPY"):
            if cand.is_file():
                try:
                    txt = cand.read_text(encoding="latin-1")
                    if txt.strip():
                        return txt
                except Exception:
                    pass
        return None

    @staticmethod
    def _strip_leading_control_cards(code: str) -> str:
        lines = split_source_lines(code or "")
        i = 0
        changed = False
        # Only strip at file start / before IDENTIFICATION/ID/PROGRAM-ID.
        while i < len(lines):
            raw = lines[i]
            stripped = raw.strip()
            if not stripped:
                i += 1
                continue
            upper = stripped.upper()
            # fixed-format: may have sequence area, but we already normalized to <=72.
            # handle both free and fixed-form.
            token = upper.lstrip()
            if token.startswith("CBL ") or token == "CBL" or token.startswith("PROCESS "):
                # Keep line count stable by commenting it out.
                if len(raw) >= 7:
                    lines[i] = raw[:6] + "*" + raw[7:] if len(raw) > 7 else raw[:6] + "*"
                else:
                    lines[i] = "* " + raw
                changed = True
                i += 1
                continue
            # also handle sequence-numbered fixed format where CBL appears in area A/B
            m = re.match(r"^(\s{0,6}|\d{6})\s*(CBL\b|PROCESS\b)", raw, re.IGNORECASE)
            if m:
                if len(raw) >= 7:
                    lines[i] = raw[:6] + "*" + raw[7:]
                else:
                    lines[i] = "* " + raw
                changed = True
                i += 1
                continue
            break
        return "\n".join(lines) + ("\n" if (code or "").endswith("\n") else "") if changed else code

    @staticmethod
    def _is_valid_cobol_program_name(name: str) -> bool:
        # Conservative: COBOL user-defined word / module name safe for PROGRAM-ID and file naming.
        return bool(re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,29}", (name or "").upper()))

    @staticmethod
    def _set_outer_program_entry(code: str, old_name: str, new_name: str) -> Tuple[str, bool]:
        """Rename outermost PROGRAM-ID (and its END PROGRAM) in a staged intermediate.

        On z/OS a program is invoked by its load-module name (member name), not by
        PROGRAM-ID. GnuCOBOL derives module entry from PROGRAM-ID, so staged copy
        uses member name when different. Only the first live PROGRAM-ID is changed.
        """
        def split_source_lines(text: str) -> List[str]:
            if text == "":
                return []
            parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if parts and parts[-1] == "" and text.endswith(("\n", "\r")):
                parts = parts[:-1]
            return parts

        lines = split_source_lines(code or "")
        pid_re = re.compile(
            r"(\bPROGRAM-ID\s*\.?\s*)(['\"]?)" + re.escape(old_name) + r"(['\"]?)(?![A-Z0-9\-])",
            re.IGNORECASE,
        )
        end_re = re.compile(
            r"(\bEND\s+PROGRAM\s+)(['\"]?)" + re.escape(old_name) + r"(['\"]?)(?![A-Z0-9\-])",
            re.IGNORECASE,
        )

        def _live(line: str) -> bool:
            return not (len(line) >= 7 and line[6] in "*/")

        def _fit(line: str) -> str:
            # Keep text within col 72 when name grows (fixed format).
            if len(line) <= 72:
                return line
            fitted = (line[:7] + re.sub(r" {2,}", " ", line[7:])).rstrip()
            return fitted[:72]

        applied = False
        for idx, line in enumerate(lines):
            if not _live(line) or "PROGRAM-ID" not in line.upper():
                continue
            new_line, n = pid_re.subn(lambda m: m.group(1) + m.group(2) + new_name + m.group(3), line, count=1)
            if n:
                lines[idx] = _fit(new_line)
                applied = True
            break  # only outermost PROGRAM-ID

        if not applied:
            return code, False

        for idx, line in enumerate(lines):
            if _live(line) and end_re.search(line):
                lines[idx] = _fit(end_re.sub(lambda m: m.group(1) + m.group(2) + new_name + m.group(3), line))

        result = "\n".join(lines)
        if (code or "").endswith("\n"):
            result += "\n"
        return result, True

    @staticmethod
    def _fix_integer_division(code: str) -> str:
        """Give all-integer COMPUTE divisions IBM COBOL's truncating semantics.

        Guarded: only when every identifier in the statement is declared as integer PIC
        in this source, and the statement has no functions, exponents, decimal literals,
        quotes, or subscripts.
        """
        if "/" not in (code or "") or not re.search(r"(?i)\bCOMPUTE\b", code):
            return code
        lines = split_source_lines(code)

        def is_comment(line: str) -> bool:
            return len(line) >= 7 and line[6] in "*/"

        def area(line: str) -> str:
            return line[7:72] if len(line) > 7 else ""

        proc_at = next(
            (i for i, l in enumerate(lines)
             if not is_comment(l) and re.search(r"(?i)\bPROCEDURE\s+DIVISION\b", area(l))),
            None,
        )
        if proc_at is None:
            return code

        integer: Dict[str, bool] = {}
        decl = re.compile(r"^\s*(\d{1,2})\s+([A-Z0-9][A-Z0-9-]*)\b(.*)$", re.I)
        pic_re = re.compile(r"\bPIC(?:TURE)?\s+(?:IS\s+)?(\S+)", re.I)
        data = [area(l) for l in lines[:proc_at] if not is_comment(l)]
        for i, text in enumerate(data):
            m = decl.match(text)
            if not m or m.group(2).upper() == "FILLER":
                continue
            body = m.group(3)
            j = i + 1
            while "." not in body.rstrip()[-1:] and j < len(data) and not decl.match(data[j]):
                body += " " + data[j]
                j += 1
            pic = pic_re.search(body)
            ok = False
            if pic and not re.search(r"(?i)\bCOMP(?:UTATIONAL)?-[12]\b", body):
                ok = bool(re.fullmatch(r"S?(?:9(?:\(\d+\))?)+", pic.group(1).rstrip(".").upper()))
            name = m.group(2).upper()
            integer[name] = integer.get(name, True) and ok

        stop_words = {
            "MOVE", "IF", "ELSE", "END-IF", "PERFORM", "COMPUTE", "ADD", "SUBTRACT",
            "MULTIPLY", "DIVIDE", "GO", "DISPLAY", "EXEC", "CALL", "SET", "INITIALIZE",
            "EVALUATE", "WHEN", "END-EVALUATE", "END-COMPUTE", "STRING", "UNSTRING",
            "READ", "WRITE", "REWRITE", "DELETE", "OPEN", "CLOSE", "CONTINUE", "EXIT",
            "STOP", "GOBACK", "ACCEPT", "INSPECT", "SEARCH", "NEXT", "NOT", "ON",
        }
        keywords = {"COMPUTE", "ROUNDED", "ON", "SIZE", "ERROR", "NOT", "END-COMPUTE", "EQUAL"}
        operand = r"(?:[A-Z][A-Z0-9-]*[A-Z0-9]|[A-Z]|\d+)"
        div = re.compile(r"(=\s*|\(\s*|\s[+-]\s+)(" + operand + r")(\s*/\s*)(" + operand + r")(?!\s*[(*])", re.I)

        changed = False
        i = proc_at + 1
        while i < len(lines):
            if is_comment(lines[i]) or not re.search(r"(?i)\bCOMPUTE\b", area(lines[i])):
                i += 1
                continue
            start = i
            text = area(lines[i])
            text = text[re.search(r"(?i)\bCOMPUTE\b", text).start():]
            end = i
            while not text.rstrip().endswith(".") and end + 1 < len(lines):
                nxt = area(lines[end + 1])
                if is_comment(lines[end + 1]):
                    end += 1
                    continue
                first = (nxt.split() or [""])[0].upper()
                if first in stop_words:
                    break
                text += " " + nxt
                end += 1
            i = end + 1
            if "/" not in text or "'" in text or '"' in text or "**" in text:
                continue
            if re.search(r"(?i)\bFUNCTION\b", text) or re.search(r"\d[.,]\d", text):
                continue
            idents = [w.upper() for w in re.findall(r"(?i)\b[A-Z][A-Z0-9-]*\b", text)]
            if any(w not in keywords and not integer.get(w, False) for w in idents):
                continue
            if re.search(r"(?i)[A-Z0-9]\(", text):
                continue
            for k in range(start, end + 1):
                if is_comment(lines[k]):
                    continue
                a = area(lines[k])

                def wrap(m: "re.Match[str]") -> str:
                    rest = m.string[m.end():].strip()
                    if m.group(1).startswith("=") and (not rest or rest.startswith(".") or rest.split()[0].upper() in keywords):
                        return m.group(0)
                    return f"{m.group(1)}FUNCTION INTEGER-PART({m.group(2)}{m.group(3)}{m.group(4)})"

                new_a = div.sub(wrap, a)
                if new_a == a:
                    continue
                head = lines[k][:7]
                if len(new_a.rstrip()) <= 65:
                    lines[k] = head + new_a.rstrip()
                else:
                    parts, cur = [], new_a.rstrip()
                    while len(cur) > 65:
                        cut = cur.rfind(" ", 0, 65)
                        if cut <= 4:
                            break
                        parts.append(cur[:cut])
                        cur = "    " + cur[cut:].lstrip()
                    parts.append(cur)
                    lines[k] = "\n".join(head + p if n == 0 else "       " + p for n, p in enumerate(parts))
                changed = True
        if not changed:
            return code
        return "\n".join(lines) + ("\n" if (code or "").endswith("\n") else "")

    @staticmethod
    def _fix_missing_program_id_period(code: str) -> str:
        # Add trailing period to PROGRAM-ID paragraph when missing and a division/header follows.
        pat = re.compile(
            r"(?im)^(\s*PROGRAM-ID\.\s+[A-Z0-9\-]+)(\s*)$"
        )
        lines = split_source_lines(code or "")
        changed = False
        for idx, line in enumerate(lines):
            m = pat.match(line)
            if not m:
                continue
            # Only if next meaningful line starts a division/section/paragraph header.
            j = idx + 1
            next_meaningful = ""
            while j < len(lines):
                cand = lines[j].strip()
                if cand and not (len(lines[j]) >= 7 and lines[j][6] == "*"):
                    next_meaningful = cand.upper()
                    break
                j += 1
            if re.match(r"(ENVIRONMENT|DATA|PROCEDURE|WORKING-STORAGE|LOCAL-STORAGE|LINKAGE|FILE|INPUT-OUTPUT|CONFIGURATION|ID\s+DIVISION|IDENTIFICATION)\b", next_meaningful):
                lines[idx] = m.group(1) + "." + m.group(2).rstrip()
                changed = True
                break
        if not changed:
            return code
        return "\n".join(lines) + ("\n" if (code or "").endswith("\n") else "")


    def _stage_data_copybook_members(self, gen_cpy_dir: Path) -> None:
        """Stage copybook-like .data members generically (no app-specific names)."""
        pass


    @staticmethod
    def _fix_value_are(code: str) -> str:
        """Blank the noise word in `VALUE ARE ...` (OS/VS COBOL form).

        IBM accepts `VALUE ARE` as a synonym for `VALUES ARE`; GnuCOBOL rejects it.
        ARE is an optional noise word, so replacing it with spaces keeps meaning and
        column positions (fixed format). Comment lines are left alone.
        """
        if not re.search(r"(?i)\bARE\b", code or ""):
            return code

        lines = split_source_lines(code)
        changed = False
        prev_value_eol = False
        value_are_same = re.compile(r"(?i)(\bVALUE\s+)ARE\b")
        value_at_eol = re.compile(r"(?i)\bVALUE\s*$")
        are_at_bol = re.compile(r"(?i)^(\s*)ARE\b")
        for idx, line in enumerate(lines):
            if len(line) >= 7 and line[6] in "*/":
                continue
            if not line.strip():
                prev_value_eol = False
                continue
            area = line[7:] if len(line) > 7 else ""
            head = line[:7] if len(line) > 7 else line
            if len(line) <= 7:
                prev_value_eol = False
                continue
            new_area = value_are_same.sub(lambda m: m.group(1) + "   ", area)
            if prev_value_eol:
                new_area = are_at_bol.sub(lambda m: m.group(1) + "   ", new_area)
            if new_area != area:
                lines[idx] = head + new_area
                changed = True
            prev_value_eol = bool(value_at_eol.search(new_area))
        if not changed:
            return code
        return "\n".join(lines) + ("\n" if (code or "").endswith(("\n", "\r")) else "")
    def _fix_indexed_record_key_scope(self, code: str) -> str:
        """Fix RECORD KEY names declared via WORKING-STORAGE COPY but referenced in FILE-CONTROL.

        GnuCOBOL requires the record key name to be in the FD record's scope. Some
        sources declare the record layout in WORKING-STORAGE and use a bare 01 in FD.
        Only rewrites when field offset/PIC can be determined deterministically from
        a discovered copybook.
        """
        try:
            upper = (code or "").upper()
            if "RECORD KEY IS" not in upper or "FILE SECTION" not in upper:
                return code
            key_names = []
            for m in re.finditer(r"\bRECORD\s+KEY\s+IS\s+([A-Z0-9\-]+)", code, re.IGNORECASE):
                name = m.group(1).upper()
                if name not in key_names:
                    key_names.append(name)
            if not key_names:
                return code
            fs = re.search(r"(?im)^\s*FILE\s+SECTION\s*\.", code)
            ws = re.search(r"(?im)^\s*WORKING-STORAGE\s+SECTION\s*\.", code)
            if not fs or not ws or ws.start() <= fs.start():
                return code
            file_section = code[fs.start():ws.start()]
            working = code[ws.start():]
            missing = [n for n in key_names if not re.search(rf"(?im)^\s*\d{{2}}\s+{re.escape(n)}\b", file_section)]
            if not missing:
                return code

            copy_names = re.findall(r"(?im)^\s*COPY\s+([A-Z0-9\-]+)\s*\.", working)
            copy_dirs = []
            try:
                copy_dirs = [Path(p) for p in self._discover_copybook_dirs(self.generated_dir / "cpy")]
            except Exception:
                copy_dirs = []
            for _, finfo in (self.air.source_files or {}).items():
                try:
                    if getattr(finfo, "file_type", "") in ("copybook", "dclgen"):
                        copy_dirs.append(Path(getattr(finfo, "file_path", "")).resolve().parent)
                except Exception:
                    pass
            seen_dirs = set(); uniq_dirs = []
            for d in copy_dirs:
                k = str(d)
                if k in seen_dirs: continue
                seen_dirs.add(k); uniq_dirs.append(d)

            def read_copybook(copy_name: str):
                for c in (copy_name, f"{copy_name}.cpy", f"{copy_name}.CPY", copy_name.lower(), f"{copy_name.lower()}.cpy"):
                    for d in uniq_dirs:
                        p = d / c
                        if p.is_file():
                            try:
                                return p.read_text(encoding="latin-1")
                            except Exception:
                                pass
                return None

            from omf.transform.layout import find_field
            resolutions = {}
            for name in missing:
                for cpy in copy_names:
                    txt = read_copybook(cpy)
                    if not txt: continue
                    if re.search(rf"(?im)^\s*\d{{2}}\s+{re.escape(name)}\b", txt):
                        found = find_field(txt, name)
                        if found is not None:
                            resolutions[name] = found
                            break
                if name in resolutions:
                    continue
                for _, finfo in (self.air.source_files or {}).items():
                    try:
                        if getattr(finfo, "file_type", "") not in ("copybook", "dclgen"):
                            continue
                        txt = Path(getattr(finfo, "file_path", "")).read_text(encoding="latin-1")
                    except Exception:
                        continue
                    if re.search(rf"(?im)^\s*\d{{2}}\s+{re.escape(name)}\b", txt):
                        found = find_field(txt, name)
                        if found is not None:
                            resolutions[name] = found
                            break
            if not resolutions:
                return code

            # Map FD -> record key by SELECT/FD order.
            fd_names = [m.group(1).upper() for m in re.finditer(r"(?im)^\s*FD\s+([A-Z0-9\-]+)\b", code)]
            select_keys = []
            for sm in re.finditer(r"(?is)SELECT\s+[A-Z0-9\-]+\s+.*?(?=SELECT\s+[A-Z0-9\-]+\s+|FILE-CONTROL\s*\.|DATA\s+DIVISION\b|$)", code):
                blk = sm.group(0)
                rk = re.search(r"\bRECORD\s+KEY\s+IS\s+([A-Z0-9\-]+)", blk, re.IGNORECASE)
                select_keys.append(rk.group(1).upper() if rk else None)
            fd_key = {}
            for idx, fd in enumerate(fd_names):
                if idx < len(select_keys) and select_keys[idx]:
                    fd_key[fd] = select_keys[idx]

            lines = split_source_lines(code)
            out = []
            i = 0
            while i < len(lines):
                line = lines[i]
                m_fd = re.match(r"^(\s*)FD\s+([A-Z0-9\-]+)\b", line, re.IGNORECASE)
                out.append(line)
                i += 1
                if not m_fd:
                    continue
                fd_name = m_fd.group(2).upper()
                key_name = fd_key.get(fd_name)
                if not key_name or key_name not in resolutions:
                    continue
                j = i
                while j < len(lines):
                    if re.match(r"^\s*(FD|SD|WORKING-STORAGE\s+SECTION|LINKAGE\s+SECTION|LOCAL-STORAGE\s+SECTION|PROCEDURE\s+DIVISION)\b", lines[j], re.IGNORECASE):
                        break
                    j += 1
                fd_block = "\n".join(lines[i:j])
                if re.search(rf"(?im)^\s*\d{{2}}\s+{re.escape(key_name)}\b", fd_block):
                    out.extend(lines[i:j]); i = j; continue
                offset, pic_clause = resolutions[key_name]
                rec01 = list(re.finditer(r"(?im)^(\s*)01\s+([A-Z0-9\-]+)\s+(PIC\s+X\((\d+)\)\s*\.?)\s*$", fd_block))
                if len(rec01) != 1:
                    out.extend(lines[i:j]); i = j; continue
                m01 = rec01[0]
                rec_len = int(m01.group(4))
                size_m = re.search(r"PIC\s+([^\s]+)(?:\s+(COMP-3|COMP|COMP-4|BINARY|PACKED-DECIMAL))?", pic_clause, re.IGNORECASE)
                if not size_m:
                    out.extend(lines[i:j]); i = j; continue
                pic = size_m.group(1).upper()
                usage = (size_m.group(2) or "").upper()
                digits = 0
                for m in re.finditer(r"9\((\d+)\)|9", pic, re.IGNORECASE):
                    if m.group(1):
                        digits += int(m.group(1))
                    elif not pic[m.start():].upper().startswith('9('):
                        digits += 1
                chars = 0
                for m in re.finditer(r"([XA])\((\d+)\)|([XA])", pic, re.IGNORECASE):
                    if m.group(2):
                        chars += int(m.group(2))
                    elif m.group(3) and not pic[m.start():].upper()[1:].startswith('('):
                        chars += 1
                if usage in ("COMP-3", "PACKED-DECIMAL"):
                    ksize = (digits + 1) // 2
                elif usage in ("COMP", "COMP-4", "BINARY"):
                    ksize = 2 if digits <= 4 else 4 if digits <= 9 else 8
                else:
                    ksize = chars or digits
                # Safety: if PIC gave digits but chars==0 for display numeric, use digits.
                if usage == "" and chars == 0 and digits > 0:
                    ksize = digits
                if ksize <= 0 or offset < 0 or offset + ksize > rec_len:
                    out.extend(lines[i:j]); i = j; continue
                indent = m01.group(1)
                rec_name = m01.group(2)
                filler_pre = offset
                filler_post = rec_len - offset - ksize
                fd_key_name = key_name
                # Avoid ambiguity with WORKING-STORAGE copy fields of same name.
                name_in_ws = bool(re.search(rf"(?im)^\s*\d{{2}}\s+{re.escape(key_name)}\b", working))
                if not name_in_ws:
                    for cpy in copy_names:
                        txt = read_copybook(cpy)
                        if txt and re.search(rf"(?im)^\s*\d{{2}}\s+{re.escape(key_name)}\b", txt):
                            name_in_ws = True
                            break
                if name_in_ws:
                    fd_key_name = f"{key_name}-REC"
                new_lines = [f"{indent}01  {rec_name}."]
                if filler_pre > 0:
                    new_lines.append(f"{indent}    05  FILLER PIC X({filler_pre}).")
                new_lines.append(f"{indent}    05  {fd_key_name} {pic_clause}.")
                if filler_post > 0:
                    new_lines.append(f"{indent}    05  FILLER PIC X({filler_post}).")
                replaced = False
                for bl in lines[i:j]:
                    if (not replaced) and re.match(rf"(?im)^\s*01\s+{re.escape(rec_name)}\s+PIC\s+X\(\d+\)\s*\.?\s*$", bl):
                        out.extend(new_lines)
                        replaced = True
                    else:
                        out.append(bl)
                if not replaced:
                    out.extend(lines[i:j])
                i = j
                # If renamed, update RECORD KEY clause for this FD's SELECT to use FD-scoped name.
                if fd_key_name != key_name:
                    # replace only the RECORD KEY reference that belongs to this fd? easiest: replace RECORD KEY IS name
                    # when followed by same context - but may be multiple; only rename the one for this fd.
                    # We'll do a targeted replacement on the full out/code later.
                    pass
            result = "\n".join(out) + ("\n" if (code or "").endswith("\n") else "")
            # if we renamed a key field to avoid ambiguity, update RECORD KEY clauses
            # (only when the renamed field exists in FD)
            for name in missing:
                rec_name = f"{name}-REC"
                if rec_name in result and re.search(rf"(?im)^\s*05\s+{re.escape(rec_name)}\b", result):
                    result = re.sub(rf"(?i)\bRECORD\s+KEY\s+IS\s+{re.escape(name)}\b", f"RECORD KEY IS {rec_name}", result)
            return result
        except Exception:
            return code
    def _activate_staged_dirs(self, staging_gen: Path, staging_build: Path) -> None:
        # Remove existing and move staged into place
        if self.generated_dir.exists():
            shutil.rmtree(self.generated_dir, ignore_errors=True)
        if self.build_dir.exists():
            shutil.rmtree(self.build_dir, ignore_errors=True)
        shutil.move(str(staging_gen), str(self.generated_dir))
        shutil.move(str(staging_build), str(self.build_dir))

    def _build_native_bridge(self, target_build_dir: Path) -> Path:
        """Compiles C bridge and registry-listed host assembler adapters."""
        from omf.runtime.assembler_registry import list_bindings

        target_build_dir.mkdir(parents=True, exist_ok=True)
        native_dir = Path(__file__).parent.parent / "native"
        bridge_c = native_dir / "cics_bridge.c"
        sys_c = native_dir / "system_services.c"

        sysname = platform.system().lower()
        if sysname == "darwin":
            lib_name = "libomfbridge.dylib"
        elif sysname == "windows":
            lib_name = "omfbridge.dll"
        else:
            lib_name = "libomfbridge.so"
        out_lib = target_build_dir / lib_name

        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if not cc:
            return out_lib

        cmd = [cc, "-shared", "-fPIC", "-O2"]
        if sysname == "darwin":
            # Use a stable install name so modules don't bake transient staging paths.
            cmd.extend(["-Wl,-install_name," + str((self.build_dir / lib_name).resolve())])
        cmd.extend([str(bridge_c), str(sys_c), "-o", str(out_lib)])
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        except Exception:
            # Best effort: keep build going; runtime may still work if a compatible prebuilt lib exists
            pass

        repo_root = Path(__file__).resolve().parents[3]
        mod_suffix = ".dylib" if sysname == "darwin" else ".so"
        for binding in list_bindings(target_profile="host-gnucobol", repo_root=repo_root):
            if not binding.build or binding.kind != "native_adapter":
                continue
            if not binding.impl:
                raise RuntimeError(
                    f"Assembler adapter '{binding.name}' has no implementation path (impl) in registry"
                )
            impl_path = (repo_root / binding.impl).resolve()
            if not impl_path.exists():
                raise RuntimeError(
                    f"Assembler adapter '{binding.name}' implementation not found: {impl_path}"
                )
            extra_paths: List[Path] = []
            for extra in binding.extra_sources:
                extra_path = (repo_root / extra).resolve()
                if not extra_path.exists():
                    raise RuntimeError(
                        f"Assembler adapter '{binding.name}' extra source not found: {extra_path}"
                    )
                extra_paths.append(extra_path)

            out_mod = target_build_dir / f"{binding.symbol or binding.name}{mod_suffix}"
            mod_cmd = [cc, "-shared", "-fPIC", "-O2", str(impl_path)] + [str(p) for p in extra_paths] + ["-o", str(out_mod)]
            try:
                subprocess.run(mod_cmd, check=True, capture_output=True, timeout=120)
            except subprocess.CalledProcessError as e:
                stderr = (e.stderr or b"").decode("utf-8", errors="replace")
                raise RuntimeError(
                    f"Failed to build assembler adapter '{binding.name}' from {impl_path}: {stderr.strip()}"
                ) from e

            # GnuCOBOL CALL may look for .so or .dylib depending on platform/build.
            if sysname == "darwin":
                alt = target_build_dir / f"{binding.symbol or binding.name}.so"
            else:
                alt = None
            if alt is not None:
                try:
                    if not alt.exists():
                        shutil.copy2(out_mod, alt)
                except Exception:
                    pass

        return out_lib

    def _ensure_module_extension_compat(self, out_bin: Path, *, is_module: bool) -> None:
        """Ensure GnuCOBOL dynamic CALL can find modules on macOS and Linux.

        GnuCOBOL module lookup uses platform-specific extensions. On macOS,
        runtime CALLs may resolve `.dylib` while our build emits `.so`.
        Keep both present for module artifacts.
        """
        if not is_module:
            return
        try:
            if platform.system().lower() != "darwin":
                return
            if not out_bin.exists():
                return
            if out_bin.suffix == ".so":
                alt = out_bin.with_suffix(".dylib")
            elif out_bin.suffix == ".dylib":
                alt = out_bin.with_suffix(".so")
            else:
                return
            if not alt.exists():
                shutil.copy2(out_bin, alt)
        except Exception:
            # Best effort: module may still be loadable through explicit paths.
            pass

    def _discover_copybook_dirs(self, staged_cpy_dir: Path) -> List[str]:
        """Return generic include directories derived from generated and discovered source locations."""
        dirs: List[str] = []
        seen = set()

        def add_dir(p: Path) -> None:
            try:
                rp = str(p.resolve())
            except Exception:
                rp = str(p)
            if p.exists() and p.is_dir() and rp not in seen:
                seen.add(rp)
                dirs.append(str(p))

        add_dir(staged_cpy_dir)
        # Always include OMF system copybooks (DFHAID/DFHBMSCA/SQLCA/MQ/etc.).
        omf_sys_cpy = Path(__file__).parent.parent / "runtime" / "copybooks"
        add_dir(omf_sys_cpy)

        source_root = Path(self.air.source_root)
        if not source_root.is_absolute():
            source_root = (self.base_dir / source_root).resolve()

        # Discover copybook-containing directories under the application source root
        if source_root.exists():
            exclude = set(self.config.application.exclude_directories or [])
            for root, dirnames, filenames in os.walk(source_root):
                dirnames[:] = [d for d in dirnames if d not in exclude]
                has_copy = any(fn.lower().endswith((".cpy", ".copy", ".dcl", ".bms")) for fn in filenames)
                if has_copy:
                    add_dir(Path(root))

        # Include parent dirs of discovered copybook/dclgen/bms source files (from AIR)
        for _rel, finfo in (self.air.source_files or {}).items():
            try:
                ftype = getattr(finfo, "file_type", "")
                if ftype in ("copybook", "dclgen", "bms"):
                    add_dir(Path(getattr(finfo, "file_path", "")).resolve().parent)
            except Exception:
                continue

        return dirs

    def _compile_cobol_program(
        self,
        prog_id: str,
        src_path: Path,
        prog: Any,
        bridge_lib: Path,
        code: str = "",
        staged_cpy_dir: Optional[Path] = None,
        target_build_dir: Optional[Path] = None,
    ) -> Tuple[bool, str]:
        cobc = shutil.which("cobc") or "cobc"
        has_using = "PROCEDURE DIVISION USING" in (code or "").upper()
        is_module = getattr(prog, "entry_point_type", "") != "batch_job_step" or has_using

        build_out_dir = target_build_dir or self.build_dir
        out_bin = build_out_dir / (f"{prog_id}.so" if is_module else prog_id)

        cpy_dir = staged_cpy_dir or (self.generated_dir / "cpy")
        inc_paths = self._discover_copybook_dirs(cpy_dir)

        cmd = [cobc]
        if is_module:
            cmd.extend(["-m", "-o", str(out_bin)])
        else:
            cmd.extend(["-x", "-o", str(out_bin)])

        cmd.extend(["-std=ibm", "-A", "-fbracket-depth=1024"])
        # A10/A11: unreserve IBM-not-reserved words + user-configured words.
        try:
            from omf.transform.dialect import COBC_NOT_RESERVED, normalize_not_reserved
            not_reserved = list(COBC_NOT_RESERVED)
            not_reserved.extend(normalize_not_reserved(getattr(self.config.compiler, "not_reserved", []) or []))
            # de-dupe preserve order
            seen = set()
            nr = []
            for w in not_reserved:
                if w not in seen:
                    seen.add(w); nr.append(w)
            if nr:
                cmd.append("-fnot-reserved=" + ",".join(nr))
        except Exception:
            # Keep build going if config has bad value? No - better fail loudly.
            raise
        cmd.extend(list(self.config.compiler.compile_flags or []))
        for ip in inc_paths:
            if Path(ip).is_dir():
                cmd.extend(["-I", ip])

        if bridge_lib.exists():
            if bridge_lib.stem.startswith("lib"):
                libflag = f"-l{bridge_lib.stem[3:]}"
            else:
                libflag = f"-l{bridge_lib.stem}"
            cmd.extend(["-L", str(bridge_lib.parent), libflag])

        cmd.append(str(src_path))

        timeout_s = int(getattr(getattr(self.config, "compiler", None), "timeout_seconds", 120) or 120)
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="backslashreplace",
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            return False, f"cobc timed out after {timeout_s}s for {src_path.name}"
        if res.returncode == 0:
            self._ensure_module_extension_compat(out_bin, is_module=is_module)
            return True, ""
        return False, res.stderr
