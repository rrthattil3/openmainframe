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
