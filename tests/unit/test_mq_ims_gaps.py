"""MQ default HCONN / NO_SYNCPOINT / MQINQ and DL/I WHERE+PCB regressions."""

from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.ims.dli import DliService
from omf.runtime.mq.service import (
    MQCC_OK,
    MQCC_WARNING,
    MQRC_NO_MSG_AVAILABLE,
    MQPMO_NO_SYNCPOINT,
    MqService,
)
from omf.transform.dli import DliTranslator


def test_mq_default_hconn_open_without_mqconn(tmp_path):
    db = SQLiteProvider(tmp_path / "mq.sqlite")
    mq = MqService(db)
    cc, reason, hobj = mq.mqopen(0, "PDAPROD.H01AC013.CUSTOMER.QUEUE")
    assert cc == MQCC_OK and reason == 0 and hobj > 0


def test_mq_no_syncpoint_put_is_immediately_available(tmp_path):
    db = SQLiteProvider(tmp_path / "mq2.sqlite")
    mq = MqService(db)
    _, _, hobj = mq.mqopen(0, "APP.RESPONSE.QUEUE")
    cc, reason = mq.mqput(0, hobj, b"hello", options=MQPMO_NO_SYNCPOINT)
    assert (cc, reason) == (MQCC_OK, 0)
    # No MQCMIT required
    cc, reason, data = mq.mqget(0, hobj)
    assert cc == MQCC_OK and data == b"hello"


def test_mq_syncpoint_put_still_requires_cmit(tmp_path):
    db = SQLiteProvider(tmp_path / "mq3.sqlite")
    mq = MqService(db)
    cc, _, hconn = mq.mqconn("QM1")
    assert cc == MQCC_OK and hconn > 0
    _, _, hobj = mq.mqopen(hconn, "APP.QUEUE")
    mq.mqput(hconn, hobj, b"pending", options=0)
    cc, reason, data = mq.mqget(hconn, hobj)
    assert cc == MQCC_WARNING and reason == MQRC_NO_MSG_AVAILABLE
    mq.call("MQCMIT", hconn=hconn)
    cc, _, data = mq.mqget(hconn, hobj)
    assert cc == MQCC_OK and data == b"pending"


def test_mqinq_current_depth(tmp_path):
    db = SQLiteProvider(tmp_path / "mq4.sqlite")
    mq = MqService(db)
    _, _, hobj = mq.mqopen(0, "APP.TXN.QUEUE")
    mq.mqput(0, hobj, b"a", options=MQPMO_NO_SYNCPOINT)
    mq.mqput(0, hobj, b"b", options=MQPMO_NO_SYNCPOINT)
    cc, reason, depth = mq.mqinq_depth(0, hobj)
    assert (cc, reason, depth) == (MQCC_OK, 0, 2)
    cc, reason, _hc, _ho, data = mq.call("MQINQ", hconn=0, hobj=hobj)
    assert cc == MQCC_OK and reason == 0
    assert int.from_bytes(data[:4], "big", signed=True) == 2


def test_dli_translator_emits_pcb_and_where_key():
    src = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       WORKING-STORAGE SECTION.
       01 WS-KEY PIC X(10).
       01 WS-SEG PIC X(80).
       PROCEDURE DIVISION.
           EXEC DLI GU PCB(2) SEGMENT(ORDER) WHERE(ORDKEY=WS-KEY) INTO(WS-SEG)
           END-EXEC.
           STOP RUN.
"""
    out, reports = DliTranslator.translate_reported(src)
    assert any(r["status"] == "supported" for r in reports)
    assert "MOVE 2 TO OMF-DLI-PCB" in out
    assert "MOVE WS-KEY TO OMF-DLI-KEY" in out
    assert "OMF-DLI-PCB" in out and "OMF-DLI-KEY" in out
    assert "CALL 'OMFDLI'" in out


def test_dli_ghu_maps_to_gu_and_keyed_lookup(tmp_path):
    db = SQLiteProvider(tmp_path / "dli.sqlite")
    dli = DliService(db, dbd_name="ORDER1DB")
    dli.call("ISRT", "ORDER", b"KEY0000001PAYLOAD")
    dli.call("ISRT", "ORDER", b"KEY0000002PAYLOAD")
    status, payload = dli.call("GHU", "ORDER", b"", key=b"KEY0000002")
    assert status == "  "
    assert payload.startswith(b"KEY0000002")


def test_dli_where_key_miss_is_ge(tmp_path):
    db = SQLiteProvider(tmp_path / "dli2.sqlite")
    dli = DliService(db, dbd_name="ORDER1DB")
    dli.call("ISRT", "ORDER", b"KEY0000001PAYLOAD")
    status, _ = dli.call("GU", "ORDER", b"", pcb=1, key=b"MISSINGKEY")
    assert status == "GE"
