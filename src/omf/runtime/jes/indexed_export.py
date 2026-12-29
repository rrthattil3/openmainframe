"""Materialize catalog KSDS records as GnuCOBOL BDB indexed files for batch OPEN."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple


def materialize_indexed_file(
    records: List[Tuple[str, bytes]],
    *,
    lrecl: int,
    key_offset: int,
    key_length: int,
    out_path: Path,
    work_dir: Optional[Path] = None,
) -> None:
    """Write ``records`` into a GnuCOBOL INDEXED file at ``out_path``.

    GnuCOBOL (BDB handler) cannot OPEN INPUT a newline-delimited flat export as
    INDEXED — batch programs need a real indexed file. Load via a tiny generated
    COBOL program (ORGANIZATION INDEXED / OPEN OUTPUT).
    """
    if key_length <= 0:
        raise ValueError("indexed export requires primary_key_length > 0")
    if lrecl <= 0:
        lrecl = max((len(payload) for _k, payload in records), default=80)
    key_offset = max(0, int(key_offset))
    key_length = int(key_length)
    if key_offset + key_length > lrecl:
        raise ValueError(
            f"key span {key_offset}+{key_length} exceeds lrecl {lrecl}"
        )

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for candidate in (out_path, Path(str(out_path) + ".idx"), Path(str(out_path) + ".dat")):
        if candidate.exists():
            candidate.unlink()

    own_tmp = work_dir is None
    tmp = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="omf-idx-"))
    tmp.mkdir(parents=True, exist_ok=True)
    seq_path = tmp / "infile.seq"
    cob_path = tmp / "OMFIDXLD.cbl"
    bin_path = tmp / "OMFIDXLD"

    with open(seq_path, "wb") as fp:
        for _key, payload in records:
            raw = bytes(payload or b"")
            if len(raw) < lrecl:
                raw = raw.ljust(lrecl, b" ")
            else:
                raw = raw[:lrecl]
            fp.write(raw)

    before = key_offset
    after = lrecl - key_offset - key_length
    out_fields = []
    if before > 0:
        out_fields.append(f"           05 OUT-BEFORE             PIC X({before}).")
    out_fields.append(f"           05 OUT-KEY                PIC X({key_length}).")
    if after > 0:
        out_fields.append(f"           05 OUT-AFTER              PIC X({after}).")
    out_rec_body = "\n".join(out_fields)

    cob = f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. OMFIDXLD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO EXTERNAL INFILE
               ORGANIZATION IS SEQUENTIAL
               ACCESS MODE IS SEQUENTIAL
               FILE STATUS IS WS-IN-STAT.
           SELECT OUT-FILE ASSIGN TO EXTERNAL OUTFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS OUT-KEY
               FILE STATUS IS WS-OUT-STAT.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC                    PIC X({lrecl}).
       FD  OUT-FILE.
       01  OUT-REC.
{out_rec_body}
       WORKING-STORAGE SECTION.
       01  WS-IN-STAT                PIC XX VALUE SPACES.
       01  WS-OUT-STAT               PIC XX VALUE SPACES.
       01  WS-EOF                    PIC X VALUE 'N'.
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE
           IF WS-IN-STAT NOT = '00'
              DISPLAY 'OMFIDXLD IN OPEN ' WS-IN-STAT
              MOVE 12 TO RETURN-CODE
              GOBACK
           END-IF
           OPEN OUTPUT OUT-FILE
           IF WS-OUT-STAT NOT = '00'
              DISPLAY 'OMFIDXLD OUT OPEN ' WS-OUT-STAT
              MOVE 12 TO RETURN-CODE
              GOBACK
           END-IF
           PERFORM UNTIL WS-EOF = 'Y'
              READ IN-FILE
                 AT END MOVE 'Y' TO WS-EOF
                 NOT AT END
                    MOVE IN-REC TO OUT-REC
                    WRITE OUT-REC
                       INVALID KEY
                          CONTINUE
                    END-WRITE
              END-READ
           END-PERFORM
           CLOSE IN-FILE
           CLOSE OUT-FILE
           MOVE 0 TO RETURN-CODE
           GOBACK.
"""
    cob_path.write_text(cob, encoding="utf-8")

    cobc = shutil.which("cobc") or "cobc"
    cres = subprocess.run(
        [cobc, "-x", "-o", str(bin_path), str(cob_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="backslashreplace",
    )
    if cres.returncode != 0 or not bin_path.is_file():
        raise RuntimeError(
            f"OMFIDXLD compile failed: {cres.stderr or cres.stdout or cres.returncode}"
        )

    env = os.environ.copy()
    env["INFILE"] = str(seq_path)
    env["OUTFILE"] = str(out_path)
    env["DD_INFILE"] = str(seq_path)
    env["DD_OUTFILE"] = str(out_path)
    rres = subprocess.run([str(bin_path)], env=env, capture_output=True, text=True, encoding="utf-8", errors="backslashreplace")
    if rres.returncode != 0:
        raise RuntimeError(
            f"OMFIDXLD load failed rc={rres.returncode}: "
            f"{(rres.stdout or '').strip()} {(rres.stderr or '').strip()}"
        )
    if not out_path.exists():
        raise RuntimeError(f"OMFIDXLD produced no indexed file at {out_path}")

    if own_tmp:
        # Keep work dir for debugging failed loads; successful loads can leave bin cached.
        pass
