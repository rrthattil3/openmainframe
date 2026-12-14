# OpenMainframe Runtime (OMF)

[![Test Suite](https://img.shields.io/badge/tests-pytest-brightgreen.svg)]()
[![COBOL Compiler](https://img.shields.io/badge/GnuCOBOL-3.2%2B-blue.svg)]()
[![Default Database](https://img.shields.io/badge/database-SQLite%20WAL%20(Default)-orange.svg)]()
[![Architecture](https://img.shields.io/badge/architecture-MVS%20%2F%20JES%20%2F%20CICS%20%2F%20VSAM-purple.svg)]()

**OpenMainframe Runtime (OMF)** is a lightweight, high-performance, open-source mainframe compatibility platform for local development, compilation, testing, and modern execution of enterprise mainframe applications.

OMF allows legacy COBOL, JCL, CICS, BMS, and VSAM assets to build cleanly from source and run locally on modern developer workstations (macOS, Linux, and Windows) with zero reliance on proprietary mainframe hardware or licensed emulators.

---

## 1. Key Architectural Principles

1. **Strict Genericity**: OMF contains **zero** hardcoded application-specific names, program IDs, transaction codes, dataset names, or business logic. All asset metadata is discovered dynamically via an **Application Intermediate Representation (AIR)** model.
2. **Preservation of Source of Truth**: Original application code under the configured source root is strictly read-only. v3.0 compiles through a preprocessor/runtime compatibility layer. Compiler intermediates are disposable, provenance-tracked, and never canonical source replacements.
3. **Zero-Configuration SQLite Default**: SQLite running in WAL (Write-Ahead Logging) mode with a 5000ms busy timeout serves as the zero-dependency persistent storage tier, with PostgreSQL, MySQL/MariaDB, and ODBC support available through configuration.
4. **Preprocessor-only compatibility**: `EXEC CICS`, `EXEC DLI`, `EXEC SQL`, and MQ calls are mapped to a versioned runtime ABI (`OMFCICS`, `OMFSQL`, `OMFDLI`, `OMFMQ`) only in compiler intermediates. Unsupported constructs are reported and return explicit non-success status. Success is never fabricated.
5. **Deterministic-first, optional AI for unresolved mappings**: Known constructs stay deterministic and build without AI credentials. When a user explicitly enables AI-assisted unresolved-mapping flows, unresolved constructs may be resolved through a configured provider. Grok/xAI is the default provider profile; adapters are provider-neutral (HTTP/CLI, no vendor SDK in core). Approved mappings persist in a global user cache that `omf clean` does not delete.

---

## 2. Platform Architecture

```
+-------------------------------------------------------------------------+
|                         OpenMainframe CLI (omf)                         |
|   omf scan   |   omf build   |   omf run job   |   omf serve   |  terminal  |
+-------------------------------------------------------------------------+
         |                       |                         |
         v                       v                         v
+-----------------+   +---------------------+   +-------------------------+
| Discovery & AIR |   | Compilation Pipeline|   | Runtime Execution       |
|  - COBOL Scanner|   |  - Format Normalizer|   |  - JES Batch Subsystem  |
|  - JCL Parser   |   |  - Preprocessor rules|   |  - Utility Registry     |
|  - BMS Parser   |   |  - DL/I Translator  |   |    (IDCAMS, SORT, etc.) |
|  - CSD Parser   |   |  - SQL Translator   |   |  - CICS Transaction Host|
|  - DDL Parser   |   |  - GnuCOBOL (cobc)  |   |  - Native Bridge C Lib  |
|  - Datasets/Cat |   |  - Native Bridge C  |   |  - Textual 3270 Terminal|
+-----------------+   +---------------------+   +-------------------------+
                                 |                         |
                                 v                         v
                     +---------------------------------------------+
                     | Storage Subsystem (DatasetManager & SQLite) |
                     |  - KSDS / ESDS / RRDS / Alternate Indexes   |
                     |  - GDG Relative Generations (+1, 0, -1)     |
                     |  - Metadata, Segments, Queues Tables        |
                     +---------------------------------------------+
```

---

## 3. Prerequisites & Installation

### System Requirements
- **Python**: 3.9, 3.10, 3.11, or 3.12
- **COBOL Compiler**: GnuCOBOL 3.2+ (`cobc`, `cobcrun`)
- **C Compiler**: Clang (Apple LLVM / LLVM) or GCC
- **Database**: SQLite 3.35+ (built into Python)

### Installing Prerequisites

#### macOS (Homebrew)
```bash
brew install gnucobol sqlite
```

#### Ubuntu / Debian Linux
```bash
sudo apt-get update
sudo apt-get install -y gnucobol libcob4-dev gcc make sqlite3
```

#### RHEL / Rocky Linux
```bash
sudo dnf install -y epel-release
sudo dnf install -y gnucobol gnucobol-devel gcc make sqlite
```

### Installing OpenMainframe (OMF)
Clone the repository and set up a virtual environment:
```bash
git clone <repo-url> openmainframe
cd openmainframe

python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Verify your environment using the OMF doctor:
```bash
omf doctor
```

---

## 4. Configuration (`omf.toml`)

OMF reads configuration hierarchically from `omf.toml`, environment variables, and CLI overrides:

```toml
[application]
name = "application"
source_root = "./app"

[compiler]
engine = "gnucobol"
version = "3.2"
preprocess_mode = "auto"    # auto | hook | staging

[database]
backend = "sqlite"
sqlite_path = ".omf/data/application.sqlite"

[services.cics]
mode = "server"
host = "127.0.0.1"
port = 29876

[terminal]
type = "textual"
show_keymap_bar = true
keymap_profile = "default"

[terminal.keymap]
enter = ["enter"]
pf3 = ["f3", "escape"]
pf7 = ["f7", "pageup"]
pf8 = ["f8", "pagedown"]
field_next = ["tab"]
field_prev = ["shift+tab"]
local_quit = ["ctrl+c"]

[ai]
enabled = false              # optional; deterministic builds work without AI
provider = "grok"            # grok | openai | anthropic | openai-compatible | local | cli-agent
model = ""                   # empty uses the provider profile default (grok-4 for grok)
endpoint_env = "OMF_AI_ENDPOINT"
api_key_env = "OMF_AI_API_KEY"
cache_enabled = true
cache_mode = "global"        # global user cache; not deleted by omf clean
cache_path = ""              # optional override
prompt_version = "v3.0.0"
require_approval = true      # validation gate must pass before a mapping is stored
allow_business_logic_changes = false
```

### PostgreSQL / MySQL / ODBC Configuration
To connect to external relational databases instead of SQLite, update `[database]` in `omf.toml` or set environment variables:
```bash
# PostgreSQL
export OMF_DATABASE__BACKEND=postgresql
export OMF_DATABASE_URL="postgresql://user:pass@localhost:5432/mainframedb"

# MySQL
export OMF_DATABASE__BACKEND=mysql
export OMF_DATABASE_URL="mysql+pymysql://user:pass@localhost:3306/mainframedb"

# ODBC (DB2 / SQL Server / Oracle)
export OMF_DATABASE__BACKEND=odbc
export OMF_ODBC_DSN="DSN=EnterpriseDB2;UID=user;PWD=pass"
```

---

## 5. Usage Guide & CLI Commands

### Step 1: Scan Application Assets
Scans the source tree, builds the canonical Application Intermediate Representation (AIR) model, and generates a discovery report:
```bash
omf scan ./app
```
Output:
- AIR Model: `.omf/application-model.json`
- Discovery Report: `.omf/discovery-report.md`

### Step 2: Build Application
Scans current sources, preprocesses them into disposable compiler intermediates, builds the native bridge, and compiles with GnuCOBOL. Application files are not modified.
```bash
omf build ./app
omf build ./app --keep-intermediates   # retain intermediate COBOL under .omf/build/intermediates
omf build ./app --no-ai                # fail if unresolved constructs have no cache entry
```
Output:
- Compiler intermediates (disposable, marked `compiler-intermediate`): temp staging, or `.omf/build/intermediates` when `--keep-intermediates` is set
- Copybook/symbolic-map staging: `.omf/generated/cpy/` (not a canonical source replacement)
- Binaries: `.omf/build/`
- Build manifest: `.omf/build/build-manifest.json` (source hashes, intermediate hashes, rule IDs, ABI version, AI/cache provenance, no secrets)
- Compatibility report: `.omf/reports/compatibility-report.json`

On this platform, stock GnuCOBOL 3.2 has no external `-preprocess` hook. `omf doctor` reports that, and the build uses temp compile-input staging. Both mechanisms leave the source root unchanged.

### Step 3: Run Batch Jobs (JES)
List discovered jobs:
```bash
omf jobs
```

Execute any discovered batch job by name, or an arbitrary JCL file:
```bash
omf run job JOBNAME
omf run job --file ./path/to/job.jcl
```
Job execution results, condition code evaluations, step timings, and SYSOUT / SYSPRINT logs are captured under `.omf/spool/<JOB_ID>/`.

### Step 4: Run CICS Online Transactions & 3270 Terminal

#### Start CICS Host Service
```bash
omf serve --port 29876
```

#### Launch Interactive 3270 Full-Screen Terminal
```bash
omf terminal
```
Or launch directly into a discovered transaction id:
```bash
omf terminal --transaction TXN1
```

Embedded terminal mode is opt-in (`services.cics.mode = "embedded"`) and binds an ephemeral port so it does not take the configured shared server port.

#### Terminal keymap
Logical 3270 actions are configured in `[terminal.keymap]`. Defaults:

- **Enter**: submit AID `DFHENTER`
- **F3** or **Escape**: PF3
- **F7** / **PageUp** and **F8** / **PageDown**: PF7 / PF8
- **Tab** / **Shift-Tab**: next / previous unprotected field
- **Ctrl+C**: local quit (not sent to the application)
- PF1-PF24, PA1-PA3, Clear, and Attn are configurable

The bottom mapping bar shows the effective bindings and profile. Set `show_keymap_bar = false` to hide it; mappings still apply. Unmapped keys produce a non-destructive status message. The status bar also reports dispatched AIDs (for example, `Sent AID PF3`) and unmapped/binding-failure conditions.

#### Terminal troubleshooting
- **Command palette / Ctrl+P:** The 3270 terminal disables Textual command palette interference by default so Ctrl+P/Enter do not hijack 3270 input flow. If you run in a host terminal that captures keys before Textual receives them, use the configured alternates or remap `[terminal.keymap]`.
- **Function keys:** Defaults include PF3=`f3,escape`, PF7=`f7,pageup`, PF8=`f8,pagedown`. Some macOS/terminal emulators capture F-keys or PageUp/PageDown; use alternates or remap keys in `omf.toml`.
- **Unmapped keys:** Unmapped keys produce a non-destructive status message and are not sent as AIDs.

#### CardDemo data and signon notes
- **Base data load order:** Initialize/load base CardDemo datasets before online signon flows. A typical order is `DUSRSECJ` for signon users, then account/card/customer/xref/transaction/reference datasets as required by the flow (for example ACCT, CARD, CUST, XREF, TRAN, DISCGRP, TCATBALF, TRANCATG, TRANTYPE).
- **USRSEC vs other datasets:** USRSEC contains CICS signon users. It is different from account/customer/card datasets; missing account/customer data does not imply missing USRSEC users.
- **USRSEC password layout:** In the CardDemo data layout, `SEC-USR-PWD` is 8 characters and `SEC-USR-TYPE` is 1 character. The `PASSWORDA`-style JCL initialization value represents password+type (`PASSWORD` + `A`). Signing in as `ADMIN001` / `PASSWORD` is expected with the 8-char password compare.

#### Local DB2 (SQLite) vs `omf data load`
- **`omf data load`** loads VSAM/PS datasets from LISTCAT/catalog + flat data files only. Apps that are DB2-backed with no packaged VSAM will correctly report 0 datasets loaded.
- **Local DB2 alternative:** discover evidenced DDL (`.sql`/`.ddl`, DCLGEN `DECLARE TABLE`, CREATE TABLE in setup/install JCL) into AIR, then `omf db apply-ddl <app>` or `omf db provision <app>` to create SQLite tables. DSNTEP2 SYSIN is executed like DSNTIAD under `sqlite-runtime`.
- **Seed data:** only from evidenced generators (e.g. BANKDATA with PARM from setup JCL via `omf db provision --run-seed` after build). Do not invent business rows; schema-only empty tables are valid when no seed artifact exists.

#### Known unrelated build failures
- `CBEXPORT` and `CBIMPORT` may fail with `EXPORT-SEQUENCE-NUM` build errors in the current baseline. These are unrelated to v3.0.2 terminal/CICS input-state fixes unless explicitly scoped.

---

## 6. Implementation & Verification Status

| Feature / Subsystem | Status | Verification Detail |
|---|---|---|
| **AIR Schema & Discovery Engine** | Implemented & Tested | Recursive discovery; no fixed folder names required |
| **Preprocessor-only compile** | Implemented & Tested | App sources unchanged; intermediates marked disposable |
| **GnuCOBOL integration** | Implemented | Hook used when `cobc` advertises it; otherwise temp staging (`omf doctor`) |
| **MVS System Services Bridge** | Implemented & Tested | `MVSWAIT`, `COBDATFT`, `CEEDAYS`, `CEE3ABD` |
| **CICS runtime subset** | Implemented & Tested | Map, file, browse, queue, and program-control commands in the declared subset |
| **SQL runtime subset** | Implemented & Tested | Host-variable slots, cursors, SQLCA; unsupported verbs are non-success |
| **DL/I subset** | Implemented & Tested | `SCHD/GU/GN/GNP/ISRT/REPL/DLET/TERM/CHKP`; other verbs return `II` |
| **MQ subset** | Implemented & Tested | Durable queues; empty GET is `MQRC_NO_MSG_AVAILABLE`, not silent success |
| **3270 keymap** | Implemented & Tested | Config-driven actions, AID bytes, bottom legend |
| **AI keyword mapper** | Optional | Deterministic-first builds; AI-assisted unresolved mapping is opt-in when enabled and configured |
| **Genericity** | Enforced | Core defaults, tests, and docs do not hardcode a sample application |

### v3.0 configuration notes

- **AI**: Optional. Deterministic known constructs build without AI credentials. To enable AI-assisted unresolved-mapping flows, set `[ai].enabled=true` and export `OMF_AI_API_KEY` (or configure a CLI agent). Optional `OMF_AI_ENDPOINT` overrides the provider default. Grok uses the xAI OpenAI-compatible chat API (`https://api.x.ai/v1/chat/completions`) with no xAI SDK in core. Other providers (`openai`, `anthropic`, `openai-compatible`, `local`, `cli-agent`) use the same adapter boundary.
- **Mapper cache**: default `~/.omf/cache/keyword-mapper.sqlite` (or `$XDG_CACHE_HOME/omf/`). `omf clean` does not delete it. `omf cache clear-mapper` does, and asks for confirmation unless `--yes` is passed.
- **Keymap**: edit `[terminal.keymap]` only. `omf doctor` and `.omf/reports/keymap-report.json` echo the effective bar text.
- **Clean**: removes generated/build/spool/report artifacts you select. It does not remove the application database or the global mapper cache.
- **Migration**: previous `.omf/generated/cbl` rewrite outputs are obsolete. The next build does not treat them as source. `ai.enabled` defaults to `false` for deterministic-first builds; enable it explicitly only when you want AI-assisted unresolved-mapping flows.

---

## 7. Running the Automated Test Suite

Run all unit and integration tests with `pytest`:
```bash
pytest tests/ -v
```

Test categories:
- `tests/unit/`: Configuration, keymap, preprocessor, AI cache/validation, translators, SQL/MQ/DLI runtime, storage.
- `tests/integration/`: Clean-room build immutability, layout-independent discovery, JES/IDCAMS, CICS lifecycle, genericity.

---

## 8. License

Apache License 2.0. See LICENSE for details.

