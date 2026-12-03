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


def test_last_block_uncompressed_is_refused():
    # docs/firmware.md: bit0 = LZ4, bit2 = last, bit3 = encrypted. 0x08 is an
    # encrypted block LZ4 did not shrink; the same can happen on the last block
    # (0x0c), and walk_firmware refuses it.
    data = record(1, 0x09, b"a" * 16) + record(2, 0x0C, b"b" * 16)
    with pytest.raises(bl.BootloaderError):
        bl.walk_firmware(data)


def test_trailing_bytes_with_last_ack_turn_done_into_failed():
    fw = make_firmware([b"a" * 16])
    s = bl.BootloaderSession(fw, 1, config=bl.SessionConfig(settle_s=0))
    s.feed_at(REAL_HELLO, 0)
    s.advance(0)
    s.drain()
    events = s.feed_at(bl.encode_ack(1) + b"\x00", 0.1)
    assert s.acked == s.total == 1
    assert s.state is bl.State.FAILED  # every record acked, yet reported FAILED
    assert any(isinstance(e, bl.BlockAcked) for e in events)


def test_data_after_done_flips_state_to_failed():
    fw = make_firmware([b"a" * 16])
    s = bl.BootloaderSession(fw, 1, config=bl.SessionConfig(settle_s=0))
    s.feed_at(REAL_HELLO, 0)
    s.advance(0)
    s.feed_at(bl.encode_ack(1), 0.1)
    assert s.state is bl.State.DONE
    s.feed_at(b"x", 0.2)
    assert s.state is bl.State.FAILED


def test_encode_hello_drops_device_id_tail():
    hello = bl.parse_hello(REAL_HELLO)
    odd = replace(hello, device_id=hello.device_id[:12] + b"\x01\x02\x03\x04")
    assert bl.parse_hello(bl.encode_hello(odd)).device_id != odd.device_id


def test_space_word_is_not_checked():
    # Word 4 is StartV3.Space per docs/firmware.md: 0x000a0000 = 655360 bytes.
    big = make_firmware([b"z" * 60000] * 11)  # ~660 KB, more than Space
    s = bl.BootloaderSession(big, 1)
    events = s.feed_at(REAL_HELLO, 0)
    assert any(isinstance(e, bl.OfferSent) for e in events)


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
