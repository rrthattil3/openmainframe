"""Configuration models and validation for omf.toml."""

from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, model_validator


class ApplicationConfig(BaseModel):
    name: str = "application"
    source_root: str = "./app"
    source_discovery: str = "recursive"
    exclude_directories: List[str] = [".git", ".omf", "build", "dist", "vendor-cache", ".venv"]
    source_format: str = "auto"
    cobol_dialect: str = "auto"
    # When true, classify files by folder name and normalize missing/wrong extensions
    # in-place for known mainframe folders (user-approved source mutation for this mode).
    folder_scan: bool = False


class CompilerConfig(BaseModel):
    engine: str = "gnucobol"
    version: str = "3.2"
    compile_flags: List[str] = Field(default_factory=list)
    # Words to treat as not reserved by cobc (app/user-specific, e.g. CURSOR).
    # Passed as -fnot-reserved=<word>.
    not_reserved: List[str] = Field(default_factory=list)
    preprocess_mode: str = "auto"  # auto | hook | staging
    keep_intermediates: bool = False
    # Per-program compiler timeout (seconds). Prevents a stalled cobc/cc from hanging builds.
    timeout_seconds: int = 120


class DatabaseProviderPostgres(BaseModel):
    url_env: str = "OMF_DATABASE_URL"


class DatabaseProviderMySQL(BaseModel):
    url_env: str = "OMF_DATABASE_URL"


class DatabaseProviderODBC(BaseModel):
    dsn_env: str = "OMF_ODBC_DSN"
    username_env: str = "OMF_DB_USER"
    password_env: str = "OMF_DB_PASSWORD"
    driver_config: str = "auto"


class DatabaseProviders(BaseModel):
    postgresql: DatabaseProviderPostgres = Field(default_factory=DatabaseProviderPostgres)
    mysql: DatabaseProviderMySQL = Field(default_factory=DatabaseProviderMySQL)
    odbc: DatabaseProviderODBC = Field(default_factory=DatabaseProviderODBC)


class DatabaseConfig(BaseModel):
    backend: str = "sqlite"  # sqlite | postgresql | mysql | odbc
    sqlite_path: str = ".omf/data/application.sqlite"
    url_env: str = "OMF_DATABASE_URL"
    create_on_build: bool = True
    busy_timeout_ms: int = 5000
    wal_mode: bool = True
    providers: DatabaseProviders = Field(default_factory=DatabaseProviders)


class ToolchainsGixsql(BaseModel):
    version: str = "pinned-tested-version"
    root: str = "${OMF_HOME}/toolchains/gixsql"
    preprocessor: str = "auto"
    runtime_library: str = "auto"
    driver_library: str = "auto"


class ToolchainsConfig(BaseModel):
    gixsql: ToolchainsGixsql = Field(default_factory=ToolchainsGixsql)


class ToolsConfig(BaseModel):
    opensas: str = "opensas"  # path to OpenSAS binary
    easytrieve: str = ""      # optional external Easytrieve runner command/binary
    rexx: str = "rexx"        # optional REXX interpreter (e.g. regina-rexx: rexx/regina)
    timeout_seconds: int = 120  # external tool timeout (seconds)


class VsamServiceConfig(BaseModel):
    backend: str = "auto"  # auto | gnucobol-native | xfd-sql | extfh
    schema_dir: str = ".omf/schema"
    encoding_profile: str = "ascii"  # ascii | ebcdic | auto


class Db2ServiceConfig(BaseModel):
    backend: str = "sqlite-runtime"
    sql_dialect: str = "db2"
    report_unsupported: bool = True
    diagnostic_mode: bool = False  # when true, allow inspection/build reporting without failing on unsupported SQL by default


class ImsServiceConfig(BaseModel):
    backend: str = "database_hierarchical"


class MqServiceConfig(BaseModel):
    backend: str = "database_queue"


class CicsAuthConfig(BaseModel):
    enabled: bool = False
    mode: str = "none"  # none | local
    username_env: str = "OMF_CICS_USER"
    password_env: str = "OMF_CICS_PASSWORD"
    token_env: str = "OMF_CICS_TOKEN"


class CicsServiceConfig(BaseModel):
    mode: str = "server"  # server | embedded
    host: str = "127.0.0.1"
    port: int = 29876
    terminal: str = "textual"
    auth: CicsAuthConfig = Field(default_factory=CicsAuthConfig)

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            # legacy configs used mode=auto and port=0
            if d.get("mode") == "auto":
                d["mode"] = "server"
            if d.get("port") == 0:
                d["port"] = 29876
            return d
        return data


class SecurityServiceConfig(BaseModel):
    backend: str = "omf_local_rbac"
    seed_sample_users: bool = False


class ServicesConfig(BaseModel):
    vsam: VsamServiceConfig = Field(default_factory=VsamServiceConfig)
    db2: Db2ServiceConfig = Field(default_factory=Db2ServiceConfig)
    ims: ImsServiceConfig = Field(default_factory=ImsServiceConfig)
    mq: MqServiceConfig = Field(default_factory=MqServiceConfig)
    cics: CicsServiceConfig = Field(default_factory=CicsServiceConfig)
    security: SecurityServiceConfig = Field(default_factory=SecurityServiceConfig)


class PathsConfig(BaseModel):
    generated: str = ".omf/generated"
    build: str = ".omf/build"
    data: str = ".omf/data"
    schema_dir: str = Field(default=".omf/schema", alias="schema")
    spool: str = ".omf/spool"
    logs: str = ".omf/logs"
    reports: str = ".omf/reports"
    cache: str = ".omf/cache"
    keyword_mapper_cache: str = ""

    class Config:
        populate_by_name = True


class AiCliAgentConfig(BaseModel):
    adapter: str = ""
    executable: str = ""


class AiConfig(BaseModel):
    enabled: bool = False
    provider: str = "grok"  # grok | openai | anthropic | openai-compatible | local | cli-agent
    model: str = ""
    endpoint_env: str = "OMF_AI_ENDPOINT"
    api_key_env: str = "OMF_AI_API_KEY"
    repair_on_build_error: bool = False  # v3.0.1: no-op/gated-off unless implemented
    repair_on_error: bool = False
    max_repair_attempts: int = 2
    require_approval: bool = True
    allow_business_logic_changes: bool = False
    cache_enabled: bool = True
    cache_mode: str = "global"  # global | project
    cache_path: str = ""
    prompt_version: str = "v3.0.0"
    cli_agent: AiCliAgentConfig = Field(default_factory=AiCliAgentConfig)

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            if "repair_on_error" in d and "repair_on_build_error" not in d:
                d["repair_on_build_error"] = bool(d.get("repair_on_error"))
            return d
        return data


class TerminalConfig(BaseModel):
    type: str = "textual"
    show_keymap_bar: bool = True
    keymap_profile: str = "default"
    keymap: Dict[str, List[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _merge_keymap(self) -> "TerminalConfig":
        from omf.runtime.terminal.keymap import merge_keymap

        self.keymap = merge_keymap(self.keymap)
        return self


class OMFConfig(BaseModel):
    application: ApplicationConfig = Field(default_factory=ApplicationConfig)
    compiler: CompilerConfig = Field(default_factory=CompilerConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    toolchains: ToolchainsConfig = Field(default_factory=ToolchainsConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    services: ServicesConfig = Field(default_factory=ServicesConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)
    ai: AiConfig = Field(default_factory=AiConfig)

