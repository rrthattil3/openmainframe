"""Load the KML dummy VSAM data into the OMF dataset store.

Run from the repository root (after `omf build ./app`):

    python testdata/kml/seed.py              # reload every <FILE>.dat
    python testdata/kml/seed.py IMLBFERR     # reload only the files named

Each <FILE>.dat holds one fixed-width record per line (IMLMAST.dat: one
"|"-separated field list per line, see imlmast_record), named after the CICS
FILE in app/csd/kml.csd. The dataset name comes from that CSD entry; key
offset/length and record length come from the IDCAMS DEFINE CLUSTER cards
discovered in app/parms. Existing records for each dataset are replaced, so
re-running resets the test data.
"""

from __future__ import annotations

import sys
from pathlib import Path

from omf.cli.main import _load_config, _resolved_db_path
from omf.config.manager import ConfigManager
from omf.discovery.engine import DiscoveryEngine
from omf.runtime.database.provider import get_database_provider
from omf.runtime.datasets.loader import _define
from omf.runtime.datasets.manager import DatasetManager

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
APP = REPO / "app"


# The KML programs expect these KSDS files to open with an all-LOW-VALUES
# record and close with an all-HIGH-VALUES record, as the production files do:
# KMLOD400/300/700 stop a browse on KEY = HIGH-VALUES (not on ENDFILE) and
# READPREV stops on KEY = LOW-VALUES. Without them a browse repeats the last
# record read.
BOUNDARY_FILES = {"KMLBAT", "KMLDET", "IMLBFERR"}
# KMLOBFE1 also READs the LOW-VALUES record FOR UPDATE on every Enter/PF5
# (7000-GETMAIN) and abends if it is missing.


def _packed(value: int, digits: int) -> bytes:
    """Signed COMP-3: one nibble per digit plus a C (positive) sign nibble."""
    nibbles = str(value).zfill(digits) + "C"
    if len(nibbles) % 2:
        nibbles = "0" + nibbles
    return bytes.fromhex(nibbles)


def imlmast_record(line: str) -> bytes:
    """IMLMAST.dat line -> 42-byte IML-DOCUMENT-REC (copybook CPCMOL).

    Line: BUS|IDENT|DOC-DATE(YYYYMMDD)|SUFFIX|DOC-TYPE|REEL|FRAME. The key
    date is 99999999 - DOC-DATE (newest first, as IMLLD00 builds it) packed
    S9(9) COMP-3, and the suffix is S9(3) COMP-3; both are binary, so the
    .dat file keeps them readable and they are packed here.
    """
    bus, ident, date, suffix, doc_type, reel, frame = line.split("|")
    return (
        bus.ljust(1).encode("latin-1")
        + ident.ljust(10).encode("latin-1")
        + _packed(99999999 - int(date), 9)
        + _packed(int(suffix), 3)
        + doc_type.ljust(2).encode("latin-1")
        + date.encode("latin-1")
        + reel.ljust(6).encode("latin-1")
        + frame.ljust(8).encode("latin-1")
    )


# Files whose .dat lines are readable field lists rather than raw records.
RECORD_BUILDERS = {"IMLMAST": imlmast_record}


def write_boundary_records(mgr, dsn: str, lrecl: int, koff: int, klen: int) -> None:
    for fill in (b"\x00", b"\xff"):
        rec = fill * lrecl
        mgr.write_record(dsn, rec, primary_key=rec[koff:koff + klen].decode("latin-1"))


def main(argv: list[str]) -> int:
    only = {a.upper() for a in argv}
    cfg = _load_config(None)
    app_id = ConfigManager.resolve_application_id(cfg, source_root=APP)
    air = DiscoveryEngine(APP, cfg, application_id=app_id).discover()
    db_path = _resolved_db_path(cfg, REPO, source_root=APP)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    mgr = DatasetManager(get_database_provider(cfg.database, base_dir=REPO, db_path=db_path))

    for dat in sorted(HERE.glob("*.dat")):
        file_id = dat.stem.upper()
        if only and file_id not in only:
            continue
        cics_file = air.cics_files.get(file_id)
        dsn = (getattr(cics_file, "dsname", None) or "").upper()
        definition = air.datasets.get(dsn)
        if not dsn or definition is None:
            print(f"SKIP {dat.name}: no CSD FILE({file_id}) or DEFINE CLUSTER for it")
            continue
        _define(mgr, dsn, definition)
        mgr.db.execute("DELETE FROM omf_dataset_records WHERE dsn = ?;", (dsn,))
        mgr.db.commit()
        lrecl = int(definition.lrecl)
        koff = int(definition.primary_key_offset or 0)
        klen = int(definition.primary_key_length or 0)
        count = 0
        for n, line in enumerate(dat.read_text(encoding="latin-1").splitlines(), 1):
            if not line.strip():
                continue
            builder = RECORD_BUILDERS.get(file_id)
            if builder:
                if line.startswith("#"):
                    continue
                line = builder(line).decode("latin-1")
            if len(line) > lrecl:
                print(f"ERROR {dat.name}:{n}: {len(line)} bytes > LRECL {lrecl}")
                return 1
            rec = line.ljust(lrecl).encode("latin-1")
            key = rec[koff:koff + klen].decode("latin-1") if klen else None
            mgr.write_record(dsn, rec, primary_key=key)
            count += 1
        if file_id in BOUNDARY_FILES and klen:
            write_boundary_records(mgr, dsn, lrecl, koff, klen)
            count += 2
        print(f"{file_id:9} -> {dsn:22} {count} record(s)  (LRECL {lrecl}, KEYS({klen} {koff}))")
    print(f"Database: {db_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
