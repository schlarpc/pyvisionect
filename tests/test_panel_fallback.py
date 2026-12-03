"""Sizing panels the way the vendor's SetupDisplaysType default arm does.

Reference: visionect/visionect-server-v3:9.2.0, /opt/visionect/vss/bin/vss,
``vss/pkg/device-config.SetupDisplaysType`` and ``common/v2.DriverForDisplay``.
"""

from __future__ import annotations

import pytest

from pyvisionect.devices import (
    DEFAULT_PANEL,
    PANELS,
    driver_for_size,
    panel_for,
)
from pyvisionect.packets.status import StatusPacket
from pyvisionect.session.device import DeviceState

UNKNOWN = 0x12345678


def _geometry(panel):
    return (panel.width, panel.height, panel.displays, panel.driver)


def test_unknown_type_with_reported_1024x758_is_a_single_generic_display() -> None:
    panel = panel_for(UNKNOWN, width=1024, height=758, num_displays=1)
    assert _geometry(panel) == (1024, 758, 1, "eink-generic")
    assert panel.driver_spec.mirror is False
    assert panel.is_default is False
    assert panel.from_reported_size is True
    assert panel.display_type == UNKNOWN
    assert "sized from device report" in panel.describe()


@pytest.mark.parametrize(
    ("display_type", "driver"),
    [
        (0x60110154, "eink-42-v2"),
        (0x60110191, "eink-42-v2"),
        (0x80000000, "eink-42-flip"),
    ],
)
def test_four_point_two_inch_types_take_reported_size_and_named_driver(
    display_type: int, driver: str
) -> None:
    # The vendor knows these types' names, so the driver comes from the type
    # (DisplayType.String), not the size, and the size from the report.
    panel = panel_for(display_type, width=400, height=300, num_displays=1)
    assert _geometry(panel) == (400, 300, 1, driver)
    assert panel.is_default is False
    assert panel.from_reported_size is True
    assert panel.name in ("DISPLAY_EINK_42_V2", "DISPLAY_EINK_42")


def test_four_point_two_inch_flip_type_is_mirrored() -> None:
    panel = panel_for(0x80000000, width=400, height=300, num_displays=1)
    assert panel.driver_spec.mirror is True


def test_type_zero_takes_reported_size() -> None:
    panel = panel_for(0, width=1024, height=758, num_displays=1)
    assert _geometry(panel) == (1024, 758, 1, "no display")
    assert panel.name == "DISPLAY_NONE"
    assert panel.driver_spec.mirror is False
    assert panel.is_default is False


def test_live_sign_with_its_real_reported_status_matches_the_old_default() -> None:
    # 0xC2050128 reports 2 x 2880x640; the vendor rewrites that to
    # 4 x 1440x640 and picks eink-flip by size -- exactly the old default row.
    reported = panel_for(0xC2050128, width=2880, height=640, num_displays=2)
    old = panel_for(0xC2050128)
    assert _geometry(reported) == _geometry(old) == (1440, 640, 4, "eink-flip")
    assert reported.driver_spec == old.driver_spec
    assert reported.driver_spec.mirror is True
    assert (reported.canvas_width, reported.canvas_height) == (1440, 2560)
    assert reported.is_default is False
    assert old.is_default is True


def test_live_sign_device_state_uses_the_reported_status() -> None:
    # The relevant records from the captured status of the live sign.
    status = StatusPacket(
        records=[(7, 2), (8, 0xC2050128), (22, 8), (38, 2880), (39, 640)]
    )
    state = DeviceState(device_id=bytes(16), last_status=status)
    panel = state.panel
    assert _geometry(panel) == (1440, 640, 4, "eink-flip")
    assert panel.from_reported_size is True
    assert panel.is_default is False


def test_device_state_for_an_unknown_joan_like_device() -> None:
    status = StatusPacket(records=[(7, 1), (8, UNKNOWN), (38, 1024), (39, 758)])
    state = DeviceState(device_id=bytes(16), last_status=status)
    assert _geometry(state.panel) == (1024, 758, 1, "eink-generic")


@pytest.mark.parametrize(
    "size",
    [
        {},
        {"width": 0, "height": 0, "num_displays": 0},
        {"width": 1024, "height": 758},  # no display count
        {"width": 1024, "num_displays": 1},  # no height
    ],
)
def test_unknown_type_without_a_full_reported_size_falls_back_to_default(
    size: dict[str, int],
) -> None:
    panel = panel_for(UNKNOWN, **size)
    assert _geometry(panel) == _geometry(DEFAULT_PANEL)
    assert panel.is_default is True
    assert panel.from_reported_size is False
    assert panel.display_type == UNKNOWN


def test_device_state_with_no_status_is_the_default() -> None:
    panel = DeviceState(device_id=bytes(16)).panel
    assert panel.is_default is True


@pytest.mark.parametrize("display_type", sorted(PANELS))
def test_known_types_ignore_the_reported_size(display_type: int) -> None:
    if display_type == 1:
        pytest.skip("type 1 has its own rule")
    panel = panel_for(display_type, width=1234, height=567, num_displays=3)
    assert _geometry(panel) == _geometry(PANELS[display_type])
    assert panel.from_reported_size is False


def test_type_1_is_600x800_only_when_reported_width_is_800() -> None:
    assert _geometry(panel_for(1)) == (600, 800, 1, "eink-generic")
    assert _geometry(panel_for(1, width=800, height=600, num_displays=1)) == (
        600, 800, 1, "eink-generic",
    )
    other = panel_for(1, width=1024, height=758, num_displays=1)
    assert _geometry(other) == (1024, 758, 1, "eink-generic")
    assert other.from_reported_size is True
    assert other.display_type == 1


@pytest.mark.parametrize(
    ("size", "driver"),
    [
        ((80, 32), "eink-generic"),
        ((600, 800), "eink-generic"),
        ((1024, 758), "eink-generic"),
        ((1200, 825), "eink-generic"),
        ((1600, 1200), "eink-generic"),
        ((1440, 640), "eink-flip"),
        ((1280, 960), "pl-generic"),
        ((2880, 1080), "no display"),
    ],
)
def test_driver_for_size_matches_vendor(size: tuple[int, int], driver: str) -> None:
    assert driver_for_size(*size) == driver


def test_driver_for_agrees_with_panel_for_given_a_reported_size():
    from pyvisionect.devices.panels import driver_for, panel_for

    unknown = 0x12345678
    sized = dict(width=1024, height=758, num_displays=1)
    assert driver_for(unknown).name == panel_for(unknown).driver == "eink-flip"
    assert driver_for(unknown, **sized).name == "eink-generic"
    assert driver_for(unknown, **sized).name == panel_for(unknown, **sized).driver
