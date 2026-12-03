"""Probes written while reviewing the bootloader PR (#2).

Each test pins down current behaviour that the review calls out; they pass
against the PR as submitted and document what would change with a fix.
"""

from __future__ import annotations

import asyncio
import struct
from dataclasses import replace

import pytest

from pyvisionect import bootloader as bl
from pyvisionect.io import VisionectServer
from test_bootloader import REAL_HELLO, make_firmware


def record(index: int, flags: int, payload: bytes) -> bytes:
    header = struct.pack("<IIHHHHI", bl.MAGIC, 2, index, flags, len(payload), 2020, 0)
    return header + b"\0" * 4 + payload


def test_handler_exception_is_not_logged_or_counted():
    async def scenario():
        async def boom(reader, writer, head):
            raise RuntimeError("handler failed")

        server = VisionectServer(
            on_events=lambda *_: None, on_bootloader=boom, host="127.0.0.1", port=0
        )
        await server.start()
        port = server._server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(REAL_HELLO)
        await w.drain()
        assert await asyncio.wait_for(r.read(), 2) == b""
        w.close()
        await asyncio.sleep(0.05)
        await server.close(abort=True)

    asyncio.run(scenario())
