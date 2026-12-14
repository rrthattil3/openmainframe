"""Regression tests for CICS browse command translation."""

from omf.transform.cics import CicsTranslator


def test_readnext_translated_as_readnext_not_read():
    stmt = "EXEC CICS READNEXT FILE('USRSEC') INTO(WS-REC) RIDFLD(WS-KEY) END-EXEC"
    out = CicsTranslator._translate_command(stmt)
    assert 'MOVE "READNEXT" TO OMF-CICS-CMD' in out
    assert 'MOVE "READ" TO OMF-CICS-CMD' not in out


def test_readprev_translated_as_readprev_not_read():
    stmt = "EXEC CICS READPREV FILE('USRSEC') INTO(WS-REC) RIDFLD(WS-KEY) END-EXEC"
    out = CicsTranslator._translate_command(stmt)
    assert 'MOVE "READPREV" TO OMF-CICS-CMD' in out
    assert 'MOVE "READ" TO OMF-CICS-CMD' not in out


def test_plain_read_still_translated_as_read():
    stmt = "READ FILE('USRSEC') INTO(WS-REC) RIDFLD(WS-KEY)"
    out = CicsTranslator._translate_command(stmt)
    assert 'MOVE "READ" TO OMF-CICS-CMD' in out


def test_read_update_sets_flag_1():
    stmt = "READ FILE('USRSEC') INTO(WS-REC) RIDFLD(WS-KEY) UPDATE"
    out = CicsTranslator._translate_command(stmt)
    assert 'MOVE "READ" TO OMF-CICS-CMD' in out
    assert "MOVE 1 TO OMF-CICS-FLAGS" in out


def test_delete_without_ridfld_sets_implicit_flag_2():
    stmt = "DELETE FILE('USRSEC')"
    out = CicsTranslator._translate_command(stmt)
    assert 'MOVE "DELETE" TO OMF-CICS-CMD' in out
    assert "MOVE 2 TO OMF-CICS-FLAGS" in out
    assert "OMF-CICS-DUMMY-KEY" in out


def test_delete_with_ridfld_keeps_flag_0():
    stmt = "DELETE FILE('USRSEC') RIDFLD(WS-KEY)"
    out = CicsTranslator._translate_command(stmt)
    assert 'MOVE "DELETE" TO OMF-CICS-CMD' in out
    assert "MOVE 0 TO OMF-CICS-FLAGS" in out
    assert "WS-KEY" in out
