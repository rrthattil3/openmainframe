"""Regression tests for native CICS bridge field handling."""

import ctypes
import socket
import struct
import threading
from pathlib import Path


def _be_s32(val: int) -> bytes:
    return struct.pack(">i", int(val))


def _from_be_s32(buf: ctypes.Array) -> int:
    return struct.unpack(">i", bytes(buf[:4]))[0]


def _start_mock_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    received = {}

    def run():
        conn, _ = srv.accept()
        with conn:
            data = b""
            while b"\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            received["line"] = data.decode("latin-1", errors="replace").strip()
            # RESP|RESP2|RET_LEN|HEX_BUF|HEX_KEY
            conn.sendall(b"0|0|0||\n")
        srv.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return port, received, t


def test_omfcics_does_not_overread_adjacent_16byte_fields():
    repo = Path(__file__).resolve().parents[2]
    lib_path = repo / ".omf" / "build" / "libomfbridge.dylib"
    if not lib_path.exists():
        lib_path = repo / "src" / "omf" / "native" / "libomfbridge.dylib"
    lib = ctypes.CDLL(str(lib_path))
    lib.omf_bridge_init.argtypes = [ctypes.c_char_p, ctypes.c_int]
    lib.omf_bridge_init.restype = None
    lib.OMFCICS.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    lib.OMFCICS.restype = None

    port, received, t = _start_mock_server()
    lib.omf_bridge_init(b"127.0.0.1", port)

    # Simulate adjacent COBOL fixed-length fields: CMD(16)+ARG1(16)+ARG2(16)
    block = (ctypes.c_char * 48)()
    raw = b"READ            " + b"USRSEC          " + b"                "
    for i, b in enumerate(raw):
        block[i] = b

    buf = ctypes.create_string_buffer(80)
    key = ctypes.create_string_buffer(b"USER0001".ljust(32, b"\x00"), 32)
    length = (ctypes.c_ubyte * 4)(*_be_s32(80))
    flags = (ctypes.c_ubyte * 4)(*_be_s32(0))
    resp = (ctypes.c_ubyte * 4)(*_be_s32(-1))
    resp2 = (ctypes.c_ubyte * 4)(*_be_s32(-1))

    lib.OMFCICS(
        ctypes.cast(block, ctypes.c_char_p),
        ctypes.cast(ctypes.addressof(block) + 16, ctypes.c_char_p),
        ctypes.cast(ctypes.addressof(block) + 32, ctypes.c_char_p),
        buf,
        key,
        ctypes.cast(length, ctypes.c_void_p),
        ctypes.cast(flags, ctypes.c_void_p),
        ctypes.cast(resp, ctypes.c_void_p),
        ctypes.cast(resp2, ctypes.c_void_p),
    )

    t.join(timeout=5)
    line = received.get("line", "")
    parts = line.split("|")
    assert parts[0] == "READ"
    assert parts[1] == "USRSEC"
    assert _from_be_s32(resp) == 0
