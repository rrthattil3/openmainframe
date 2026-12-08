"""Configuration manager to load, validate and serialize omf.toml."""

import os
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib
import tomli_w

from omf.config.schema import OMFConfig


class ConfigManager:
    """Manages OMF configuration lifecycle."""

    @staticmethod
    def find_config(search_dir: Optional[Union[str, Path]] = None) -> Optional[Path]:
        start = Path(search_dir or os.getcwd()).resolve()
        for directory in [start, *start.parents]:
            cand = directory / "omf.toml"
            if cand.is_file():
                return cand
        return None

    @classmethod
    def load(cls, config_path: Optional[Union[str, Path]] = None) -> OMFConfig:
        path = Path(config_path) if config_path else cls.find_config()
        if not path or not path.is_file():
            # Return default config if no omf.toml found
            return OMFConfig()

        with open(path, "rb") as f:
            data = tomllib.load(f)

        return OMFConfig.model_validate(data)

    @classmethod
    def save(cls, config: OMFConfig, dest_path: Union[str, Path]) -> None:
        path = Path(dest_path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = config.model_dump(by_alias=True)
        with open(path, "wb") as f:
            tomli_w.dump(data, f)

    @staticmethod
    def resolve_path(base_dir: Union[str, Path], relative_or_absolute: str) -> Path:
        p = Path(relative_or_absolute)
        if p.is_absolute():
            return p
        return (Path(base_dir) / p).resolve()

    @staticmethod
    def resolve_base_dir(config_path: Optional[Union[str, Path]] = None) -> Path:
        """Base directory for resolving relative config paths (config dir or cwd)."""
        path = Path(config_path).resolve() if config_path else ConfigManager.find_config()
        if path and path.is_file():
            return path.parent
        return Path(os.getcwd()).resolve()

    @staticmethod
    def sanitize_application_id(name: str) -> str:
        val = (name or "application").strip().lower()
        val = re.sub(r"[^a-z0-9._-]+", "-", val).strip("-._")
        return val or "application"

    @classmethod
    def resolve_application_id(cls, config: OMFConfig, source_root: Optional[Union[str, Path]] = None) -> str:
        cfg_name = (config.application.name or "").strip()
        if cfg_name and cfg_name.lower() not in ("application", "app", "default"):
            return cls.sanitize_application_id(cfg_name)
        root = Path(source_root or config.application.source_root).resolve()
        # Prefer directory name as stable identity when name is generic
        return cls.sanitize_application_id(root.name or "application")

    @classmethod
    def resolve_database_path(
        cls,
        config: OMFConfig,
        base_dir: Optional[Union[str, Path]] = None,
        app_id: Optional[str] = None,
        source_root: Optional[Union[str, Path]] = None,
    ) -> Path:
        root = Path(base_dir or os.getcwd()).resolve()
        sqlite_path = config.database.sqlite_path or ".omf/data/application.sqlite"
        p = Path(sqlite_path)
        # If using the generic default path, derive canonical per-app DB name
        if not p.is_absolute() and sqlite_path.replace("\\", "/") in (
            ".omf/data/application.sqlite",
            ".omf/data/application.db",
        ):
            resolved_id = app_id or cls.resolve_application_id(config, source_root=source_root)
            return (root / ".omf" / "data" / f"{resolved_id}.sqlite").resolve()
        return cls.resolve_path(root, sqlite_path)

    @classmethod
    def resolve_cics_endpoint(
        cls,
        config: OMFConfig,
        host_override: Optional[str] = None,
        port_override: Optional[int] = None,
    ) -> Tuple[str, int]:
        host = host_override or os.environ.get("OMF_CICS_HOST") or config.services.cics.host or "127.0.0.1"
        port_val = port_override
        if port_val is None:
            env_port = os.environ.get("OMF_CICS_PORT")
            if env_port:
                try:
                    port_val = int(env_port)
                except Exception:
                    port_val = None
        if port_val is None:
            port_val = config.services.cics.port or 29876
        return host, int(port_val)

    @classmethod
    def get_cics_credentials(cls, config: OMFConfig) -> Dict[str, Optional[str]]:
        auth = config.services.cics.auth
        username = os.environ.get(auth.username_env) if auth.username_env else None
        password = os.environ.get(auth.password_env) if auth.password_env else None
        token = os.environ.get(getattr(auth, "token_env", "OMF_CICS_TOKEN") or "OMF_CICS_TOKEN")
        return {"username": username, "password": password, "token": token}

    @classmethod
    def detect_legacy_database(cls, base_dir: Union[str, Path], resolved_db_path: Path) -> Optional[Path]:
        root = Path(base_dir).resolve()
        legacy = root / ".omf" / "data" / "omf.db"
        try:
            if legacy.exists() and legacy.resolve() != resolved_db_path.resolve():
                return legacy
        except Exception:
            pass
        return None

    @classmethod
    def validate_config(cls, config: OMFConfig) -> Dict[str, Any]:
        issues = []
        warnings = []

        # CICS
        if config.services.cics.mode not in ("server", "embedded"):
            warnings.append(f"services.cics.mode '{config.services.cics.mode}' is deprecated/unknown; expected 'server' or 'embedded'.")
        if config.services.cics.port <= 0:
            issues.append("services.cics.port must be a positive integer for shared server mode.")

        # Database
        if config.database.backend not in ("sqlite", "postgresql", "mysql", "odbc"):
            issues.append(f"database.backend '{config.database.backend}' is not supported.")
        if config.database.busy_timeout_ms < 0:
            issues.append("database.busy_timeout_ms must be >= 0.")

        # DB2
        if config.services.db2.backend not in ("sqlite-runtime", "gixsql"):
            warnings.append(f"services.db2.backend '{config.services.db2.backend}' is not a recognized M1 backend; 'sqlite-runtime' is recommended.")

        # AI
        if config.ai.enabled and config.ai.repair_on_build_error and config.ai.repair_on_error is False:
            # keep compatible
            pass

        # Terminal keymap
        try:
            from omf.runtime.terminal.keymap import validate_keymap

            issues.extend(validate_keymap(config.terminal.keymap or {}))
        except Exception as exc:
            issues.append(f"terminal.keymap could not be validated: {exc}")
        if config.terminal.type not in ("textual", "3270"):
            warnings.append(f"terminal.type '{config.terminal.type}' is not a recognized terminal UI.")

        # Compiler preprocess mode
        if config.compiler.preprocess_mode not in ("auto", "hook", "staging"):
            issues.append("compiler.preprocess_mode must be auto, hook, or staging.")

        # AI
        known_providers = {"grok", "openai", "anthropic", "openai-compatible", "local", "cli-agent"}
        if config.ai.provider not in known_providers:
            issues.append(f"ai.provider '{config.ai.provider}' is not a supported adapter.")
        if config.ai.cache_mode not in ("global", "project"):
            issues.append("ai.cache_mode must be 'global' or 'project'.")
        if config.ai.enabled and config.ai.allow_business_logic_changes:
            issues.append("ai.allow_business_logic_changes must remain false.")
        if config.ai.enabled and not os.environ.get(config.ai.api_key_env or "OMF_AI_API_KEY"):
            if config.ai.provider != "cli-agent" or not (config.ai.cli_agent.executable or ""):
                warnings.append(
                    f"AI is enabled but {config.ai.api_key_env or 'OMF_AI_API_KEY'} is not set. "
                    "AI-assisted unresolved construct mapping will fail until credentials are configured; "
                    "deterministic known constructs can still build without AI. "
                    "The key value is never written to reports or the mapper cache."
                )

        # Cache path must not live inside disposable build outputs
        cache_hint = (config.ai.cache_path or config.paths.keyword_mapper_cache or "").replace("\\", "/")
        if cache_hint:
            normalized = cache_hint.rstrip("/")
            for banned in (".omf/generated", ".omf/build", config.paths.generated, config.paths.build):
                if normalized.startswith(str(banned).replace("\\", "/")):
                    issues.append("Mapper cache path must not be inside generated/ or build/; clean would remove it.")

        if config.services.vsam.encoding_profile not in ("ascii", "ebcdic", "auto"):
            issues.append("services.vsam.encoding_profile must be ascii, ebcdic, or auto.")

        return {"ok": len(issues) == 0, "issues": issues, "warnings": warnings}

    @staticmethod
    def default_mapper_cache_path() -> Path:
        xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
        if xdg:
            return (Path(xdg) / "omf" / "keyword-mapper.sqlite").resolve()
        return (Path.home() / ".omf" / "cache" / "keyword-mapper.sqlite").resolve()

    @classmethod
    def resolve_mapper_cache_path(cls, config: OMFConfig, base_dir: Optional[Union[str, Path]] = None) -> Path:
        override = (config.ai.cache_path or config.paths.keyword_mapper_cache or "").strip()
        if override:
            return cls.resolve_path(base_dir or Path.cwd(), override)
        mode = (config.ai.cache_mode or "global").lower()
        if mode == "project":
            root = Path(base_dir or Path.cwd()).resolve()
            return (root / ".omf" / "cache" / "keyword-mapper.sqlite").resolve()
        return cls.default_mapper_cache_path()

