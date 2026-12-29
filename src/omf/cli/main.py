"""Main CLI entry points for OMF."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Optional

import click

from omf import __version__
from omf.compiler.engine import BuildEngine
from omf.config.manager import ConfigManager
from omf.discovery.engine import DiscoveryEngine
from omf.model.air import AIRModel


def _base_dir_for_config(config_path: Optional[str] = None) -> Path:
    return ConfigManager.resolve_base_dir(config_path)


def _load_config(config_path: Optional[str] = None):
    return ConfigManager.load(config_path)


def _model_path(base_dir: Path) -> Path:
    return base_dir / ".omf" / "application-model.json"


def _load_air(base_dir: Path) -> AIRModel:
    model_file = _model_path(base_dir)
    with open(model_file, "r", encoding="utf-8") as fp:
        return AIRModel.model_validate_json(fp.read())


def _first_compiler_error(err: str) -> str:
    """Return the first compiler error, not the first warning line."""
    lines = (err or "").splitlines()
    for line in lines:
        if "error:" in line.lower():
            return line.strip()
    return lines[0].strip() if lines else ""


def _resolved_db_path(cfg, base_dir: Path, source_root: Optional[str] = None) -> Path:
    app_id = ConfigManager.resolve_application_id(cfg, source_root=source_root)
    return ConfigManager.resolve_database_path(cfg, base_dir=base_dir, app_id=app_id, source_root=source_root)


def _require_single_application(source_path: Path) -> None:
    from omf.discovery.engine import DiscoveryEngine, MultiApplicationRootError

    try:
        DiscoveryEngine.assert_single_application(source_path)
    except MultiApplicationRootError as exc:
        click.echo(str(exc), err=True)
        raise SystemExit(1)


def _warn_legacy_db(base_dir: Path, resolved_db: Path) -> None:
    legacy = ConfigManager.detect_legacy_database(base_dir, resolved_db)
    if legacy:
        click.echo(
            f"Warning: Legacy database detected at {legacy}. "
            f"Canonical runtime DB is {resolved_db}. "
            f"Use `omf db init` and a documented migration/adoption procedure; a second empty DB will not be created silently."
        )


@click.group()
@click.version_option(version=__version__, prog_name="omf")
def main():
    """OpenMainframe Runtime (OMF) - Platform-Agnostic Mainframe Compatibility Platform."""
    pass


@main.command()
@click.option("--app-dir", default="./app", help="Path to application source directory")
def init(app_dir):
    """Initialize OMF configuration and workspace."""
    config_file = Path("omf.toml")
    if not config_file.exists():
        cfg = ConfigManager.load()
        cfg.application.source_root = app_dir
        ConfigManager.save(cfg, config_file)
        click.echo(f"Initialized omf.toml pointing to {app_dir}")
    else:
        click.echo("omf.toml already exists")


@main.command()
@click.argument("app_dir", default="./app")
@click.option("--force", is_flag=True, help="Force rescan of application")
@click.option("--folder-scan", is_flag=True, help="Classify by folder and normalize missing/wrong extensions in-place")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def scan(app_dir, force, folder_scan, config_path):
    """Scan one application directory and write the AIR model.

    Pass one application directory. A parent of several applications is refused.
    """
    base_dir = _base_dir_for_config(config_path)
    source_path = Path(app_dir)
    if not source_path.is_absolute():
        source_path = (base_dir / source_path).resolve()
    if not source_path.exists():
        click.echo(f"Error: Application directory '{app_dir}' not found.", err=True)
        raise SystemExit(1)
    _require_single_application(source_path)

    cfg = _load_config(config_path)
    if folder_scan:
        cfg.application.folder_scan = True
    cfg.application.source_root = str(source_path) if Path(cfg.application.source_root).name == Path(app_dir).name else cfg.application.source_root
    app_id = ConfigManager.resolve_application_id(cfg, source_root=source_path)
    engine = DiscoveryEngine(source_path, cfg, application_id=app_id)
    air = engine.discover()

    omf_dir = base_dir / ".omf"
    omf_dir.mkdir(exist_ok=True)
    model_file = omf_dir / "application-model.json"
    report_file = omf_dir / "discovery-report.md"

    with open(model_file, "w", encoding="utf-8") as fp:
        fp.write(air.model_dump_json(indent=2))

    report_lines = [
        "# OMF Discovery Report",
        "",
        f"- **Application ID:** {air.application_id}",
        f"- **Source Root:** `{air.source_root}`",
        f"- **Source Files Inventoried:** {len(air.source_files)}",
        f"- **COBOL Programs:** {len(air.programs)}",
        f"- **Copybooks:** {len(air.copybooks)}",
        f"- **JCL Jobs:** {len(air.jobs)}",
        f"- **JCL Procedures:** {len(air.procs)}",
        f"- **CICS Transactions:** {len(air.transactions)}",
        f"- **CICS Files:** {len(air.cics_files)}",
        f"- **CICS TD Queues:** {len(air.cics_tdqueues)}",
        f"- **BMS Mapsets:** {len(air.mapsets)}",
        f"- **Datasets (KSDS/GDG/etc.):** {len(air.datasets)}",
        f"- **DB2 Relational Tables:** {len(air.db2_tables)}",
        f"- **IMS Databases:** {len(air.ims_databases)}",
        f"- **IMS PSBs:** {len(air.ims_psbs)}",
        f"- **External System Routines:** {len(air.external_routines)}",
        "",
        "## Discovered Entry Points",
        "",
        f"### JCL Batch Jobs ({len(air.jobs)})",
    ]
    for j in sorted(air.jobs.values(), key=lambda x: x.job_name):
        report_lines.append(f"- **{j.job_name}** ({len(j.steps)} steps) - `{Path(j.source_file).name}`")
    report_lines.append(f"\n### CICS Online Transactions ({len(air.transactions)})")
    for t in sorted(air.transactions.values(), key=lambda x: x.trans_id):
        report_lines.append(f"- **{t.trans_id}** -> Program `{t.program_name}`")

    # BMS diagnostics (non-fatal): layout/content issues worth reviewing.
    bms_diags = []
    for mset in sorted((getattr(air, "mapsets", {}) or {}).values(), key=lambda x: getattr(x, "name", "")):
        for d in getattr(mset, "diagnostics", []) or []:
            item = dict(d)
            item.setdefault("mapset", getattr(mset, "name", ""))
            item.setdefault("source_file", getattr(mset, "source_file", ""))
            bms_diags.append(item)
    if bms_diags:
        report_lines.append("")
        report_lines.append(f"## BMS Diagnostics ({len(bms_diags)})")
        for d in bms_diags[:200]:
            loc = d.get("source_file") or ""
            map_name = d.get("map") or d.get("mapset") or ""
            field = d.get("field") or ""
            kind = d.get("kind") or "bms"
            msg = d.get("message") or ""
            where = " / ".join([x for x in [map_name, field] if x])
            prefix = f"- **{kind}**"
            if where:
                prefix += f" ({where})"
            report_lines.append(f"{prefix}: {msg} `{loc}`")
        if len(bms_diags) > 200:
            report_lines.append(f"- ... {len(bms_diags) - 200} more")

    with open(report_file, "w", encoding="utf-8") as fp:
        fp.write("\n".join(report_lines) + "\n")

    click.echo("Scan complete:")
    click.echo(f"  Discovered {len(air.programs)} COBOL programs, {len(air.jobs)} JCL jobs, {len(air.transactions)} CICS transactions")
    click.echo(f"  Saved AIR model to {model_file}")
    click.echo(f"  Saved discovery report to {report_file}")


@main.command()
@click.argument("app_dir", default="./app")
@click.option("--clean", is_flag=True, help="Clean generated and build artifacts before building (default behavior)")
@click.option("--no-ai", is_flag=True, help="Disable AI assistance for unresolved mappings")
@click.option("--keep-intermediates", is_flag=True, help="Keep disposable compiler intermediates after build")
@click.option("--folder-scan", is_flag=True, help="Classify by folder and normalize missing/wrong extensions in-place")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def build(app_dir, clean, no_ai, keep_intermediates, folder_scan, config_path):
    """Build one application directory with GnuCOBOL. Does not merge sibling applications."""
    base_dir = _base_dir_for_config(config_path)
    source_path = Path(app_dir)
    if not source_path.is_absolute():
        source_path = (base_dir / source_path).resolve()
    if not source_path.exists():
        click.echo(f"Error: Application directory '{app_dir}' not found.", err=True)
        raise SystemExit(1)
    _require_single_application(source_path)

    cfg = _load_config(config_path)
    if folder_scan:
        cfg.application.folder_scan = True
    # Always rescan/refresh inventory and model for deterministic rebuilds (M1)
    click.echo(f"Scanning {app_dir}...")
    app_id = ConfigManager.resolve_application_id(cfg, source_root=source_path)
    engine = DiscoveryEngine(source_path, cfg, application_id=app_id)
    air = engine.discover()
    model_file = _model_path(base_dir)
    model_file.parent.mkdir(exist_ok=True)
    with open(model_file, "w", encoding="utf-8") as fp:
        fp.write(air.model_dump_json(indent=2))

    # Ensure DB schema/init (without deleting persistent data)
    resolved_db = _resolved_db_path(cfg, base_dir, source_root=source_path)
    _warn_legacy_db(base_dir, resolved_db)
    try:
        from omf.runtime.database.provider import get_database_provider
        get_database_provider(cfg.database, base_dir=base_dir, db_path=resolved_db).connect()
    except Exception as e:
        click.echo(f"Warning: Database initialization/check failed: {e}")

    click.echo(f"Building '{source_path.name}'...")
    builder = BuildEngine(air, cfg, base_dir=base_dir, no_ai=no_ai, keep_intermediates=keep_intermediates)
    try:
        manifest = builder.build()
    except RuntimeError as exc:
        click.echo(f"Build failed: {exc}", err=True)
        raise SystemExit(1)

    compiled_cnt = len(manifest.get("compiled_programs", {}))
    failed_cnt = len(manifest.get("failed_programs", {}))

    click.echo(f"\nBuild complete in {manifest.get('duration_seconds', 0)}s:")
    click.echo(f"  Successfully compiled: {compiled_cnt} programs")
    if failed_cnt > 0:
        click.echo(f"  Failed / Dialect gap: {failed_cnt} programs")
        for p, err in list(manifest["failed_programs"].items())[:10]:
            err_line = _first_compiler_error(err)
            click.echo(f"    - {p}: {err_line}")
    if manifest.get("sql_build_blocked"):
        click.echo(
            f"  SQL compatibility: build reported unsupported SQL ({manifest.get('sql_unsupported_count', 0)}). "
            f"See {cfg.paths.reports}/sql-compatibility.(json|md) or use diagnostic mode per config."
        )
    unresolved = len(manifest.get("unresolved_constructs", []) or [])
    not_run = len(manifest.get("not_run_constructs", []) or [])
    if unresolved:
        click.echo(f"  Unresolved constructs: {unresolved} (see build-manifest.json)")
    if not_run:
        click.echo(f"  Not-run/unsupported:   {not_run} (see build-manifest.json)")
    if manifest.get("sql_build_blocked"):
        click.echo("  SQL compatibility: BLOCKED (see .omf/reports/sql-compatibility.md)")
    click.echo(f"  Build manifest: {cfg.paths.build}/build-manifest.json")
    click.echo(f"  Reports: {cfg.paths.reports}/ (preprocess-report.json, sql-compatibility.*)")
    if manifest.get("mapping_blocked"):
        label = "Mapping blocked" if manifest.get("ai_requested_for_unresolved") else "Unresolved mapping gap"
        click.echo(f"  {label}: {manifest.get('mapping_blocked_reason')}")
        click.echo(f"  Unresolved constructs: {len(manifest.get('unresolved_constructs') or [])}")
    click.echo(f"  Preprocess: {manifest.get('preprocess_mechanism')} (ABI {manifest.get('abi_version')})")
    click.echo(f"  Source immutability: {manifest.get('source_immutability')}")
    not_run = manifest.get("not_run_constructs") or []
    if not_run:
        click.echo(f"  Not run: {len(not_run)} construct(s)")
    if (
        manifest.get("sql_build_blocked")
        or manifest.get("mapping_blocked")
        or failed_cnt
        or not_run
    ):
        raise SystemExit(1)


@main.group("data")
def data_group():
    """Dataset commands for the current source root."""
    pass


@data_group.command("load")
@click.argument("app_dir", default="./app")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def data_load(app_dir, config_path):
    """Load discovered datasets for one application. Unmatched datasets are reported."""
    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.datasets.loader import load_discovered_datasets
    from omf.runtime.datasets.manager import DatasetManager

    base_dir = _base_dir_for_config(config_path)
    source_path = Path(app_dir)
    if not source_path.is_absolute():
        source_path = (base_dir / source_path).resolve()
    if not source_path.exists():
        click.echo(f"Error: Application directory '{app_dir}' not found.", err=True)
        raise SystemExit(1)
    _require_single_application(source_path)
    cfg = _load_config(config_path)
    app_id = ConfigManager.resolve_application_id(cfg, source_root=source_path)
    air = DiscoveryEngine(source_path, cfg, application_id=app_id).discover()
    db_path = _resolved_db_path(cfg, base_dir, source_root=source_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)
    result = load_discovered_datasets(
        air,
        DatasetManager(db),
        encoding_profile=cfg.services.vsam.encoding_profile,
    )
    click.echo(f"Loaded {len(result['loaded'])} VSAM/PS dataset(s)")
    for item in result["loaded"]:
        click.echo(f"  {item['dataset']}: {item['records']} record(s)")
    db2_count = len(getattr(air, "db2_tables", {}) or {})
    if len(result["loaded"]) == 0 and db2_count:
        click.echo(
            f"Note: no VSAM/PS datasets were loaded (expected when the app is DB2-backed). "
            f"Discovered {db2_count} DB2 table(s) — use `omf db apply-ddl {app_dir}` to provision SQLite schema."
        )
    elif len(result["loaded"]) == 0:
        click.echo(
            "Note: `omf data load` only loads VSAM/PS datasets from LISTCAT/catalog + flat data files. "
            "DB2 schema/data use `omf db apply-ddl` (and evidenced seed jobs), not this command."
        )
    if result["unmatched"]:
        # Classify library members vs probable data names for clearer UX
        library_tokens = (
            "BIND", "BMS", "CBL", "COB", "COPY", "CPY", "JCL", "LOADLIB", "PROC",
            "OBJ", "LNK", "MAPLIB", "SOURCE", "INCLUDE",
        )
        library_members = []
        other_unmatched = []
        for name in result["unmatched"]:
            upper = str(name).upper()
            if any(tok in upper for tok in library_tokens):
                library_members.append(name)
            else:
                other_unmatched.append(name)
        if library_members:
            click.echo(f"Unmatched library/source members (not loadable data): {len(library_members)}")
            for name in library_members:
                click.echo(f"  {name}")
        if other_unmatched:
            click.echo(f"Unmatched datasets: {len(other_unmatched)}")
            for name in other_unmatched:
                click.echo(f"  {name}")
    if result["not_loaded"]:
        click.echo(f"Not loaded: {len(result['not_loaded'])}")
        for item in result["not_loaded"]:
            click.echo(f"  {item['dataset']}: {item['reason']}")
        raise SystemExit(1)


@main.command()
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def jobs(config_path):
    """List discovered JCL batch jobs."""
    base_dir = _base_dir_for_config(config_path)
    model_file = _model_path(base_dir)
    if not model_file.exists():
        click.echo("No discovery model found. Run 'omf scan ./app' first.")
        return

    with open(model_file, "r", encoding="utf-8") as fp:
        data = json.load(fp)

    jobs_dict = data.get("jobs", {})
    click.echo(f"Discovered JCL Jobs ({len(jobs_dict)}):")
    for jname, jinfo in sorted(jobs_dict.items()):
        steps = jinfo.get("steps", [])
        src = Path(jinfo.get("source_file", "")).name
        click.echo(f"  {jname:<12} | Steps: {len(steps):<2} | File: {src}")


@main.command()
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def transactions(config_path):
    """List discovered CICS online transactions."""
    base_dir = _base_dir_for_config(config_path)
    model_file = _model_path(base_dir)
    if not model_file.exists():
        click.echo("No discovery model found. Run 'omf scan ./app' first.")
        return

    with open(model_file, "r", encoding="utf-8") as fp:
        data = json.load(fp)

    tx_dict = data.get("transactions", {})
    click.echo(f"Discovered CICS Transactions ({len(tx_dict)}):")
    for tx_id, tx_info in sorted(tx_dict.items()):
        pgm = tx_info.get("program_name", "")
        grp = tx_info.get("group", "")
        click.echo(f"  {tx_id:<8} -> {pgm:<10} (Group: {grp})")


@main.command()
@click.option("--config", "config_path", default=None, help="Path to config file")
def doctor(config_path):
    """Check required system tools and dependencies."""
    import subprocess

    cfg = _load_config(config_path)
    base_dir = _base_dir_for_config(config_path)
    click.echo("OMF Environment Doctor Check:")
    click.echo("-" * 40)

    cobc_bin = shutil.which("cobc")
    if cobc_bin:
        res = subprocess.run([cobc_bin, "--version"], capture_output=True, text=True, encoding="utf-8", errors="backslashreplace")
        first_line = res.stdout.splitlines()[0] if res.stdout else "GnuCOBOL"
        click.echo(f" [OK] COBOL Compiler: {cobc_bin} ({first_line})")
    else:
        click.echo(" [FAIL] COBOL Compiler (cobc) not found in PATH!")

    cc_bin = shutil.which("gcc") or shutil.which("clang") or shutil.which("cc")
    if cc_bin:
        click.echo(f" [OK] C Compiler: {cc_bin}")
    else:
        click.echo(" [FAIL] C compiler (gcc/clang/cc) not found!")

    sql_bin = shutil.which("sqlite3")
    if sql_bin:
        click.echo(f" [OK] SQLite CLI: {sql_bin}")
    else:
        click.echo(" [WARN] sqlite3 CLI not found in PATH (Python sqlite3 will still work)")

    # Config summary
    db_path = _resolved_db_path(cfg, base_dir)
    host, port = ConfigManager.resolve_cics_endpoint(cfg)
    click.echo(f" [OK] Resolved DB path: {db_path}")
    click.echo(f" [OK] CICS endpoint: {host}:{port} (mode={cfg.services.cics.mode})")

    from omf.preproc.gnucobol import select_mechanism
    from omf.runtime.terminal.keymap import legend

    choice = select_mechanism(cfg.compiler.preprocess_mode)
    cap = choice.get("capability") or {}
    if cap.get("external_hook"):
        click.echo(f" [OK] GnuCOBOL external preprocessor hook: {cap.get('hook_flag')}")
    else:
        click.echo(" [INFO] GnuCOBOL external preprocessor hook: not available")
        click.echo(f"        {cap.get('detail')}")
    click.echo(f" [OK] Selected preprocess mechanism: {choice.get('mechanism')}")
    if choice.get("fallback"):
        click.echo(" [WARN] compiler.preprocess_mode=hook requested but hook is unavailable; staging will be used.")

    cache_path = ConfigManager.resolve_mapper_cache_path(cfg, base_dir)
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        probe = cache_path.parent / ".omf-cache-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        click.echo(f" [OK] Keyword-mapper cache: {cache_path} (writable, not removed by omf clean)")
    except Exception as exc:
        click.echo(f" [FAIL] Keyword-mapper cache not writable: {cache_path} ({exc})")

    key_set = bool(os.environ.get(cfg.ai.api_key_env or "OMF_AI_API_KEY"))
    ai_configured = bool(key_set or (cfg.ai.provider == "cli-agent" and (cfg.ai.cli_agent.executable or "")))
    if not cfg.ai.enabled:
        ai_state = "disabled (optional; deterministic builds do not require AI)"
    elif ai_configured:
        ai_state = "enabled and configured"
    else:
        ai_state = "enabled but not configured"
    click.echo(
        f" [INFO] AI provider={cfg.ai.provider} model={cfg.ai.model or '(provider default)'} "
        f"state={ai_state} key_env={cfg.ai.api_key_env} key_set={key_set}"
    )
    if cfg.ai.enabled and not ai_configured:
        click.echo(
            " [WARN] AI-assisted unresolved-mapping is enabled but not configured. Export "
            f"{cfg.ai.api_key_env or 'OMF_AI_API_KEY'} (never stored in reports) "
            "or configure a CLI agent. Deterministic constructs still build without AI."
        )
    click.echo(f" [OK] Keymap: {legend(cfg.terminal.keymap, profile=cfg.terminal.keymap_profile)}")

    validation = ConfigManager.validate_config(cfg)
    if validation.get("ok"):
        click.echo(" [OK] Configuration validation passed")
    else:
        for issue in validation.get("issues", []):
            click.echo(f" [FAIL] Config: {issue}")
    for warn in validation.get("warnings", []):
        click.echo(f" [WARN] Config: {warn}")

    click.echo("-" * 40)
    click.echo("Doctor check complete.")


@main.group()
def run():
    """Run batch jobs or transactions."""
    pass


@run.command("job")
@click.argument("job_name", required=False)
@click.option("--file", "-f", help="Path to JCL file to execute")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def run_job_cmd(job_name, file, config_path):
    """Execute an MVS batch job by name or JCL file."""
    from omf.discovery.jcl.parser import JclParser
    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.datasets.manager import DatasetManager
    from omf.runtime.jes.executor import JesJobExecutor

    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)

    air = None
    model_file = _model_path(base_dir)
    if model_file.is_file():
        air = _load_air(base_dir)

    target_job = None
    if file:
        fpath = Path(file)
        if not fpath.is_absolute():
            fpath = (base_dir / fpath).resolve()
        if not fpath.is_file():
            click.echo(f"Error: JCL file '{file}' not found.", err=True)
            return
        jobs_found, _ = JclParser.parse_file(str(fpath))
        if not jobs_found:
            click.echo(f"Error: No JOB card found in '{file}'.", err=True)
            return
        target_job = jobs_found[0]
    elif job_name:
        if not air or job_name.upper() not in air.jobs:
            click.echo(f"Error: Job '{job_name}' not found in discovery model. Run 'omf scan ./app' first.", err=True)
            return
        target_job = air.jobs[job_name.upper()]
    else:
        click.echo("Usage: omf run job <JOB_NAME> or omf run job --file <PATH>")
        return

    source_root = air.source_root if air else cfg.application.source_root
    _require_single_application(Path(source_root))
    db_path = _resolved_db_path(cfg, base_dir, source_root=source_root)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _warn_legacy_db(base_dir, db_path)
    db = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)
    ds_mgr = DatasetManager(db)

    click.echo(f"Submitting job '{target_job.job_name}' to JES execution queue...")
    executor = JesJobExecutor(ds_mgr, air=air, base_dir=base_dir, spool_dir=ConfigManager.resolve_path(base_dir, cfg.paths.spool), config=cfg)
    res = executor.run_job(target_job)

    cc = res["max_return_code"]
    status_str = f"[CC {cc:04d}] {res['status']}"
    click.echo(f"Job '{target_job.job_name}' finished: {status_str}")
    click.echo(f"  Job ID: {res['job_id']}")
    from omf.runtime.jes.spool import format_job_result_sysout

    click.echo("")
    click.echo(format_job_result_sysout(res))
    for s in res["steps"]:
        click.echo(f"  Step {s['step_name']:<8} | Program: {s['program']:<8} | CC: {s['return_code']:04d} | Duration: {s['duration_seconds']}s")
    click.echo(f"  Spool Output: {cfg.paths.spool}/{res['job_id']}/")
    from omf.runtime.report import build_run_report, write_run_report

    report = build_run_report(
        run_id=res["job_id"],
        source_root=str(source_root),
        application_id=air.application_id if air else cfg.application.name,
        records=[],
        codes=res.get("ran_codes") or [],
        not_run=res.get("not_run") or [],
    )
    report_path = write_run_report(base_dir, report)
    click.echo(f"  Run report: {report_path}")
    if res.get("not_run") or cc >= 8:
        raise SystemExit(1)


@run.command("transaction")
@click.argument("trans_id")
@click.option("--input-hex", default="", help="Hex-encoded RECEIVE MAP buffer")
@click.option("--commarea-hex", default="", help="Hex-encoded COMMAREA to set before execution")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def run_transaction_cmd(trans_id, input_hex, commarea_hex, config_path):
    """Execute one CICS transaction and write a local mimic run report."""
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.datasets.manager import DatasetManager
    from omf.runtime.report import build_run_report, new_run_id, write_run_report

    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)
    model_file = _model_path(base_dir)
    if not model_file.is_file():
        click.echo("Error: Application not scanned. Run 'omf scan' on one application directory first.", err=True)
        raise SystemExit(1)
    air = _load_air(base_dir)
    _require_single_application(Path(air.source_root))
    db_path = _resolved_db_path(cfg, base_dir, source_root=air.source_root)
    db = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)
    host = CicsHost(
        air,
        DatasetManager(db),
        build_dir=ConfigManager.resolve_path(base_dir, cfg.paths.build),
        base_dir=base_dir,
        config=cfg,
        port=0,
    )
    session = host._get_or_create_session("cli")
    if input_hex:
        try:
            input_data = bytes.fromhex(input_hex)
        except Exception:
            click.echo("Error: --input-hex is not valid hexadecimal.", err=True)
            raise SystemExit(1)
        host._set_input_state(session, input_data, map_name="", mapset_name="", consumed=False, source="map")
    if commarea_hex:
        try:
            session.commarea = bytes.fromhex(commarea_hex)
        except Exception:
            click.echo("Error: --commarea-hex is not valid hexadecimal.", err=True)
            raise SystemExit(1)
    host.start()
    try:
        result = host.execute_transaction_for_session("cli", trans_id.upper())
    finally:
        host.stop()
    state = result.get("state") or {}
    report = build_run_report(
        run_id=new_run_id(),
        source_root=air.source_root,
        application_id=air.application_id,
        screens=state.get("ran_screens") or [],
        records=state.get("ran_records") or [],
        codes=state.get("ran_codes") or [],
        not_run=state.get("not_run") or [],
    )
    report_path = write_run_report(base_dir, report)
    click.echo(f"Transaction '{trans_id.upper()}' report: {report_path}")
    comm_hex = state.get("commarea_hex") or ""
    if comm_hex:
        click.echo(f"  COMMAREA (hex): {comm_hex}")
        try:
            comm_txt = bytes.fromhex(comm_hex).decode("latin-1", errors="replace")
            click.echo(f"  COMMAREA (text): {comm_txt}")
        except Exception:
            pass
    if result.get("error") or state.get("not_run"):
        if result.get("error"):
            click.echo(result["error"], err=True)
        raise SystemExit(1)


@main.command()
@click.option("--host", default=None, help="Host interface to bind (overrides config)")
@click.option("--port", default=None, type=int, help="Port to listen for CICS calls (overrides config)")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def serve(host, port, config_path):
    """Start CICS transaction host server."""
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.datasets.manager import DatasetManager

    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)
    model_file = _model_path(base_dir)
    if not model_file.is_file():
        click.echo("Error: Application not scanned. Run 'omf scan ./app' first.", err=True)
        return

    air = _load_air(base_dir)
    db_path = _resolved_db_path(cfg, base_dir, source_root=air.source_root)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _warn_legacy_db(base_dir, db_path)
    db = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)
    ds_mgr = DatasetManager(db)

    bind_host, bind_port = ConfigManager.resolve_cics_endpoint(cfg, host_override=host, port_override=port)
    build_dir = ConfigManager.resolve_path(base_dir, cfg.paths.build)
    cur_lib = os.environ.get("COB_LIBRARY_PATH", "")
    lib_parts = [p for p in cur_lib.split(os.pathsep) if p]
    build_str = str(build_dir)
    if build_str not in lib_parts:
        os.environ["COB_LIBRARY_PATH"] = os.pathsep.join([build_str] + lib_parts) if lib_parts else build_str
    from omf.runtime.jes.executor import JesJobExecutor
    from omf.runtime.jes.spool import format_job_result_sysout
    from omf.discovery.jcl.parser import JclParser

    spool_dir = ConfigManager.resolve_path(base_dir, cfg.paths.spool)
    jes_executor = JesJobExecutor(
        ds_mgr, air=air, base_dir=base_dir, build_dir=build_dir, spool_dir=spool_dir
    )

    def _submit_intrdr_jcl(jcl_text: str) -> None:
        """Submit a full JCL stream written to the JOBS/INREADER TDQ."""
        text = (jcl_text or "").strip("\n")
        if not text.strip():
            return
        jobs, _procs = JclParser.parse_text(text, source_name="<JOBS>")
        if not jobs:
            click.echo("[OMF-JES] JOBS TDQ submit ignored: no JOB card found", err=True)
            return
        for job in jobs:
            click.echo(f"[OMF-JES] Submitting internal-reader job '{job.job_name}'...")
            res = jes_executor.run_job(job)
            click.echo(format_job_result_sysout(res))

    host_server = CicsHost(
        air,
        ds_mgr,
        host=bind_host,
        port=bind_port,
        build_dir=build_dir,
        base_dir=base_dir,
        config=cfg,
        jes_submit_callback=_submit_intrdr_jcl,
    )

    try:
        bound_port = host_server.start()
    except OSError as e:
        click.echo(
            f"Error: Failed to start CICS host on {bind_host}:{bind_port}: {e}. "
            f"Check if another server is running or choose a different configured port.",
            err=True,
        )
        return

    click.echo(f"OMF CICS Host started on {bind_host}:{bound_port} (mode={cfg.services.cics.mode})")
    click.echo("Terminals should connect as clients to this endpoint. Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        host_server.stop()
        click.echo("\nCICS Host stopped.")


@main.command()
@click.option("--transaction", "-t", default=None, help="Initial CICS transaction ID to invoke")
@click.option("--host", default=None, help="CICS host to connect to (overrides config)")
@click.option("--port", default=None, type=int, help="CICS host port (overrides config)")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def terminal(transaction, host, port, config_path):
    """Launch interactive 3270 full-screen terminal session."""
    from omf.runtime.terminal.app import Terminal3270App

    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)
    model_file = _model_path(base_dir)
    if not model_file.is_file():
        click.echo("Error: Application not scanned. Run 'omf scan ./app' first.", err=True)
        return

    air = _load_air(base_dir)
    mode = (cfg.services.cics.mode or "server").lower()
    if mode == "server":
        # Pure client mode: do not start/bind local host port
        pass
    elif mode != "embedded":
        mode = "server"

    app = Terminal3270App(
        air,
        initial_trans=transaction,
        base_dir=base_dir,
        config=cfg,
        host=host,
        port=port,
        mode=mode,
    )
    app.run()


@main.group("db")
def db_group():
    """Database lifecycle commands."""
    pass


@db_group.command("init")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def db_init(config_path):
    """Initialize application database schema and metadata tables."""
    from omf.runtime.database.provider import get_database_provider

    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)
    air_source = None
    if _model_path(base_dir).exists():
        try:
            air_source = _load_air(base_dir).source_root
        except Exception:
            air_source = None
    db_path = _resolved_db_path(cfg, base_dir, source_root=air_source)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _warn_legacy_db(base_dir, db_path)
    provider = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)
    provider.connect()
    click.echo(f"Initialized database: {db_path}")


@db_group.command("apply-ddl")
@click.argument("app_dir", default="./app")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def db_apply_ddl(app_dir, config_path):
    """Apply discovered DB2 CREATE TABLE/INDEX artifacts into the local SQLite runtime.

    Discovers evidenced DDL (.sql/.ddl), DCLGEN DECLARE TABLE, and CREATE TABLE
    embedded in setup/install JCL. Does not invent seed data — tables may be empty.
    """
    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.sql.ddl import apply_discovered_ddl

    base_dir = _base_dir_for_config(config_path)
    source_path = Path(app_dir)
    if not source_path.is_absolute():
        source_path = (base_dir / source_path).resolve()
    if not source_path.exists():
        click.echo(f"Error: Application directory '{app_dir}' not found.", err=True)
        raise SystemExit(1)
    _require_single_application(source_path)
    cfg = _load_config(config_path)
    app_id = ConfigManager.resolve_application_id(cfg, source_root=source_path)
    air = DiscoveryEngine(source_path, cfg, application_id=app_id).discover()
    tables = getattr(air, "db2_tables", {}) or {}
    if not tables:
        click.echo("No DB2 tables discovered (no .sql/.ddl/DCLGEN/JCL CREATE TABLE artifacts).")
        raise SystemExit(0)
    db_path = _resolved_db_path(cfg, base_dir, source_root=source_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)
    applied, skipped = apply_discovered_ddl(db, tables)
    click.echo(f"Applied {len(applied)} table(s) into {db_path}")
    for name in applied:
        click.echo(f"  {name}")
    if skipped:
        click.echo(f"Skipped/compat: {len(skipped)}")
        for item in skipped:
            click.echo(f"  {item.get('statement')}: {item.get('reason')}")
    click.echo(
        "Note: schema only — seed rows require evidenced jobs/programs (e.g. BANKDATA), "
        "not invented data."
    )


@db_group.command("provision")
@click.argument("app_dir", default="./app")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
@click.option(
    "--run-seed/--no-run-seed",
    default=False,
    help="Attempt to run evidenced seed programs (e.g. BANKDATA) if compiled binaries exist",
)
def db_provision(app_dir, config_path, run_seed):
    """Provision local SQLite from evidenced DB2 DDL, then report/run evidenced seed programs.

    Never invents business rows. past-app-f typically gets empty tables (DDL only).
    CBSA apps may evidence BANKDATA PARM in setup JCL for programmatic seeding.
    """
    import os
    import subprocess

    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.sql.provision import (
        discover_evidenced_seed_programs,
        format_seed_instructions,
        provision_schema,
    )

    base_dir = _base_dir_for_config(config_path)
    source_path = Path(app_dir)
    if not source_path.is_absolute():
        source_path = (base_dir / source_path).resolve()
    if not source_path.exists():
        click.echo(f"Error: Application directory '{app_dir}' not found.", err=True)
        raise SystemExit(1)
    _require_single_application(source_path)
    cfg = _load_config(config_path)
    app_id = ConfigManager.resolve_application_id(cfg, source_root=source_path)
    air = DiscoveryEngine(source_path, cfg, application_id=app_id).discover()
    tables = getattr(air, "db2_tables", {}) or {}
    db_path = _resolved_db_path(cfg, base_dir, source_root=source_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)

    if tables:
        applied, skipped = provision_schema(db, tables)
        click.echo(f"Applied {len(applied)} table(s) into {db_path}")
        for name in applied:
            click.echo(f"  {name}")
        if skipped:
            click.echo(f"Skipped/compat: {len(skipped)}")
            for item in skipped:
                click.echo(f"  {item.get('statement')}: {item.get('reason')}")
    else:
        click.echo("No DB2 tables discovered; schema step skipped.")

    seeds = discover_evidenced_seed_programs(source_path)
    build_dir = ConfigManager.resolve_path(base_dir, cfg.paths.build)
    built = []
    if build_dir.is_dir():
        for p in build_dir.iterdir():
            name = p.name
            if name.endswith(".so"):
                built.append(name[:-3])
            elif p.is_file() and os.access(p, os.X_OK):
                built.append(name)
    click.echo(format_seed_instructions(seeds, built=built))

    if run_seed and seeds:
        from omf.runtime.cics.host import CicsHost
        from omf.runtime.datasets.manager import DatasetManager

        cobc = shutil.which("cobc") or "cobc"
        # BANKDATA CALL 'OMFSQL' talks TCP to CicsHost (same path as online). Start an
        # ephemeral listener on an ephemeral port so seed works without a prior `omf serve`.
        seed_host = CicsHost(
            air,
            DatasetManager(db),
            host="127.0.0.1",
            port=0,
            build_dir=build_dir,
            base_dir=base_dir,
            config=cfg,
        )
        try:
            bound_port = seed_host.start()
            click.echo(f"Seed CICS host listening on 127.0.0.1:{bound_port}")
            for s in seeds:
                pgm = s["program"]
                parm = s["parm"]
                mod = build_dir / f"{pgm}.so"
                dylib = build_dir / f"{pgm}.dylib"
                exe = build_dir / pgm
                if not mod.is_file() and not dylib.is_file() and not exe.is_file():
                    click.echo(f"Skip seed {pgm}: not built under {build_dir}")
                    continue
                env = os.environ.copy()
                env["OMF_CICS_PORT"] = str(bound_port)
                lib_path = str(build_dir.resolve())
                for key in ("COB_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH"):
                    prev = env.get(key, "")
                    env[key] = lib_path if not prev else f"{lib_path}{os.pathsep}{prev}"
                # IBM batch PARM is a halfword length + text. Direct cobcrun argv does not
                # populate PROCEDURE DIVISION USING PARM-BUFFER, so use a tiny trampoline.
                safe_parm = parm.replace("'", "''")
                tramp_src = build_dir / f"_OMF_SEED_{pgm}.cbl"
                tramp_bin = build_dir / f"_OMF_SEED_{pgm}"
                tramp_src.write_text(
                    "       IDENTIFICATION DIVISION.\n"
                    f"       PROGRAM-ID. OMFSEED{pgm[:4]}.\n"
                    "       DATA DIVISION.\n"
                    "       WORKING-STORAGE SECTION.\n"
                    "       01  PARM-BUFFER.\n"
                    "           05 PARM-LENGTH PIC 9(4) BINARY.\n"
                    "           05 PARM        PIC X(256).\n"
                    "       PROCEDURE DIVISION.\n"
                    f"           MOVE '{safe_parm}' TO PARM\n"
                    f"           MOVE {len(parm)} TO PARM-LENGTH\n"
                    f"           CALL '{pgm}' USING PARM-BUFFER\n"
                    "           MOVE RETURN-CODE TO RETURN-CODE\n"
                    "           STOP RUN.\n",
                    encoding="utf-8",
                )
                compile_cmd = [
                    cobc,
                    "-x",
                    "-free",
                    f"-L{build_dir}",
                    f"-I{build_dir}",
                    str(tramp_src),
                    "-o",
                    str(tramp_bin),
                ]
                click.echo(f"Building seed trampoline for {pgm} PARM('{parm}')")
                cres = subprocess.run(compile_cmd, capture_output=True, cwd=str(build_dir), env=env)
                if cres.returncode != 0:
                    click.echo(cres.stderr.decode("latin-1", errors="replace").rstrip(), err=True)
                    raise SystemExit(cres.returncode)
                cmd = [str(tramp_bin)]
                click.echo(f"Running evidenced seed: {' '.join(cmd)} (cwd={build_dir})")
                res = subprocess.run(cmd, capture_output=True, cwd=str(build_dir), env=env)
                out = res.stdout.decode("latin-1", errors="replace")
                err = res.stderr.decode("latin-1", errors="replace")
                if out.strip():
                    click.echo(out.rstrip())
                if err.strip():
                    click.echo(err.rstrip(), err=True)
                click.echo(f"  {pgm} exit={res.returncode}")
                if res.returncode != 0:
                    # BANKDATA signals hard failure with RETURN-CODE 12. GnuCOBOL
                    # often exits 114 after a successful GOBACK from a dynamically
                    # CALLed module even when seeding completed.
                    if res.returncode == 12:
                        raise SystemExit(res.returncode)
                    click.echo(
                        f"Warning: {pgm} exited {res.returncode} "
                        f"(continuing; BANKDATA hard-fails with 12)",
                        err=True,
                    )
        finally:
            seed_host.stop()


@db_group.command("reset")
@click.option("--yes", is_flag=True, help="Confirm destructive reset")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def db_reset(yes, config_path):
    """Reset application database contents (destructive, requires confirmation)."""
    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)
    air_source = None
    if _model_path(base_dir).exists():
        try:
            air_source = _load_air(base_dir).source_root
        except Exception:
            air_source = None
    db_path = _resolved_db_path(cfg, base_dir, source_root=air_source)
    if not yes:
        click.confirm(f"This will delete runtime database contents at {db_path}. Continue?", abort=True)
    if db_path.exists():
        db_path.unlink()
    # Recreate schema
    from omf.runtime.database.provider import get_database_provider
    provider = get_database_provider(cfg.database, base_dir=base_dir, db_path=db_path)
    provider.connect()
    click.echo(f"Reset database: {db_path}")


@main.group("cache")
def cache_group():
    """Mapper cache commands. Project clean does not delete this cache."""
    pass


@cache_group.command("clear-mapper")
@click.option("--yes", is_flag=True, help="Confirm cache clear without prompting")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def cache_clear_mapper(yes, config_path):
    """Clear the keyword-mapper cache (global by default)."""
    from omf.ai.cache import KeywordMapperCache

    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)
    cache_path = ConfigManager.resolve_mapper_cache_path(cfg, base_dir)
    if not yes:
        click.confirm(f"Delete keyword-mapper cache entries at {cache_path}?", abort=True)
    removed = KeywordMapperCache(cache_path).clear()
    click.echo(f"Cleared {removed} mapper cache entries at {cache_path}")


@main.command("clean")
@click.option("--generated", "clean_generated", is_flag=True, help="Remove generated source and compiled artifacts only")
@click.option("--spool", "clean_spool", is_flag=True, help="Remove spool output")
@click.option("--temp", "clean_temp", is_flag=True, help="Remove temporary runtime data (reports/temp caches)")
@click.option("--all-runtime", "clean_all_runtime", is_flag=True, help="Remove generated, spool, and temporary runtime data (not persistent DB)")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def clean_cmd(clean_generated, clean_spool, clean_temp, clean_all_runtime, config_path):
    """Clean OMF artifacts. Persistent application data is never removed."""
    base_dir = _base_dir_for_config(config_path)
    cfg = _load_config(config_path)
    if not any([clean_generated, clean_spool, clean_temp, clean_all_runtime]):
        clean_generated = True

    targets = []
    if clean_generated or clean_all_runtime:
        targets.extend([
            ConfigManager.resolve_path(base_dir, cfg.paths.generated),
            ConfigManager.resolve_path(base_dir, cfg.paths.build),
        ])
    if clean_spool or clean_all_runtime:
        targets.append(ConfigManager.resolve_path(base_dir, cfg.paths.spool))
    if clean_temp or clean_all_runtime:
        targets.append(ConfigManager.resolve_path(base_dir, cfg.paths.reports))

    for t in targets:
        if t.exists():
            shutil.rmtree(t, ignore_errors=True)
            click.echo(f"Removed: {t}")


@main.group("config")
def config_group():
    """Configuration commands."""
    pass


@config_group.command("validate")
@click.option("--config", "config_path", default=None, help="Path to omf.toml")
def config_validate(config_path):
    """Validate omf.toml configuration and report issues/warnings."""
    try:
        cfg = _load_config(config_path)
    except Exception as e:
        click.echo(f"Invalid configuration: {e}", err=True)
        raise SystemExit(1)

    result = ConfigManager.validate_config(cfg)
    if result.get("issues"):
        for i in result["issues"]:
            click.echo(f"ERROR: {i}")
    if result.get("warnings"):
        for w in result["warnings"]:
            click.echo(f"WARNING: {w}")
    if result.get("ok"):
        click.echo("Configuration is valid.")
    else:
        raise SystemExit(1)
