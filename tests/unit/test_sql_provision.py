"""Evidenced DB2 seed discovery (BANKDATA PARM) without inventing data."""

from pathlib import Path

from omf.runtime.sql.provision import discover_evidenced_seed_programs, format_seed_instructions


def test_discover_bankdata_parm_from_j2(tmp_path: Path):
    setup = tmp_path / ".setup" / "jcl" / "cics"
    setup.mkdir(parents=True)
    (setup / "Db2-insert.j2").write_text(
        "//INSERT JOB\n"
        "//STEP EXEC PGM=IKJEFT01\n"
        "//SYSTSIN DD *\n"
        " DSN SYSTEM(DBCG)\n"
        " RUN PROGRAM(BANKDATA)  -\n"
        "      PLAN(BANKDATA)\n"
        " PARM('1,10000,1,1000000000000000') -\n"
        " END\n",
        encoding="utf-8",
    )
    seeds = discover_evidenced_seed_programs(tmp_path)
    assert len(seeds) == 1
    assert seeds[0]["program"] == "BANKDATA"
    assert seeds[0]["parm"] == "1,10000,1,1000000000000000"


def test_format_seed_instructions_schema_only():
    text = format_seed_instructions([])
    assert "Schema-only" in text or "empty" in text.lower()


def test_format_seed_instructions_lists_evidenced():
    text = format_seed_instructions(
        [{"program": "BANKDATA", "parm": "1,10000,1,1", "source": "x.j2"}],
        built=["BANKDATA"],
    )
    assert "BANKDATA" in text
    assert "binary available" in text
