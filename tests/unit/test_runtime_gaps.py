"""Runtime subset tests: SQL host vars/cursors, MQ durability, DL/I status."""

from omf.runtime.database.provider import SQLiteProvider
from omf.runtime.encoding import decode_record, unpack_comp3
from omf.runtime.ims.dli import DliService
from omf.runtime.mq.service import MQCC_OK, MQCC_WARNING, MQRC_NO_MSG_AVAILABLE, MqService
from omf.runtime.sql.engine import SqlRuntime, pack_slots


class _Session:
    def __init__(self):
        self.sql_cursors = {}


def test_sql_insert_select_host_binding(tmp_path):
    db = SQLiteProvider(tmp_path / "sql.sqlite")
    db.connect().execute("CREATE TABLE T (ID TEXT, NAME TEXT)")
    db.commit()
    session = _Session()
    runtime = SqlRuntime()
    hosts = pack_slots(["A1", "Ada"])
    code, state, err, rows, _ = runtime.execute(
        db,
        session,
        "INSERT",
        "/*OMFMETA in=2 out=0*/ INSERT INTO T (ID, NAME) VALUES (?, ?)",
        hosts,
    )
    assert code == 0 and state == "00000" and rows == 1 and err == ""
    code, state, err, rows, out = runtime.execute(
        db,
        session,
        "SELECT",
        "/*OMFMETA in=1 out=1*/ SELECT NAME FROM T WHERE ID = ?",
        pack_slots(["A1"]),
    )
    assert code == 0
    assert out[:32].decode("latin-1").rstrip() == "Ada"


def test_sql_cursor_and_unsupported(tmp_path):
    db = SQLiteProvider(tmp_path / "cur.sqlite")
    db.connect().execute("CREATE TABLE T (N TEXT)")
    db.connect().execute("INSERT INTO T VALUES ('1'), ('2')")
    db.commit()
    session = _Session()
    runtime = SqlRuntime()
    code, _, _, _, _ = runtime.execute(db, session, "DECLARE", "DECLARE C1 CURSOR FOR SELECT N FROM T")
    assert code == 0
    code, _, _, rows, _ = runtime.execute(db, session, "OPEN", "/*OMFMETA in=0 out=0*/ OPEN C1")
    assert code == 0 and rows == 2
    code, state, _, _, out = runtime.execute(db, session, "FETCH", "/*OMFMETA in=0 out=1*/ FETCH C1")
    assert code == 0 and state == "00000"
    assert out[:32].decode("latin-1").rstrip() == "1"
    code, _, _, _, _ = runtime.execute(db, session, "CLOSE", "CLOSE C1")
    assert code == 0
    code, state, err, _, _ = runtime.execute(db, session, "GRANT", "GRANT SELECT ON T TO PUBLIC")
    assert code != 0
    assert state != "00000"
    assert err


def test_sql_host_var_without_binding_is_not_success(tmp_path):
    db = SQLiteProvider(tmp_path / "nobind.sqlite")
    session = _Session()
    code, state, err, _, _ = SqlRuntime().execute(db, session, "SELECT", "SELECT NAME FROM T WHERE ID = :WS-ID")
    assert code == -313
    assert state == "07001"
    assert "HOST" in err


def test_mq_durable_put_get_and_empty_get(tmp_path):
    db = SQLiteProvider(tmp_path / "mq.sqlite")
    mq = MqService(db)
    cc, reason, hconn = mq.mqconn("QM1")
    assert (cc, reason, hconn) == (MQCC_OK, 0, hconn) and hconn > 0
    cc, reason, hobj = mq.mqopen(hconn, "APP.QUEUE")
    assert cc == MQCC_OK and hobj > 0
    assert mq.mqput(hconn, hobj, b"hello")[0] == MQCC_OK
    mq.call("MQCMIT", hconn=hconn)
    cc, reason, data = mq.mqget(hconn, hobj)
    assert cc == MQCC_OK and data == b"hello"
    cc, reason, data = mq.mqget(hconn, hobj)
    assert cc == MQCC_WARNING
    assert reason == MQRC_NO_MSG_AVAILABLE
    assert data == b""
    # A new service instance sees durable committed messages.
    mq2 = MqService(db)
    cc, _, hconn2 = mq2.mqconn("QM1")
    _, _, hobj2 = mq2.mqopen(hconn2, "APP.QUEUE")
    mq2.mqput(hconn2, hobj2, b"again")
    mq2.call("MQCMIT", hconn=hconn2)
    mq3 = MqService(db)
    _, _, hconn3 = mq3.mqconn("QM1")
    _, _, hobj3 = mq3.mqopen(hconn3, "APP.QUEUE")
    cc, _, data = mq3.mqget(hconn3, hobj3)
    assert cc == MQCC_OK and data == b"again"


def test_dli_hierarchy_and_unsupported_status(tmp_path):
    db = SQLiteProvider(tmp_path / "dli.sqlite")
    dli = DliService(db, dbd_name="TESTDB")
    status, _ = dli.call("SCHD")
    assert status == "  "
    status, _ = dli.call("ISRT", "ROOT", b"ROOT-1")
    assert status == "  "
    status, payload = dli.call("GU", "ROOT")
    assert status == "  " and payload.startswith(b"ROOT-1")
    status, _ = dli.call("GN", "ROOT")
    assert status == "GB"
    status, _ = dli.call("PURGE", "ROOT")
    assert status == "II"


def test_encoding_profile_helpers():
    encoded = "ABC".encode("cp037")
    assert decode_record(encoded, "ebcdic") == b"ABC"
    assert decode_record(b"ABC", "ascii") == b"ABC"
    # 123 packed, positive sign C
    assert unpack_comp3(bytes([0x12, 0x3C])) == 123


def test_cics_run_transid_fetch_any_queue(tmp_path):
    """Sync child model: RUN resolves program, RUN_END enqueues, FETCH_ANY drains."""
    from omf.model.air import AIRModel, CicsTransaction
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.datasets.manager import DatasetManager

    build = tmp_path / "build"
    build.mkdir()
    # Minimal loadable stub so _prepare_program_transfer finds a module.
    (build / "CRDTAGY1.so").write_bytes(b"\x00")
    air = AIRModel(
        schema_version="1.0",
        application_id="test",
        source_root=str(tmp_path),
        transactions={"OCR1": CicsTransaction(trans_id="OCR1", program_name="CRDTAGY1")},
    )
    db = SQLiteProvider(tmp_path / "run.sqlite")
    host = CicsHost(air, DatasetManager(db), build_dir=build, base_dir=tmp_path)
    sid = "t1"
    resp, resp2, ret_len, out, _ = host.process_command(
        "RUN_TRANSID", "OCR1", "CIPCREDCHANN", 0, 16, b"", b"", session_id=sid
    )
    assert resp == 0 and resp2 == 0
    assert out.decode("latin-1").rstrip() == "CRDTAGY1"
    resp, resp2, ret_len, out, _ = host.process_command(
        "RUN_END", "OCR1", "CIPCREDCHANN", 0, 16, b"", b"", session_id=sid
    )
    assert resp == 0
    token = out.decode("latin-1")
    assert token.startswith("C") and len(token) == 16
    resp, resp2, ret_len, out, out_key = host.process_command(
        "FETCH_ANY", "", "", 0, 16, b"", b"", session_id=sid
    )
    assert resp == 0 and out.decode("latin-1") == token
    assert out_key.decode("latin-1").rstrip() == "CIPCREDCHANN"
    resp, resp2, *_ = host.process_command(
        "FETCH_ANY", "", "", 0, 16, b"", b"", session_id=sid
    )
    assert resp == 123 and resp2 == 52
