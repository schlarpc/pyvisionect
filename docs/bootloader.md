# Visionect bootloader firmware update protocol

What a Visionect frame's bootloader says when it is flashed over the network,
as measured from packet captures. `pyvisionect.bootloader` implements it
without I/O; `pyvisionect.io.bootloader` drives it on asyncio streams.

[firmware.md](firmware.md) describes the same protocol as the vendor gateway
implements it (firmware protocol v3, `0xF0000002`): the `StartV3`, `Control`
and `DataV2` structs, the flag bits and the container format. The field names
below come from there. Where the capture disagrees with that reading, the
capture wins, and firmware.md records the correction.

## Using the asyncio driver

Load the file and install the handler before rebooting the chosen frame.
This factory creates a handler for one transfer to one device:

```python
import asyncio

from pyvisionect.bootloader import HELLO_SIZE, State, parse_hello
from pyvisionect.io.bootloader import run_bootloader


def firmware_handler(build, firmware, device_id):
    pending = True

    async def handle(reader, writer, first):
        nonlocal pending
        hello_bytes = first + await asyncio.wait_for(
            reader.readexactly(HELLO_SIZE - len(first)), timeout=30,
        )
        hello = parse_hello(hello_bytes)
        if hello.device_id != device_id or not pending:
            return
        pending = False
        session = await run_bootloader(
            reader, writer, hello_bytes,
            firmware=firmware, build=build, device_id=device_id,
            on_events=lambda events: print(events),
            # allow_unpinned=True,  # only to flash a build with no SHA-256 pin
        )
        if session.state is State.FAILED:
            print(session.error, "records sent:", session.sent_any_record)
        else:
            print("Transfer complete; waiting for a normal status to verify it")

    return handle
```

For an existing `VisionectServer`, select and prepare the file in a worker
thread, then install the handler and send the reboot:

```python
from pathlib import Path

from pyvisionect.io.firmware import FirmwareRepository, compatible

repo = FirmwareRepository(Path("firmware-cache"))
if not await asyncio.to_thread(repo.refresh) and repo.builds() is None:
    raise RuntimeError(repo.last_error)

# Use the hardware and display from the selected device's status.
choices = compatible(
    repo.builds() or [], hardware=(1, 1, 0),
    hardware_name_id=8, display_id=3255107884,
)
build = next(b for b in choices if b.checksum == target_checksum)
firmware = await asyncio.to_thread(repo.fetch, build)
conn = server.connection_for(device_id)  # 16-byte id, not the UUID string
if conn is None:
    raise RuntimeError("Wait for the frame to connect before rebooting it")
server.on_bootloader = firmware_handler(build, firmware, device_id)
conn.reboot()
await server.flush(device_id)
```

`run_bootloader` only flashes builds with a SHA-256 pin in
`pyvisionect.io.firmware.KNOWN_SHA256` (`build.pinned`): the two measured on
hardware. Any other build came over plain HTTP with nothing to check it
against, and a substituted file could stop a flash part way, so it raises
`RepositoryError` before sending anything unless the caller passes
`allow_unpinned=True`.

The application owns the pending-request timeout and final verification.
On a subsequent `StatusReceived` for this device, compare the status fields
`Firmware` (a dict with `major`, `minor`, `revision`) and `FirmwareID` with
`build.version` and `build.checksum`. Keep serving the normal protocol while waiting. A completed
transfer alone does not prove the new firmware booted.

## What was measured

Two captures of Visionect's own Software Suite 7.6.5 flashing a Place & Play 32"
(hardware 1.1.0, hardware name id 8, display id 3255107884), bootloader 6.3.3830:
from firmware 7.4.4407 (`2cb91ed6`) to 7.3.4358 (`a529a106`), and back to
7.4.4407. One frame, two builds. The tables below quote the first; the second has
the same shape, and replaying it through the module reproduces all 233336 bytes
the Suite sent. A decoder over the capture reproduces every
message below byte for byte, including the 232064-byte file the server relayed,
which is identical to the body the Suite downloaded from the repository.

All integers are little-endian. Every bootloader message starts with the word
`0xF0000002` (bytes `02 00 00 f0`, the firmware protocol v3 `Header.Version`);
the second word (`Header.Type`) says what it is.

## The conversation

1. The frame is told to reboot with an ordinary command packet (`CommandType 1`).
   About 12 s later its bootloader opens a **new** TCP connection to the same
   server port (11113). It did not on the boot right after the flash, which went
   straight to the normal protocol, so it is not every boot. Frames on Tesserae
   have rebooted normally without an answer, but a hello going unanswered has not
   been captured.
2. **Hello** (the vendor's `StartV3`), frame to server, 88 bytes (22 words):

   | word | value in the capture | `StartV3` field | meaning |
   |---|---|---|---|
   | 0 | `0xf0000002` | `Header.Version` | magic |
   | 1 | 0 | `Header.Type` | kind: hello (firmware.md's reading says 3; the capture says 0) |
   | 2 | `0x2cb91ed6` | `FW` | checksum of the firmware running now (equals the repository's checksum for 7.4.4407) |
   | 3 | `0xffffffff` | `HW` | hardware id word |
   | 4 | `0x000a0000` | `Space` | bytes available for the image (655360) |
   | 5-8 | `36002000 12473830 39333036 00000000` | `ID` | the 16-byte device id |
   | 9-11 | 7, 4, 4407 | `FirmwareMajor/Minor/Revision` | firmware version |
   | 12-14 | 6, 3, 3830 | `BootloaderMajor/Minor/Revision` | bootloader version |
   | 15 | 8 | `HardwareNameID` | hardware name id |
   | 16-18 | 1, 1, 0 | `HardwareMajor/Minor/Revision` | hardware version (the repository calls the last one BOM) |
   | 19 | 0 | `HWFWInterface` | the status packet's `HardwareFirmwareIface` |
   | 20 | `0x1e` | `HeartbeatInterval` | 30 |
   | 21 | `0xc205012c` | `DisplayID` | display id (the `DisplayType` of the normal status packet) |

   The 16-byte device id that the normal protocol uses is bytes 20..35 (words 5
   to 8): `36002000-1247-3830-3933-303600000000` for this frame. The values
   agree with the repository's metadata and the normal status packet (firmware,
   hardware, display id and checksum). `Space` is what the vendor gateway checks
   the image against ("no enough space on device"), and so does this module.
3. **Offer**, server to frame, 16 bytes: a `Control` packet with
   `PacketNumber` 0, `Ack` `0xffff`, and the target firmware checksum in `Info`
   (`06 a1 29 a5` for `a529a106`). No reply to it was seen.
4. **Firmware file**, relayed unchanged, one **record** at a time. A record is
   the 8-byte header, a 16-byte `DataV2`, and a payload:

   | bytes | value | `DataV2` field | meaning |
   |---|---|---|---|
   | 0-3 | `02 00 00 f0` | `Header.Version` | magic |
   | 4-7 | 2 | `Header.Type` | kind: record |
   | 8-9 | 1..184 | `PacketNumber` | block index, 1-based |
   | 10-11 | 9, once in most builds 8; 13 on the last | `Flags` | bit 0 LZ4, bit 2 last record, bit 3 encrypted |
   | 12-13 | 1616 on the first | `PayloadLength` | so the record is `24 + length` bytes; always a multiple of 16 |
   | 14-15 | 2020; 1452 on the last | `Uncompressed` | plaintext size of the block |
   | 16-17 | 0..15 | `Payload` | cipher padding bytes |
   | 18-19 | 0 | `Reserved` | |
   | 20-23 | | `Checksum` | CRC-32 of the plaintext block |

   The payload is AES-CBC under a fleet-wide key (firmware.md). The file is 184
   records ending exactly at its end (232064 bytes). Records are found by
   following the length field from byte 0, never by searching for the magic,
   which could occur in ciphertext. Record sizes were 56 to 2040 bytes.
5. **Stop and wait.** After each record the frame sends a 16-byte `Control`
   ack: magic, `1`, the block index (uint16), `ff ff`, `00 00 00 00`. The server
   sends the next record only after the ack. Acks came 27 ms to 1.16 s after the
   record (median 50 ms); three took about a second (possibly flash erase).
   Offer to first record took 1.3 s, which was the Suite downloading the file.
   Flags 8 (encrypted, not LZ4: a block compression did not shrink) is on one
   block of some builds (block 130 of 7.4.4407) and none of others. The frame
   acked it like any other, 44 ms later, and the slowest ack in that flash was
   1.7 s. The whole flash took about 13 s.
6. After the last ack the Suite closed the connection with a TCP reset 4.6 ms
   later. The frame then booted the new firmware and connected on the normal
   protocol about 10 s later with connect reason "reboot".

The repository (`http://firmware.visionect.com:8089`): `GET /api/v2/list` (the
v1 list lacks this display), JSON with ETag support, entries with
`Meta.AppName`, `type`, `Checksum` (hex, leading zeros dropped), `FwMajor`,
`FwMinor`, `FwRevision`, `HwMajor`, `HwMinor`, `HwBOM`, `HwNameID`, `DisplayID`;
`GET /api/v1/get/<checksum>` returns the file.

## What the module checks

These are all errors: wrong magic or kind; a hello or ack of the wrong size; an
ack for any block but the one just sent (or a repeat); data the frame had no
reason to send before the last ack; a hello that does not arrive complete in
time; no ack within 15 s (the vendor gateway's per-block timeout); a disconnect;
a file larger than the hello's `Space`; and a file that does not walk. A file
walks when its blocks are numbered 1..N with no gap, it ends exactly at the end
of the file, every record has the encrypted bit, only the last has the
last-record bit, no unknown bit is set, and every payload is whole 16-byte
blocks with under 16 bytes of padding.

Bytes after the last ack are reported as a `TrailingData` event and the
transfer stays `DONE`, since every record was acknowledged.

The asyncio driver refuses a bootloader other than 6.3 before sending an offer,
and checks the device id, hardware revision, hardware name and display. It
refuses a build without a SHA-256 pin unless `allow_unpinned=True`. Sans-io
callers supply their own `accept_hello` policy. Nothing is retried.

## What is not known

- What the `HW` word means beyond "0 is unconfigured", and the record
  `Checksum`'s exact role on the frame. Bits 1 and 4..15 of `Flags` have never
  been seen, and a record using them is refused.
- How a NACK is encoded. firmware.md's reading of the gateway treats
  `Ack == 0xffff` as a NACK, but every ack in the capture carries `0xffff` with
  `Info` 0, so that reading is inverted or incomplete. A NACK has never been
  captured. The module stops on anything but the observed ack, where the vendor
  gateway would resend the block up to 3 times.
- Whether the firmware is signed or checksummed beyond what the frame checks
  itself, and how the repository's checksum is computed (it is not CRC32 or
  Adler-32 of the file, nor of the payloads; firmware.md argues it is the CRC-32
  of the decrypted image). The file is checked for structure. The repository
  client also checks SHA-256 pins for the two builds measured on hardware; other
  builds have no trusted digest.
- What the frame does if a flash is interrupted. It has never been observed. The
  documented way out is the USB Configurator. (The vendor gateway resumes an
  interrupted update from the last acknowledged block; this module does not.)
- Whether the 1.3 s between offer and first record, or the reset (rather than a
  normal close) after the last ack, matter. Both mirror the capture. The file is
  fetched over plain HTTP with no signature to check, the same as the Suite does;
  its SHA-256 is logged when it is offered.
- Whether the frame needs the hello to be answered within some time (the Suite
  answered in 1.5 ms), whether it acks the offer, and any behaviour on a server
  that sends something other than the Suite did.
- Other hardware, other firmware versions, other bootloader versions, downgrades
  from another family.
