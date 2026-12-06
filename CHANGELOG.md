# Changelog

## 0.3.0

- Firmware updates relayed through the bootloader (experimental; measured on a
  32" Place & Play only). From Tesserae, released here under MIT (#2).
  - `VisionectServer(on_bootloader=...)` hands bootloader connections to
    `pyvisionect.io.run_bootloader`; without it they are closed.
  - `pyvisionect.io.FirmwareRepository` lists and caches Visionect's builds.
    Unpinned builds are refused unless `allow_unpinned=True`.
  - `ServerStats` gains `bootloader_handled`, `bootloader_unhandled` and
    `bootloader_failed`.

## 0.2.0

- Unknown display types are sized from the device's reported status; Joan 6
  (`0x501100EB`) recognised (#3). Types 8 and 9 are now 1024x758.
- `VisionectServer.close()` no longer hangs on Python 3.12.
