"""Host-level ODCS inquiry: packed CUSTNO → LINK INQCUST → Rohan in SEND buffer.

Skips when past-app-b build artifacts / seeded sqlite are not present.
"""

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
BNK1DCS = ROOT / ".omf" / "build" / "BNK1DCS.dylib"
INQCUST = ROOT / ".omf" / "build" / "INQCUST.dylib"
SQLITE = ROOT / ".omf" / "data" / "example_application.sqlite"


def _have_odcs_artifacts() -> bool:
    if not (MODEL.is_file() and SQLITE.is_file()):
        return False
    # macOS uses .dylib; Linux may only have .so
    has_bnk = BNK1DCS.is_file() or (ROOT / ".omf" / "build" / "BNK1DCS.so").is_file()
    has_inq = INQCUST.is_file() or (ROOT / ".omf" / "build" / "INQCUST.so").is_file()
    return has_bnk and has_inq


@pytest.mark.skipif(not _have_odcs_artifacts(), reason="ODCS/BNK1DCS build or seeded sqlite missing")
def test_odcs_packed_custno_links_inqcust_and_shows_rohan():
    from omf.runtime.cics.host import CicsHost
    from omf.runtime.database.provider import get_database_provider
    from omf.runtime.datasets.manager import DatasetManager

    cfg = ConfigManager.load(None)
    air = AIRModel.model_validate_json(MODEL.read_text())
    if "ODCS" not in air.transactions:
        pytest.skip("ODCS not in AIR")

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
        r1 = term_run("ODCS")
        assert r1.get("ok"), r1.get("error")
        st1 = r1.get("state") or {}
        sent = bytes.fromhex(st1.get("last_sent_data_hex") or "")
        assert st1.get("last_sent_map") == "BNK1DC"
        assert len(sent) >= 617

        # Rebuild BNK1DC packer from AIR map metadata
        mjson = None

        def walk(o):
            nonlocal mjson
            if isinstance(o, dict):
                if o.get("name") == "BNK1DC" and "fields" in o and len(o.get("fields") or []) > 10:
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
        mp = BmsMap(name="BNK1DC", data_offset=3, block_overhead=5, fields=fields)
        packed = ScreenBuffer().pack_input_buffer(mp, {"CUSTNO": "0000010002"}, template=sent)
        assert packed[75:85] == b"0000010002"

        cmds: list[str] = []
        orig = host.process_command

        def wrap(cmd, *a, **k):
            cmds.append(str(cmd).upper())
            return orig(cmd, *a, **k)

        host.process_command = wrap  # type: ignore[method-assign]
        r2 = term_run("ODCS", input_hex=packed.hex().upper())
        assert r2.get("ok"), r2.get("error")
        assert any(c == "LINK" or c.startswith("LINK") for c in cmds) or "LINK" in cmds
        # Explicit: INQCUST was linked (arg checked via bridge would need more hooks;
        # SEND buffer must contain Rohan after successful inquiry).
        sent2 = bytes.fromhex((r2.get("state") or {}).get("last_sent_data_hex") or "")
        assert b"Rohan" in sent2
        msg = sent2[530:609].decode("latin-1", errors="replace") if len(sent2) >= 609 else ""
        assert "Customer lookup successful" in msg
    finally:
        host.stop()
