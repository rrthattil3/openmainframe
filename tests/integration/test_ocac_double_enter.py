"""OCAC double-Enter must not abort the host process (libcob heap regression)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from omf.config.manager import ConfigManager
from omf.model.air import AIRModel, BmsField, BmsMap
from omf.runtime.terminal.screen import ScreenBuffer

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / ".omf" / "application-model.json"
BNK1CAC = ROOT / ".omf" / "build" / "BNK1CAC.dylib"


def _have_ocac() -> bool:
    has_bin = BNK1CAC.is_file() or (ROOT / ".omf" / "build" / "BNK1CAC.so").is_file()
    return MODEL.is_file() and has_bin


def _bnk1ca_from_air() -> BmsMap:
    mjson = None

    def walk(o):
        nonlocal mjson
        if isinstance(o, dict):
            if o.get("name") == "BNK1CA" and "fields" in o and len(o.get("fields") or []) > 5:
                mjson = o
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(json.loads(MODEL.read_text()))
    assert mjson is not None
    fields = [
        BmsField(
            name=f["name"],
            length=f.get("length") or 0,
            attr_prot=bool(f.get("attr_prot")),
            attr_skip=bool(f.get("attr_skip")),
            data_offset=f.get("data_offset") or 3,
            block_overhead=f.get("block_overhead") or 5,
            line=f.get("line") or 1,
            column=f.get("column") or 1,
            initial_text=f.get("initial_text"),
        )
        for f in mjson["fields"]
        if f.get("name")
    ]
    return BmsMap(
        name="BNK1CA",
        data_offset=mjson.get("data_offset") or 3,
        block_overhead=mjson.get("block_overhead") or 5,
        fields=fields,
    )


@pytest.mark.skipif(not _have_ocac(), reason="BNK1CAC build or AIR model missing")
def test_ocac_double_enter_does_not_abort():
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.datasets.manager import DatasetManager

    cfg = ConfigManager.load(None)
    air = AIRModel.model_validate_json(MODEL.read_text())
    if "OCAC" not in air.transactions:
        pytest.skip("OCAC not in AIR")

    db_path = ConfigManager.resolve_database_path(
        cfg, base_dir=ROOT, app_id=air.application_id, source_root=air.source_root
    )
    db = get_database_provider(cfg.database, base_dir=ROOT, db_path=db_path)
    host = CicsHost(
        air,
        DatasetManager(db),
        build_dir=ConfigManager.resolve_path(ROOT, cfg.paths.build),
        base_dir=ROOT,
        config=cfg,
        port=0,
    )
    host.start()
    sid = str(uuid.uuid4())
    mp = _bnk1ca_from_air()
    sb = ScreenBuffer()

    def term_run(trans: str, aid: str = "7D", input_hex: str = ""):
        req = json.dumps(
            {
                "type": "term",
                "action": "run",
                "session_id": sid,
                "trans_id": trans,
                "aid": aid,
                "input_hex": input_hex,
                "request_id": str(uuid.uuid4()),
            }
        )
        return host._handle_terminal_request(req)

    try:
        r0 = term_run("OCAC")
        assert r0.get("ok"), r0.get("error")
        st0 = r0.get("state") or {}
        sent = bytes.fromhex(st0.get("last_sent_data_hex") or "")
        assert st0.get("last_sent_map") == "BNK1CA"
        assert len(sent) >= 100

        # Partial form: customer only (triggers validation message, must not abort)
        packed1 = sb.pack_input_buffer(mp, {"CUSTNO": "0000010002"}, template=sent)
        r1 = term_run("OCAC", input_hex=packed1.hex().upper())
        assert r1.get("ok"), r1.get("error")
        st1 = r1.get("state") or {}
        assert not st1.get("abend")
        sent2 = bytes.fromhex(st1.get("last_sent_data_hex") or "")
        assert len(sent2) >= 100

        # Second Enter with same partial (or cursor-L template) — regression for malloc abort
        packed2 = sb.pack_input_buffer(mp, {"CUSTNO": "0000010002"}, template=sent2 or sent)
        r2 = term_run("OCAC", input_hex=packed2.hex().upper())
        assert r2.get("ok"), r2.get("error")
        st2 = r2.get("state") or {}
        assert not st2.get("abend"), st2.get("message")
        # Host still alive enough to answer a third paint/request
        r3 = term_run("OCAC", input_hex=packed2.hex().upper())
        assert r3.get("ok"), r3.get("error")
    finally:
        host.stop()
