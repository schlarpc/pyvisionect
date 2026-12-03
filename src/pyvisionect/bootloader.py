"""The Visionect bootloader's firmware-update conversation, sans-io.

A Visionect frame told to reboot dials the server *before* its application
runs, and speaks a different protocol from the one ``pyvisionect`` handles. Left
unanswered it gives up and boots; answered with an offer and a firmware file it
flashes the file. This module is that conversation and nothing else: bytes in,
bytes out, a clock handed in by the caller. No sockets, no asyncio, no Flask.
Like ``pyvisionect.session.DeviceConnection``, ``feed_at`` returns events,
``drain`` returns bytes to send, and ``advance`` runs the timers.

What is known, and what is not, is in ``docs/bootloader.md``.
It was measured from captures of Visionect's own Software Suite flashing a
32" Place & Play (bootloader 6.3.3830, firmware 7.4.4407 and 7.3.4358).
Everything unexpected is rejected rather than guessed at.

All integers are little-endian. Every message starts with the word
``0xF0000002`` (bytes ``02 00 00 f0``); the second word says what it is::

    0  hello   frame -> server, 88 bytes
    1  offer / ack, 16 bytes each way
    2  firmware record, server -> frame, 24-byte header + payload
"""

from __future__ import annotations

import enum
import struct
from collections.abc import Callable
from dataclasses import dataclass

__all__ = [
    "ACK_SIZE",
    "FLAGS_LAST",
    "FLAGS_MORE",
    "FLAGS_MORE_ALT",
    "FLAG_ENCRYPTED",
    "FLAG_LAST",
    "FLAG_LZ4",
    "HELLO_SIZE",
    "MAGIC",
    "MAGIC_BYTES",
    "OFFER_SIZE",
    "RECORD_HEADER_SIZE",
    "Ack",
    "BlockAcked",
    "BootloaderError",
    "BootloaderSession",
    "Event",
    "Failed",
    "Finished",
    "Hello",
    "HelloReceived",
    "OfferSent",
    "Record",
    "TrailingData",
    "SessionConfig",
    "State",
    "encode_ack",
    "encode_hello",
    "encode_offer",
    "is_bootloader_hello",
    "parse_ack",
    "parse_hello",
    "walk_firmware",
]

MAGIC = 0xF0000002
MAGIC_BYTES = struct.pack("<I", MAGIC)
HELLO_SIZE = 88
OFFER_SIZE = 16
ACK_SIZE = 16
RECORD_HEADER_SIZE = 24

_KIND_HELLO = 0
_KIND_OFFER = 1  # also the ack
_KIND_RECORD = 2
_NO_BLOCK = 0xFFFF  # the constant that follows the block index in an offer or ack

FLAG_LZ4 = 0x0001
"""Record flag bit 0: the payload is LZ4-compressed (``docs/firmware.md``)."""
FLAG_LAST = 0x0004
"""Record flag bit 2: the last record of the file."""
FLAG_ENCRYPTED = 0x0008
"""Record flag bit 3: the payload is encrypted. Set on every vendor record."""
_FLAGS_KNOWN = FLAG_LZ4 | FLAG_LAST | FLAG_ENCRYPTED
_CIPHER_BLOCK = 16

FLAGS_MORE = FLAG_ENCRYPTED | FLAG_LZ4  # 0x09
"""Record flags word on nearly every record but the last."""
FLAGS_MORE_ALT = FLAG_ENCRYPTED  # 0x08
"""An encrypted record LZ4 did not shrink, so it is stored uncompressed. Seen
once in most builds, never in others (7.4.4407 block 130); the frame acks it like
any other (measured on 7.4.4407)."""
FLAGS_LAST = FLAG_ENCRYPTED | FLAG_LAST | FLAG_LZ4  # 0x0d
"""Record flags word on the last record."""


class BootloaderError(ValueError):
    """A message or file that is not what the bootloader protocol allows."""


# -- hello --------------------------------------------------------------------


@dataclass(frozen=True)
class Hello:
    """The frame's first message: the 8-byte header and a ``StartV3`` body.

    Word layout (index: meaning). Names follow the vendor gateway's ``StartV3``
    struct in ``docs/firmware.md``; values are from the one capture.

    ====  =========================================================
    0     magic
    1     0 (message kind: hello)
    2     ``FW``: checksum of the firmware the frame runs now
    3     ``HW``: hardware id word (0xffffffff in the capture)
    4     ``Space``: bytes available for the image (0x000a0000)
    5-8   the 16-byte device id (bytes 20..35)
    9-11  firmware major, minor, revision
    12-14 bootloader major, minor, revision
    15    hardware name id
    16-18 hardware major, minor, revision (BOM)
    19    ``HWFWInterface`` (0)
    20    ``HeartbeatInterval`` (0x1e)
    21    display id
    ====  =========================================================
    """

    current_checksum: int
    device_id: bytes
    """The 16 bytes ``pyvisionect`` calls the device id: bytes 20..35."""
    firmware: tuple[int, int, int]
    bootloader: tuple[int, int, int]
    hardware_name_id: int
    hardware: tuple[int, int, int]
    display_id: int
    space: int
    """Bytes the frame has for the image; a larger file is refused before the offer."""
    hardware_word: int = 0xFFFFFFFF
    hw_fw_interface: int = 0
    heartbeat_interval: int = 0x1E

    @property
    def uuid(self) -> str:
        """The device id as the canonical 8-4-4-4-12 string."""
        h = self.device_id.hex()
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"

    def describe(self) -> str:
        fw = ".".join(map(str, self.firmware))
        bl = ".".join(map(str, self.bootloader))
        hw = ".".join(map(str, self.hardware))
        return (
            f"firmware {fw} checksum {self.current_checksum:08x}, bootloader {bl}, "
            f"hardware {hw} (name id {self.hardware_name_id}), display id {self.display_id}, "
            f"space {self.space}"
        )


def is_bootloader_hello(head: bytes) -> bool:
    """Whether the first bytes of a connection open a bootloader hello.

    Cheap enough to run on every connection. A normal ``pyvisionect`` frame
    opens with its protocol version, a little-endian ``uint32`` equal to 3, so
    it cannot collide with ``02 00 00 f0``. With fewer than 8 bytes only the
    magic can be checked.
    """
    if len(head) < 4 or head[:4] != MAGIC_BYTES:
        return False
    return len(head) < 8 or head[4:8] == b"\x00\x00\x00\x00"


def parse_hello(data: bytes) -> Hello:
    """Decode an 88-byte hello. Anything else raises ``BootloaderError``."""
    if len(data) != HELLO_SIZE:
        raise BootloaderError(f"a hello is {HELLO_SIZE} bytes, got {len(data)}")
    words = struct.unpack("<22I", data)
    if words[0] != MAGIC:
        raise BootloaderError(f"bad magic {words[0]:#010x}")
    if words[1] != _KIND_HELLO:
        raise BootloaderError(f"message kind {words[1]} is not a hello")
    return Hello(
        current_checksum=words[2],
        device_id=data[20:36],
        firmware=(words[9], words[10], words[11]),
        bootloader=(words[12], words[13], words[14]),
        hardware_name_id=words[15],
        hardware=(words[16], words[17], words[18]),
        display_id=words[21],
        space=words[4],
        hardware_word=words[3],
        hw_fw_interface=words[19],
        heartbeat_interval=words[20],
    )


def encode_hello(hello: Hello) -> bytes:
    """Build a hello (for tests and simulators; the server never sends one)."""
    if len(hello.device_id) != 16:
        raise BootloaderError(f"a device id is 16 bytes, got {len(hello.device_id)}")
    words = (
        MAGIC,
        _KIND_HELLO,
        hello.current_checksum,
        hello.hardware_word,
        hello.space,
        *struct.unpack("<4I", hello.device_id),
        *hello.firmware,
        *hello.bootloader,
        hello.hardware_name_id,
        *hello.hardware,
        hello.hw_fw_interface,
        hello.heartbeat_interval,
        hello.display_id,
    )
    return struct.pack("<22I", *words)


# -- offer and ack ------------------------------------------------------------


def encode_offer(checksum: int) -> bytes:
    """The server's offer: magic, 1, block 0 / ``ffff``, the target checksum."""
    if not 0 <= checksum <= 0xFFFFFFFF:
        raise BootloaderError(f"checksum {checksum} is not a uint32")
    return struct.pack("<IIHHI", MAGIC, _KIND_OFFER, 0, _NO_BLOCK, checksum)


def encode_ack(block: int) -> bytes:
    """What the frame sends after each record (for tests and simulators)."""
    if not 1 <= block <= 0xFFFF:
        raise BootloaderError(f"block {block} out of range")
    return struct.pack("<IIHHI", MAGIC, _KIND_OFFER, block, _NO_BLOCK, 0)


@dataclass(frozen=True)
class Ack:
    block: int


def parse_ack(data: bytes) -> Ack:
    """Decode a 16-byte ack. Anything that is not exactly the observed shape
    (magic, 1, block, ``ffff``, 0) raises ``BootloaderError``."""
    if len(data) != ACK_SIZE:
        raise BootloaderError(f"an ack is {ACK_SIZE} bytes, got {len(data)}")
    magic, kind, block, marker, tail = struct.unpack("<IIHHI", data)
    if magic != MAGIC:
        raise BootloaderError(f"bad magic {magic:#010x}")
    if kind != _KIND_OFFER:
        raise BootloaderError(f"message kind {kind} is not an ack")
    if marker != _NO_BLOCK or tail != 0:
        raise BootloaderError(f"unexpected ack trailer {marker:#06x} {tail:#010x}")
    if block == 0:
        raise BootloaderError("ack for block 0")
    return Ack(block)


# -- firmware file ------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    """One firmware record: where it sits in the file and what its header says."""

    index: int
    """1-based block number, the one the frame acks."""
    offset: int
    size: int
    """Whole record: header plus payload."""
    flags: int

    @property
    def end(self) -> int:
        return self.offset + self.size


def walk_firmware(data: bytes) -> list[Record]:
    """Split a firmware file into its records using the header's length field.

    A record is a 24-byte header -- ``magic, 2`` then ``uint16 index, flags,
    length, uncompressed, padding, reserved`` and a ``uint32`` CRC-32 of the
    plaintext (``docs/firmware.md``) -- followed by ``length`` payload bytes;
    the next record starts right after. The payload is encrypted, so the magic
    is never searched for. The walk is checked, not trusted: it must start at
    byte 0, number the blocks 1..N with no gap, and land exactly on the end of
    the file. Each record's flags must have the encrypted bit (3) set, the
    last-record bit (2) set on the last record only, the LZ4 bit (0) either
    way, and no other bit. Each payload must be a whole number of 16-byte
    cipher blocks, with fewer than 16 bytes of padding.

    Raises ``BootloaderError`` with the offset and the reason otherwise.
    """
    if not data:
        raise BootloaderError("the firmware file is empty")
    records: list[Record] = []
    offset = 0
    total = len(data)
    while offset < total:
        if total - offset < RECORD_HEADER_SIZE:
            raise BootloaderError(
                f"truncated: {total - offset} bytes left at offset {offset}, "
                f"a record header is {RECORD_HEADER_SIZE}"
            )
        magic, kind, index, flags, length, _uncompressed, padding = struct.unpack_from(
            "<IIHHHHH", data, offset
        )
        if magic != MAGIC or kind != _KIND_RECORD:
            raise BootloaderError(f"no record header at offset {offset}")
        if index != len(records) + 1:
            raise BootloaderError(f"block {index} at offset {offset}, expected {len(records) + 1}")
        if length == 0:
            raise BootloaderError(f"block {index} has no payload")
        end = offset + RECORD_HEADER_SIZE + length
        if end > total:
            raise BootloaderError(
                f"truncated: block {index} needs {end - total} more bytes than the file has"
            )
        last = end == total
        if flags & ~_FLAGS_KNOWN:
            raise BootloaderError(f"block {index} has unknown flags bits in {flags:#06x}")
        if not flags & FLAG_ENCRYPTED:
            raise BootloaderError(f"block {index} has flags {flags:#06x}, not encrypted")
        if last and not flags & FLAG_LAST:
            raise BootloaderError(
                f"block {index} has flags {flags:#06x}, without the last-block bit (last block)"
            )
        if not last and flags & FLAG_LAST:
            raise BootloaderError(
                f"block {index} has flags {flags:#06x} "
                "(it is flagged as the last block but the file goes on)"
            )
        if length % _CIPHER_BLOCK:
            raise BootloaderError(
                f"block {index} payload is {length} bytes, not a multiple of {_CIPHER_BLOCK}"
            )
        if padding >= _CIPHER_BLOCK:
            raise BootloaderError(f"block {index} claims {padding} bytes of padding")
        records.append(Record(index, offset, end - offset, flags))
        offset = end
    return records


# -- the session ---------------------------------------------------------------


class State(enum.Enum):
    WAIT_HELLO = "wait_hello"
    SETTLING = "settling"  # offer sent, first record not yet
    WAIT_ACK = "wait_ack"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True)
class SessionConfig:
    hello_timeout_s: float = 30.0
    """Longest to wait for the complete hello (it arrived 0.45 s after connect)."""
    settle_s: float = 1.3
    """Pause between the offer and the first record. The Suite's was 1.3 s while
    it downloaded the file; whether the frame needs any is not known, so it is
    kept."""
    ack_timeout_s: float = 15.0
    """Longest to wait for one ack. 15 s is the vendor gateway's per-block reply
    timeout (``docs/firmware.md``); the slowest ack observed was 1.7 s. Also
    bounds how long the asyncio driver waits for a write to drain."""


class Event:
    """Base class of what the session reports."""


@dataclass(frozen=True)
class HelloReceived(Event):
    hello: Hello


@dataclass(frozen=True)
class OfferSent(Event):
    checksum: int


@dataclass(frozen=True)
class BlockAcked(Event):
    block: int
    total: int


@dataclass(frozen=True)
class Finished(Event):
    blocks: int


@dataclass(frozen=True)
class TrailingData(Event):
    """Bytes the frame sent after acknowledging the last block. They are
    discarded; the transfer stays ``DONE``, since every record was acked."""

    size: int


@dataclass(frozen=True)
class Failed(Event):
    reason: str
    blocks_acked: int
    """Blocks acknowledged. Zero does not rule out an unacknowledged write."""
    sent_any_record: bool
    """Whether any firmware record went out (the flash may have begun)."""


class BootloaderSession:
    """One bootloader conversation, from the frame's hello to the last ack.

    ``feed_at(data, now)`` takes bytes from the frame and returns events;
    ``advance(now)`` runs the timers; ``drain()`` returns the bytes to send.
    ``now`` is any monotonic clock, supplied by the caller. ``feed_eof(now)``
    reports that the frame closed the connection.

    A hello whose ``Space`` is smaller than the firmware file is refused, and
    ``accept_hello`` may refuse one (wrong hardware, wrong device) by returning
    a reason; either way the session fails having sent nothing at all.
    """

    def __init__(
        self,
        firmware: bytes,
        target_checksum: int,
        *,
        accept_hello: Callable[[Hello], str | None] | None = None,
        config: SessionConfig | None = None,
        now: float = 0.0,
    ) -> None:
        self.records = walk_firmware(firmware)
        encode_offer(target_checksum)  # range check
        self._firmware = firmware
        self.target_checksum = target_checksum
        self._accept_hello = accept_hello
        self.config = config or SessionConfig()
        self.state = State.WAIT_HELLO
        self.hello: Hello | None = None
        self.error = ""
        self.acked = 0
        self._sent = 0  # records written so far
        self._in = bytearray()
        self._out = bytearray()
        self._deadline: float | None = now + self.config.hello_timeout_s

    @property
    def total(self) -> int:
        return len(self.records)

    @property
    def finished(self) -> bool:
        return self.state in (State.DONE, State.FAILED)

    @property
    def sent_any_record(self) -> bool:
        """Whether a firmware record has been queued to go out."""
        return self._sent > 0

    def drain(self) -> bytes:
        data = bytes(self._out)
        self._out.clear()
        return data

    # -- inputs ------------------------------------------------------------

    def feed_at(self, data: bytes, now: float) -> list[Event]:
        if self.finished:
            if data and self.state is State.DONE:
                return [TrailingData(len(data))]
            return []
        self._in += data
        events: list[Event] = []
        while not self.finished:
            if self.state is State.WAIT_HELLO:
                if not self._take_hello(events, now):
                    break
            elif self.state in (State.WAIT_ACK, State.SETTLING):
                if not self._take_ack(events, now):
                    break
            else:  # pragma: no cover - finished states leave the loop
                break
        return events

    def feed_eof(self, now: float) -> list[Event]:
        """The frame closed the connection."""
        if self.finished:
            return []
        if self.state is State.WAIT_HELLO:
            return self._fail("the frame closed the connection before its hello", now)
        return self._fail(
            f"the frame closed the connection after block {self.acked} of {self.total}", now
        )

    def abort(self, reason: str, now: float) -> list[Event]:
        """Stop the transfer for a reason found outside the session, such as
        a transport error. Does nothing once finished."""
        if self.finished:
            return []
        return self._fail(reason, now)

    def advance(self, now: float) -> list[Event]:
        if self.finished or self._deadline is None or now < self._deadline:
            return []
        if self.state is State.SETTLING:
            self._send_next(now)
            return []
        if self.state is State.WAIT_HELLO:
            return self._fail("no complete hello from the frame", now)
        return self._fail(
            f"no ack for block {self._sent} within {self.config.ack_timeout_s:g} s "
            f"({self.acked} of {self.total} acknowledged)",
            now,
        )

    # -- internals -----------------------------------------------------------

    def _fail(self, reason: str, now: float) -> list[Event]:
        self.state = State.FAILED
        self.error = reason
        self._deadline = None
        self._in.clear()
        self._out.clear()
        return [Failed(reason, self.acked, self._sent > 0)]

    def _take_hello(self, events: list[Event], now: float) -> bool:
        head = bytes(self._in[:8])
        # Wait for more while what is here could still be a hello.
        if head[: min(4, len(head))] != MAGIC_BYTES[: min(4, len(head))] or (
            len(head) >= 8 and not is_bootloader_hello(head)
        ):
            events.extend(self._fail("not a bootloader hello", now))
            return False
        if len(self._in) < HELLO_SIZE:
            return False
        raw = bytes(self._in[:HELLO_SIZE])
        del self._in[:HELLO_SIZE]
        try:
            hello = parse_hello(raw)
        except BootloaderError as exc:
            events.extend(self._fail(str(exc), now))
            return False
        self.hello = hello
        events.append(HelloReceived(hello))
        if len(self._firmware) > hello.space:
            # The vendor gateway refuses here too ("no enough space on device").
            events.extend(
                self._fail(
                    f"the firmware is {len(self._firmware)} bytes but the frame has "
                    f"room for {hello.space}",
                    now,
                )
            )
            return False
        if self._accept_hello is not None:
            refusal = self._accept_hello(hello)
            if refusal:
                events.extend(self._fail(refusal, now))
                return False
        self._out += encode_offer(self.target_checksum)
        events.append(OfferSent(self.target_checksum))
        self.state = State.SETTLING
        self._deadline = now + self.config.settle_s
        return True

    def _send_next(self, now: float) -> None:
        record = self.records[self._sent]
        self._out += self._firmware[record.offset : record.end]
        self._sent += 1
        self.state = State.WAIT_ACK
        self._deadline = now + self.config.ack_timeout_s

    def _take_ack(self, events: list[Event], now: float) -> bool:
        if not self._in:
            return False
        if self.state is State.SETTLING:
            # The frame has been told nothing yet that it could answer.
            events.extend(self._fail("the frame sent data before the first block", now))
            return False
        if len(self._in) < ACK_SIZE:
            if self._in[: min(4, len(self._in))] != MAGIC_BYTES[: min(4, len(self._in))]:
                events.extend(self._fail("bad ack", now))
            return False
        raw = bytes(self._in[:ACK_SIZE])
        del self._in[:ACK_SIZE]
        try:
            ack = parse_ack(raw)
        except BootloaderError as exc:
            events.extend(self._fail(f"bad ack: {exc}", now))
            return False
        if ack.block != self._sent:
            events.extend(
                self._fail(f"ack for block {ack.block} while waiting for block {self._sent}", now)
            )
            return False
        self.acked = ack.block
        events.append(BlockAcked(ack.block, self.total))
        if self.acked == self.total:
            self.state = State.DONE
            self._deadline = None
            events.append(Finished(self.total))
            if self._in:
                events.append(TrailingData(len(self._in)))
                self._in.clear()
            return False
        self._send_next(now)
        if self._in:
            # Stop and wait: the frame has not seen the record just sent.
            events.extend(self._fail("the frame sent data before the next block", now))
            return False
        return True
