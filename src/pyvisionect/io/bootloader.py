"""Asyncio driver for an explicitly authorized bootloader transfer.

The application chooses the build and device before rebooting it. No file is
downloaded here, and a transfer is never retried. A successful return means
all records were acknowledged; verify the version on the next normal status.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import struct
import time
from collections.abc import Callable

from ..bootloader import BootloaderSession, Event, Hello, SessionConfig, State, TrailingData
from .firmware import Build, RepositoryError

__all__ = ["run_bootloader"]

log = logging.getLogger(__name__)


def _hello_refusal(build: Build, device_id: bytes, hello: Hello) -> str | None:
    if hello.device_id != device_id:
        return f"unexpected device {hello.uuid}"
    if hello.bootloader[:2] != (6, 3):
        return "firmware transfer has only been measured on bootloader 6.3"
    if hello.hardware != build.hardware:
        return "the firmware is for a different hardware revision"
    if hello.hardware_name_id != build.hardware_name_id:
        return "the firmware is for a different hardware name id"
    if hello.display_id != build.display_id:
        return "the firmware is for a different display"
    return None


async def run_bootloader(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    first: bytes,
    *,
    firmware: bytes,
    build: Build,
    device_id: bytes,
    on_events: Callable[[list[Event]], None] | None = None,
    config: SessionConfig | None = None,
    clock: Callable[[], float] = time.monotonic,
    allow_unpinned: bool = False,
) -> BootloaderSession:
    """Transfer firmware on a connection handed to ``on_bootloader``.

    ``first`` contains the bytes already read by the listener. The remaining
    hello is read with the session's hello timeout. The device id, bootloader
    family, hardware revision, hardware name and display must all match
    before an offer is sent. Firmware must pass structural validation and
    any known SHA-256 pin before the connection is used.

    Only builds with a SHA-256 pin in
    :data:`pyvisionect.io.firmware.KNOWN_SHA256` are flashed by default. Those
    are the builds measured on hardware; anything else came over plain HTTP
    with nothing to check it against, so a substituted file could interrupt
    a flash part way. ``allow_unpinned=True`` is the explicit opt-in to flash
    such a build anyway; without it ``RepositoryError`` is raised before
    anything is sent.

    Returns the session in ``DONE`` or ``FAILED``. Inspect ``error``, ``acked``
    and ``sent_any_record`` on failure. Protocol and network errors stop the
    transfer; cancellation propagates. The socket closes on every exit,
    including exceptions from the synchronous event callback.

    ``DONE`` is transfer completion, not confirmation of the installed
    firmware. Keep the requested version/checksum until the device reconnects
    and reports them. An interrupted transfer may need a power cycle or the
    vendor's USB Configurator; it is never automatically restarted.
    """
    try:
        if len(device_id) != 16:
            raise ValueError("device_id must contain 16 bytes")
        build.validate_firmware(firmware)
        if not build.pinned and not allow_unpinned:
            raise RepositoryError(
                f"firmware {build.checksum_hex} has no trusted SHA-256 pin; "
                "pass allow_unpinned=True to flash it anyway"
            )
        session = BootloaderSession(
            firmware, build.checksum,
            accept_hello=lambda hello: _hello_refusal(build, device_id, hello),
            config=config, now=clock(),
        )

        def emit(events: list[Event]) -> None:
            for event in events:
                if isinstance(event, TrailingData):
                    log.warning(
                        "bootloader for %s sent %d unexpected bytes after the last "
                        "ack; the transfer is still complete",
                        session.hello.uuid if session.hello else "?",
                        event.size,
                    )
            if events and on_events is not None:
                on_events(events)

        async def flush() -> None:
            data = session.drain()
            if data:
                writer.write(data)
                async with asyncio.timeout(session.config.ack_timeout_s):
                    await writer.drain()

        # asyncio.timeout, not wait_for: before Python 3.12, wait_for can turn
        # a cancellation that lands as its timeout fires into a TimeoutError,
        # which the read loop below would swallow and carry on flashing.
        try:
            emit(session.feed_at(first, clock()))
            while not session.finished:
                await flush()
                try:
                    async with asyncio.timeout(0.05):
                        data = await reader.read(65536)
                except TimeoutError:
                    data = None
                now = clock()
                if data == b"":
                    emit(session.feed_eof(now))
                    break
                if data:
                    emit(session.feed_at(data, now))
                emit(session.advance(now))
            await flush()
        except TimeoutError:
            # Only flush() can raise this: the frame stopped reading.
            emit(
                session.abort(
                    f"timed out sending to the frame after block {session.acked} "
                    f"of {session.total}",
                    clock(),
                )
            )
        except OSError as exc:
            emit(
                session.abort(
                    f"connection error after block {session.acked} of {session.total}: {exc}",
                    clock(),
                )
            )
        except asyncio.CancelledError:
            emit(session.feed_eof(clock()))
            raise

        if session.state is State.DONE:
            # The Suite resets 4.6 ms after the last ack. Preserve the reset
            # and a short gap, as in the measured Tesserae implementation.
            await asyncio.sleep(0.05)
            sock = writer.get_extra_info("socket")
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        return session
    finally:
        writer.transport.abort()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
