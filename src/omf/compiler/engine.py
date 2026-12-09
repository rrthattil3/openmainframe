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
from omf.transform.format import FormatNormalizer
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
            for _rel_path, file_info in self.air.source_files.items():
                if getattr(file_info, "file_type", "") in ("copybook", "dclgen"):
                    src_path = Path(file_info.file_path)
                    try:
                        raw_text = src_path.read_text(encoding="latin-1")
                        norm_text = FormatNormalizer.normalize_fixed_format(raw_text)
                        if any(token in norm_text.upper() for token in ("EXEC SQL", "EXEC CICS", "EXEC DLI")):
                            pre_cpy = preprocessor.preprocess(norm_text, source_path=str(src_path))
                            norm_text = pre_cpy.text
                            self._collect_preproc_reports(manifest, pre_cpy.reports)
                            if pre_cpy.unresolved:
                                manifest["unresolved_constructs"].extend(pre_cpy.unresolved)
                        self._stage_copybook_variants(gen_cpy_dir, src_path, norm_text)
                    except Exception:
                        continue

            # 3. Generate symbolic map copybooks from BMS definitions
            for mset in self.air.mapsets.values():
                try:
                    # If the mapset came from an actual BMS macro source, generate symbolic copybook.
                    # If it came from a symbolic copybook (.data copybook), the real copybook was
                    # already staged in step 2 - do not overwrite it with a synthesized guess.
                    src = Path(getattr(mset, "source_file", "") or "")
                    src_text = ""
                    try:
                        src_text = src.read_text(encoding="latin-1", errors="ignore").upper() if src.is_file() else ""
                    except Exception:
                        src_text = ""
                    if "DFHMSD" in src_text or "DFHMDI" in src_text or "DFHMDF" in src_text:
                        sym_cpy = BmsParser.generate_symbolic_copybook(mset)
                        self._write_copybook_variants(gen_cpy_dir, mset.name, sym_cpy)
                    else:
                        # symbolic-copybook-sourced mapset: keep staged real copybook
                        pass
                except Exception:
                    continue

            # 4. Compile native C bridge library (staged)
            bridge_lib_path = self._build_native_bridge(staging_build)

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

            for prog_id, prog in self.air.programs.items():
                src_path = Path(getattr(prog, "source_file", ""))
                try:
                    raw_code = src_path.read_text(encoding="latin-1")
                except Exception as e:
                    manifest["failed_programs"][prog_id] = f"Error reading source: {e}"
                    continue

                original_hash = hashlib.sha256(raw_code.encode("latin-1", errors="replace")).hexdigest()
                code = FormatNormalizer.normalize_fixed_format(raw_code)
                code = self._apply_generic_compat_fixes(code)
                pre = preprocessor.preprocess(code, source_path=str(src_path))
                code = pre.text
                code = self._restore_empty_copy_inlines(code)
                # Defensive retry: if upstream inlining mangled the source and left raw EXECs,
                # re-run translators after restoring missing COPYs.
                if "EXEC CICS" in code.upper():
                    from omf.transform.cics import CicsTranslator
                    code, _cics_reports = CicsTranslator.translate_reported(code)
                    for item in _cics_reports:
                        item = dict(item)
                        item.setdefault("mapping_source", "deterministic")
                        item.setdefault("rule_id", "cics.deterministic.v3")
                        item.setdefault("file", str(src_path))
                        item.setdefault("construct_kind", "CICS")
                        manifest["transform_reports"].setdefault("cics", []).append(item)
                if "EXEC SQL" in code.upper():
                    from omf.transform.sql import SqlTranslator
                    code, _sql_reports = SqlTranslator.translate(code, source_file=str(src_path))
                    for item in (_sql_reports or []):
                        item = dict(item)
                        item.setdefault("mapping_source", "deterministic")
                        item.setdefault("rule_id", "sql.deterministic.v3")
                        item.setdefault("file", str(src_path))
                        item.setdefault("construct_kind", "SQL")
                        manifest["transform_reports"].setdefault("sql", []).append(item)
                if "EXEC DLI" in code.upper():
                    from omf.transform.dli import DliTranslator
                    code, _dli_reports = DliTranslator.translate(code)
                    for item in (_dli_reports or []):
                        item = dict(item)
                        item.setdefault("mapping_source", "deterministic")
                        item.setdefault("rule_id", "dli.deterministic.v3")
                        item.setdefault("file", str(src_path))
                        item.setdefault("construct_kind", "DLI")
                        manifest["transform_reports"].setdefault("dli", []).append(item)
                code = self._neutralize_untranslated_cics_handle_ignore(code)
                self._collect_preproc_reports(manifest, pre.reports)
                if pre.unresolved:
                    manifest["unresolved_constructs"].extend(pre.unresolved)

                dest_cbl = intermediate_cbl / f"{prog_id}.cbl"
                dest_cbl.write_text(code, encoding="latin-1")
                intermediate_hash = hashlib.sha256(code.encode("latin-1", errors="replace")).hexdigest()
                provenance = {
                    "program_id": prog_id,
                    "artifact_role": "compiler-intermediate",
                    "disposable": True,
                    "original_path": str(src_path),
                    "original_hash": original_hash,
                    "intermediate_hash": intermediate_hash,
                    "rule_ids": list(pre.rule_ids),
                    "abi_version": ABI_VERSION,
                    "preprocess_mechanism": mechanism,
                    "mapping_sources": sorted({str(r.get("mapping_source")) for r in pre.reports if r.get("mapping_source")}),
                }
                manifest["intermediates"].append(provenance)
                manifest["source_hashes"][str(src_path)] = original_hash

                success, err_msg = self._compile_cobol_program(
                    prog_id, dest_cbl, prog, bridge_lib_path, code, gen_cpy_dir, staging_build
                )
                if success:
                    manifest["compiled_programs"][prog_id] = {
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
                manifest["source_mutations"] = sorted(set(source_hashes_before) ^ set(source_hashes_after))

            self._write_compatibility_report(manifest, reports_dir)
            self._write_keymap_report(reports_dir)

            manifest["duration_seconds"] = round(time.time() - start_time, 2)

            if manifest["source_immutability"] != "passed":
                raise RuntimeError("Application source hashes changed during build; refusing to publish artifacts.")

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
                path = Path(dirpath) / name
                try:
                    hashes[str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
                except Exception:
                    continue
        return hashes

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

    def _apply_generic_compat_fixes(self, code: str) -> str:
        """Leave indexed FD layouts alone. Do not invent key offsets from length or token."""
        return code

    def _restore_empty_copy_inlines(self, code: str) -> str:
        """Restore COPY statements when an inliner commented them out but emitted no content.

        Some preprocess/build paths emit:
              *COPY FOO.
              *END FOO.
        with no inlined content between the markers. That drops required symbols.
        Restore the original COPY so GnuCOBOL can resolve it from staged copybooks.
        """
        lines = code.splitlines()
        out: List[str] = []
        i = 0
        changed = False
        while i < len(lines):
            m = re.match(r"^(\s*)\*COPY\s+([A-Z0-9_$#@.-]+)\.\s*$", lines[i], re.IGNORECASE)
            if m:
                name = m.group(2).upper()
                j = i + 1
                has_content = False
                while j < len(lines):
                    end_m = re.match(r"^(\s*)\*END\s+([A-Z0-9_$#@.-]+)\.\s*$", lines[j], re.IGNORECASE)
                    if end_m and end_m.group(2).upper() == name:
                        break
                    if lines[j].strip():
                        has_content = True
                    j += 1
                if j < len(lines):
                    # Restore original COPY (keep area-A friendly indentation).
                    indent = m.group(1)
                    if len(indent) < 7:
                        indent = "       "
                    out.append(f"{indent}COPY {name}.")
                    i = j + 1
                    changed = True
                    continue
            out.append(lines[i])
            i += 1
        return "\n".join(out) if changed else code

    def _neutralize_untranslated_cics_handle_ignore(self, code: str) -> str:
        """Neutralize leftover EXEC CICS HANDLE/IGNORE CONDITION blocks.

        HANDLE/IGNORE are declarative not-run controls in this runtime. If an
        upstream inliner mangles the source and leaves them untranslated, replace
        the block with a no-op so compilation can continue deterministically.
        """
        if "EXEC CICS" not in code.upper():
            return code
        pat = re.compile(r"EXEC\s+CICS\s+(?:HANDLE|IGNORE)\b.*?END-EXEC\.?", re.IGNORECASE | re.DOTALL)

        def repl(m: re.Match[str]) -> str:
            raw = m.group(0)
            dot = "." if raw.rstrip().endswith(".") else ""
            return f"           CONTINUE{dot}"

        return pat.sub(repl, code)

    def _activate_staged_dirs(self, staging_gen: Path, staging_build: Path) -> None:
        # Remove existing and move staged into place
        if self.generated_dir.exists():
            shutil.rmtree(self.generated_dir, ignore_errors=True)
        if self.build_dir.exists():
            shutil.rmtree(self.build_dir, ignore_errors=True)
        shutil.move(str(staging_gen), str(self.generated_dir))
        shutil.move(str(staging_build), str(self.build_dir))

    def _build_native_bridge(self, target_build_dir: Path) -> Path:
        """Compiles C bridge and system services into a shared library."""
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
            subprocess.run(cmd, check=True, capture_output=True)
        except Exception:
            # Best effort: keep build going; runtime may still work if a compatible prebuilt lib exists
            pass

        dsntiac_c = native_dir / "dsntiac.c"
        if dsntiac_c.exists():
            dsntiac_out = target_build_dir / ("DSNTIAC.dylib" if sysname == "darwin" else "DSNTIAC.so")
            dsntiac_cmd = [cc, "-shared", "-fPIC", "-O2", str(dsntiac_c), "-o", str(dsntiac_out)]
            try:
                subprocess.run(dsntiac_cmd, check=True, capture_output=True)
            except Exception:
                pass
            # GnuCOBOL CALL may look for .so or .dylib depending on platform/build.
            if sysname == "darwin":
                alt = target_build_dir / "DSNTIAC.so"
                try:
                    if not alt.exists():
                        shutil.copy2(dsntiac_out, alt)
                except Exception:
                    pass

        # Generic LE (Language Environment) callable service modules.
        # Built as dynamically-callable modules so COBOL CALL 'CEEGMT' resolves.
        le_c = native_dir / "le_services.c"
        if le_c.exists() and cc:
            for name in ("CEEGMT", "CEEDATM"):
                for out_dir in (target_build_dir, self.build_dir):
                    try:
                        out_dir.mkdir(parents=True, exist_ok=True)
                    except Exception:
                        pass
                    le_out = out_dir / (f"{name}.dylib" if sysname == "darwin" else f"{name}.so")
                    le_cmd = [cc, "-shared", "-fPIC", "-O2", str(le_c), "-o", str(le_out)]
                    try:
                        subprocess.run(le_cmd, check=True, capture_output=True)
                    except Exception:
                        pass
                    if sysname == "darwin":
                        alt = out_dir / f"{name}.so"
                        try:
                            if not alt.exists():
                                shutil.copy2(le_out, alt)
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

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            self._ensure_module_extension_compat(out_bin, is_module=is_module)
            return True, ""
        return False, res.stderr
