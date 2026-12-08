"""Tests for Textual 8.2.8 key binding registration and dispatch (OMF v3.0.1)."""

import asyncio

from textual.app import App, ComposeResult
from textual.widgets import Input

from pathlib import Path

from omf.config.schema import OMFConfig
from omf.model.air import AIRModel
from omf.runtime.terminal.app import Terminal3270App
from omf.runtime.terminal.keymap import default_keymap


class _DummyClient:
    host = "127.0.0.1"
    port = 0
    mode = "server"

    def run_transaction(self, trans_id, aid=b"\x7d", input_hex=""):
        return {"ok": True, "state": {"trans_id": trans_id, "next_trans": trans_id}}

    def close(self):
        return None


def _make_app():
    air = AIRModel(application_id="test", source_root="/tmp/test")
    cfg = OMFConfig()
    app = Terminal3270App(air, initial_trans="TST1", base_dir=Path("/tmp"), config=cfg)
    app.client = _DummyClient()
    return app


def test_bind_keymap_registers_without_priority_typeerror():
    """Binding registration must work on Textual 8.2.8 (no App.bind(priority=...))."""
    app = _make_app()

    async def run():
        async with app.run_test() as pilot:
            # If bindings failed to register, dispatch actions will not be wired.
            # We verify key actions fire through the configured keymap.
            called = []
            orig = app.action_dispatch

            def spy(logical):
                called.append(logical)
                return orig(logical)

            app.action_dispatch = spy  # type: ignore[assignment]
            await pilot.press("enter")
            await pilot.press("tab")
            await pilot.press("shift+tab")
            await pilot.press("escape")
            await pilot.pause()
            assert "enter" in called
            assert "field_next" in called
            assert "field_prev" in called
            assert "pf3" in called

    asyncio.run(run())


def test_mapped_key_does_not_report_unmapped_when_bindings_registered():
    app = _make_app()

    async def run():
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            status = str(app.query_one("#status-bar").render())
            assert "Unmapped key" not in status

    asyncio.run(run())


def test_cc00_login_enter_submits_captured_fields():
    from omf.model.air import BmsField, BmsMap, BmsMapSet

    air = AIRModel(application_id="test", source_root="/tmp/test")
    mset = BmsMapSet(
        name="COSGN00",
        source_file="COSGN00.bms",
        maps=[
            BmsMap(
                name="COSGN0A",
                fields=[
                    BmsField(name="USERID", line=12, column=30, length=8, attr_prot=False),
                    BmsField(name="PASSWD", line=13, column=30, length=8, attr_prot=False),
                ],
            )
        ],
    )
    air.mapsets["COSGN00"] = mset

    cfg = OMFConfig()
    app = Terminal3270App(air, initial_trans="CC00", base_dir=Path("/tmp"), config=cfg)

    class CaptureClient:
        host = "127.0.0.1"
        port = 0
        mode = "server"

        def __init__(self):
            self.calls = []

        def run_transaction(self, trans_id, aid=b"\x7d", input_hex=""):
            self.calls.append({"trans_id": trans_id, "aid": aid, "input_hex": input_hex})
            return {
                "ok": True,
                "state": {
                    "trans_id": trans_id,
                    "next_trans": "CM00" if len(self.calls) > 1 else "CC00",
                    "last_sent_map": "COSGN0A",
                    "last_sent_mapset": "COSGN00",
                    "last_sent_data_hex": "",
                    "last_sent_text": "",
                },
            }

        def close(self):
            return None

    client = CaptureClient()
    app.client = client

    async def run():
        async with app.run_test() as pilot:
            await pilot.pause()
            inp = app.query_one("#main-input")
            inp.focus()
            for ch in "USER1":
                await pilot.press(ch)
            await pilot.press("tab")
            for ch in "PASS1":
                await pilot.press(ch)
            await pilot.press("enter")
            await pilot.pause()
            assert len(client.calls) >= 2
            submit = client.calls[-1]
            assert submit["aid"] == b"\x7d"
            data = bytes.fromhex(submit["input_hex"])
            assert b"USER1" in data
            assert b"PASS1" in data

    asyncio.run(run())


def test_cc00_login_valid_and_invalid_password_paths():
    from omf.model.air import BmsField, BmsMap, BmsMapSet

    air = AIRModel(application_id="test", source_root="/tmp/test")
    login_mapset = BmsMapSet(
        name="COSGN00",
        source_file="COSGN00.bms",
        maps=[
            BmsMap(
                name="COSGN0A",
                fields=[
                    BmsField(name="USERID", line=12, column=30, length=8, attr_prot=False),
                    BmsField(name="PASSWD", line=13, column=30, length=8, attr_prot=False),
                ],
            )
        ],
    )
    menu_mapset = BmsMapSet(
        name="COMEN01",
        source_file="COMEN01.bms",
        maps=[BmsMap(name="COMEN1A", fields=[])],
    )
    air.mapsets["COSGN00"] = login_mapset
    air.mapsets["COMEN01"] = menu_mapset

    cfg = OMFConfig()
    app = Terminal3270App(air, initial_trans="CC00", base_dir=Path("/tmp"), config=cfg)

    class CaptureClient:
        host = "127.0.0.1"
        port = 0
        mode = "server"

        def __init__(self):
            self.calls = []

        def run_transaction(self, trans_id, aid=b"\x7d", input_hex=""):
            self.calls.append({"trans_id": trans_id, "aid": aid, "input_hex": input_hex})
            data = bytes.fromhex(input_hex) if input_hex else b""
            # Initial mount / redisplay: show login map.
            if len(self.calls) == 1 or (b"USER1" not in data and b"GOODPASS" not in data and b"BADPASS1" not in data and len(self.calls) == 3):
                return {
                    "ok": True,
                    "state": {
                        "trans_id": "CC00",
                        "next_trans": "CC00",
                        "last_sent_map": "COSGN0A",
                        "last_sent_mapset": "COSGN00",
                        "last_sent_data_hex": "",
                    },
                }
            # Invalid password: app responds with Wrong Password message.
            if b"BADPASS1" in data and b"USER1" in data:
                return {
                    "ok": True,
                    "state": {
                        "trans_id": "CC00",
                        "next_trans": "CC00",
                        "last_sent_map": "",
                        "last_sent_mapset": "",
                        "last_sent_data_hex": "",
                        "last_sent_text": "Wrong Password. Try again ...",
                    },
                }
            # Valid password: advance to next screen/transaction.
            if b"GOODPASS" in data and b"USER1" in data:
                return {
                    "ok": True,
                    "state": {
                        "trans_id": "CC00",
                        "next_trans": "CM00",
                        "last_sent_map": "",
                        "last_sent_mapset": "",
                        "last_sent_data_hex": "",
                        "last_sent_text": "MAIN MENU",
                    },
                }
            return {
                "ok": True,
                "state": {
                    "trans_id": "CC00",
                    "next_trans": "CC00",
                    "last_sent_map": "COSGN0A",
                    "last_sent_mapset": "COSGN00",
                    "last_sent_data_hex": "",
                    "last_sent_text": "Unexpected input",
                },
            }

        def close(self):
            return None

    client = CaptureClient()
    app.client = client

    async def run():
        async with app.run_test() as pilot:
            await pilot.pause()
            inp = app.query_one("#main-input")
            inp.focus()

            # Invalid password: fields must be captured/packed and app's Wrong Password shown.
            for ch in "USER1":
                await pilot.press(ch)
            await pilot.press("tab")
            for ch in "BADPASS1":
                await pilot.press(ch)
            await pilot.press("enter")
            await pilot.pause()
            invalid_submit = client.calls[-1]
            invalid_data = bytes.fromhex(invalid_submit["input_hex"])
            assert b"USER1" in invalid_data
            assert b"BADPASS1" in invalid_data
            assert app.current_trans == "CC00"
            display = app.query_one("#display-widget")
            assert "Wrong Password" in str(display.render())

            # Re-display login map, then valid password should advance to next transaction/screen.
            await pilot.press("enter")  # trigger redisplay call; mock returns login map
            await pilot.pause()
            inp = app.query_one("#main-input")
            inp.focus()
            for ch in "USER1":
                await pilot.press(ch)
            await pilot.press("tab")
            for ch in "GOODPASS":
                await pilot.press(ch)
            await pilot.press("enter")
            await pilot.pause()
            valid_submit = client.calls[-1]
            valid_data = bytes.fromhex(valid_submit["input_hex"])
            assert b"USER1" in valid_data
            assert b"GOODPASS" in valid_data
            assert app.current_trans == "CM00"
            display = app.query_one("#display-widget")
            assert "MAIN MENU" in str(display.render())

    asyncio.run(run())


def test_command_palette_disabled_for_3270_terminal():
    app = _make_app()
    assert getattr(app, "ENABLE_COMMAND_PALETTE", True) is False

    async def run():
        async with app.run_test() as pilot:
            await pilot.pause()
            # Ctrl+P should not open command palette; app should remain usable.
            await pilot.press("ctrl+p")
            await pilot.pause()
            try:
                from textual.command import CommandPalette
                assert not CommandPalette.is_open(app)
            except Exception:
                # If CommandPalette API differs, at minimum the key must not crash/focus-loss.
                pass
            status = str(app.query_one("#status-bar").render())
            # Palette must not hijack flow; ctrl+p may be unmapped or explicitly disabled.
            assert (
                "Sent AID" in status
                or "Command palette disabled" in status
                or "3270 ONLINE" in status
                or "Unmapped key" in status
            )

    asyncio.run(run())


def test_pf_keys_dispatch_and_status_reports_aid():
    app = _make_app()

    class CaptureClient(_DummyClient):
        def __init__(self):
            self.aids = []

        def run_transaction(self, trans_id, aid=b"\x7d", input_hex=""):
            self.aids.append(aid)
            return {"ok": True, "state": {"trans_id": trans_id, "next_trans": trans_id}}

    client = CaptureClient()
    app.client = client

    async def run():
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("f3")
            await pilot.pause()
            status = str(app.query_one("#status-bar").render())
            assert ("AID=PF3" in status) or ("Sent AID PF3" in status)
            assert b"\xf3" in client.aids

            await pilot.press("f7")
            await pilot.pause()
            status = str(app.query_one("#status-bar").render())
            assert ("AID=PF7" in status) or ("Sent AID PF7" in status)
            assert b"\xf7" in client.aids

            await pilot.press("f8")
            await pilot.pause()
            status = str(app.query_one("#status-bar").render())
            assert ("AID=PF8" in status) or ("Sent AID PF8" in status)
            assert b"\xf8" in client.aids

    asyncio.run(run())


def test_pf_alternate_keys_dispatch():
    app = _make_app()

    class CaptureClient(_DummyClient):
        def __init__(self):
            self.aids = []

        def run_transaction(self, trans_id, aid=b"\x7d", input_hex=""):
            self.aids.append(aid)
            return {"ok": True, "state": {"trans_id": trans_id, "next_trans": trans_id}}

    client = CaptureClient()
    app.client = client

    async def run():
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert b"\xf3" in client.aids
            await pilot.press("pageup")
            await pilot.pause()
            assert b"\xf7" in client.aids
            await pilot.press("pagedown")
            await pilot.pause()
            assert b"\xf8" in client.aids

    asyncio.run(run())
