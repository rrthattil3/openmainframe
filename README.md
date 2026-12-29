# OpenMainframe (OMF)

OMF lets you scan, build, and run mainframe-style apps (COBOL, JCL, CICS, BMS, VSAM, DB2/SQL) on a normal computer (macOS, Linux, Windows).

It is for checking business logic during migration. It is **not** a full mainframe replacement.

## What OMF does

- Scans source files and builds an app model (`.omf/application-model.json`).
- Preprocesses `EXEC CICS/SQL/DLI/MQ` calls into OMF runtime calls in temporary/intermediate build files (your app source is not changed).
- Compiles COBOL with GnuCOBOL.
- Runs batch JCL jobs and a local CICS/3270 terminal flow.
- Uses SQLite by default (no DB setup needed). PostgreSQL/MySQL/ODBC can be configured.

## Requirements

- Python 3.9+
- GnuCOBOL 3.2+ (`cobc`, `cobcrun`)
- C compiler (`clang` or `gcc`)
- SQLite 3 (usually already included with Python)

### Install prerequisites

macOS:
```bash
brew install gnucobol sqlite
```

Ubuntu/Debian:
```bash
sudo apt-get update
sudo apt-get install -y gnucobol libcob4-dev gcc make sqlite3
```

Optional (only if your app uses these):
- **SAS (`.sas` / SAS JCL steps):** install [OpenSAS](https://github.com/kirha-ai/opensas) and make `opensas` available on PATH, or set `[tools] opensas = "/path/to/opensas"` in `omf.toml`.
- **Easytrieve (`.ezt`):** OMF includes a built-in Easytrieve interpreter (common subset). Unsupported statements return an explicit error (so you can extend support). Optional: set `[tools] easytrieve = "/path/to/runner"` to use an external runner instead.
- **REXX (`.rexx` / REXX scripts):** install a free REXX interpreter such as [Regina REXX](https://regina-rexx.sourceforge.io/) and set `[tools] rexx = "rexx"` (or `regina`) if needed.

## Install OMF

```bash
git clone <repo-url> openmainframe
cd openmainframe
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
omf doctor
```

## Run CardDemo (example)

If you don't have the app locally:
```bash
git clone https://github.com/aws-samples/aws-mainframe-modernization-carddemo.git app
```

Scan and build:
```bash
omf scan app
omf build app
```

Run batch jobs:
```bash
omf jobs
omf run job <JOBNAME>
# or
omf run job --file <path-to-job.jcl>
```

Run CICS / terminal:
```bash
omf serve --port 29876
omf terminal
```

## Common commands

```bash
omf scan ./app
omf build ./app
omf build ./app --keep-intermediates
omf scan ./app --folder-scan          # classify/rename by mainframe folder names
omf build ./app --folder-scan
omf jobs
omf run job <JOBNAME>
omf serve --port 29876
omf terminal
```

Notes:
- `omf scan` creates `.omf/application-model.json` and `.omf/discovery-report.md`.
- `omf build` creates build files in `.omf/build/` and reports in `.omf/reports/`.
- Your original app source files are not modified by build (except `--folder-scan`, which renames extensionless files by folder mapping when you explicitly enable it).
- SAS steps: configure `[tools] opensas = "opensas"` (OpenSAS binary). JCL SAS steps (or `.sas` program steps) run via OpenSAS; unsupported SAS features return an explicit error (OpenSAS exit code 2).
- Easytrieve (`.ezt`) runs with a built-in OMF interpreter (common subset). Unsupported statements fail with an explicit error. Optional: `[tools] easytrieve` can point to an external runner.
- REXX (`.rexx`/`.rex`) runs via a configured REXX interpreter (e.g. Regina REXX: `[tools] rexx = "rexx"`).
- External tool timeout is configurable with `[tools] timeout_seconds` (default 120s).

## Host assembler adapters (regular OS)

Some apps call assembler routines. On a regular OS (macOS/Linux/Windows), OMF does not run HLASM. It runs a matching C adapter module with the same name/symbol.

- Built-in system adapters (IBM-style interfaces like CEE* / DSNTIAC / CBLTDLI support) are in `src/omf/native/` and registered by OMF.
- Custom assembler adapters go in `src/asm/`:
  - add C file: `src/asm/<NAME>.c`
  - add entry in `src/asm/registry.toml`

If `src/asm/registry.toml` is missing, that just means no custom adapters.
If an assembler routine is called but not registered, OMF gives an explicit error (it does not silently skip).

### Add a custom assembler adapter

1. Check the evidence: `.asm` + macro/copybook + COBOL `CALL` usage.
2. Create `src/asm/<NAME>.c` with the same function name and argument behavior.
3. Add a registry entry in `src/asm/registry.toml` (`name`, `symbol`, `impl`, `contract`, `evidence`).
4. Build again.

No COBOL `CALL` rewrite is needed. GnuCOBOL loads the module by name.

## Config (`omf.toml`)

Basic example:

```toml
[application]
name = "application"
source_root = "./app"

[compiler]
engine = "gnucobol"
version = "3.2"
preprocess_mode = "auto"

[database]
backend = "sqlite"
sqlite_path = ".omf/data/application.sqlite"

[services.cics]
mode = "server"
host = "127.0.0.1"
port = 29876
```

Database options:
- SQLite (default)
- PostgreSQL / MySQL / ODBC via `[database]` config or env vars (`OMF_DATABASE_URL`, etc.)

## Notes

- `omf data load` loads VSAM/catalog datasets. DB2-backed apps may load 0 VSAM datasets.
- For local DB2 (SQLite), use `omf db apply-ddl <app>` or `omf db provision <app>`.
- `omf clean` removes generated/build/spool/report artifacts (not your app source). It does not remove the global mapper cache.

## Tests

```bash
pytest tests/ -v
```

## License

GPL-3.0. See `LICENSE`.
