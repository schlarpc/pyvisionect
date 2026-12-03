"""Panel geometry and display drivers -- data, not subclasses.

The vendor covers eleven hardware families with one code path by deriving
nothing from the model, and ``driver.driverList`` has exactly **five** drivers
whose entire per-device variability is two booleans plus a pixel filter.  We
mirror that.

``DisplayType`` must stay an **opaque uint32**.  The live 32" sign reports
``0xC2050128``, which is *not* in the vendor's enum (it falls through to
``DISPLAY_UNKNOWN``) and yet is a perfectly valid firmware-service key.  So:
look the raw value up, fall back to the size the device reports (as the vendor
does) and only then to a default row, and take *capabilities* from the device's
own ``PV2Features`` advertisement -- never from the model.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

__all__ = [
    "Driver",
    "DRIVERS",
    "Panel",
    "PANELS",
    "DEFAULT_PANEL",
    "DISPLAY_TYPE_NAMES",
    "DISPLAY_TYPE_DRIVER",
    "panel_for",
    "driver_for",
    "driver_for_size",
]


@dataclass(frozen=True, slots=True)
class Driver:
    """The entire per-device variability in the vendor's display layer.

    Args:
        name: the vendor's driver-class string.
        mirror: horizontal mirror. True for the ``*-flip`` drivers; the live 32"
            sign is ``eink-flip``, and an un-mirrored push lands backwards.
        color_mask: the 32" colour-mask pixel filter.
    """

    name: str
    mirror: bool
    color_mask: bool


DRIVERS: dict[str, Driver] = {
    "eink-generic": Driver("eink-generic", mirror=False, color_mask=False),
    "eink-flip": Driver("eink-flip", mirror=True, color_mask=False),
    "pl-generic": Driver("pl-generic", mirror=False, color_mask=False),
    "eink-32-inch-color-mask": Driver(
        "eink-32-inch-color-mask", mirror=False, color_mask=True
    ),
    "eink-32-inch-color-mask-flip": Driver(
        "eink-32-inch-color-mask-flip", mirror=True, color_mask=True
    ),
    # Named by DISPLAY_TYPE_DRIVER but not in driverList; treated as generic.
    "eink-42-v2": Driver("eink-42-v2", mirror=False, color_mask=False),
    "eink-42-flip": Driver("eink-42-flip", mirror=True, color_mask=False),
    "no display": Driver("no display", mirror=False, color_mask=False),
    "unknown": Driver("unknown", mirror=False, color_mask=False),
}


@dataclass(frozen=True, slots=True)
class Panel:
    """Geometry the server models for a given raw ``DisplayType``.

    ``width``/``height`` are the dimensions of **one virtual display**; the full
    canvas is ``displays`` of them stacked.  For the 32" sign the server models
    ``4 x 1440x640`` (canvas 1440x2560) and then the ``eink-flip`` driver's
    interlacing step emits **two** rectangles of ``2880x640`` on the wire, with
    ``ScreenID`` 0 and 1.  Both the repack and the mirror have to be reproduced
    or the image lands garbled.
    """

    width: int
    height: int
    displays: int
    driver: str
    display_type: int | None = None
    """The raw ``DisplayType`` this row was looked up with, when known."""

    is_default: bool = False
    """True when this is the hard-coded fallback row rather than a real answer.

    Worth surfacing in diagnostics: our sign's ``0xC2050128`` is not in the
    vendor's enum at all, so "unrecognised panel, assuming 2880x640" is an
    honest thing to tell a user, and silently using a guess is not. Capabilities
    still come from the device's own ``PV2Features``, not from this.

    False when the geometry came from the device's own reported size (see
    :attr:`from_reported_size`); that is the vendor's answer too, not a guess.
    """

    from_reported_size: bool = False
    """True when the geometry came from the device's reported size, not a table row.

    That is what the vendor server does for a ``DisplayType`` it has no case
    for, so it is not a guess -- but it is worth showing in diagnostics.
    """

    @property
    def name(self) -> str:
        """The firmware-service name, or ``DISPLAY_UNKNOWN``."""
        if self.display_type is None:
            return "DISPLAY_UNSPECIFIED"
        return DISPLAY_TYPE_NAMES.get(self.display_type, "DISPLAY_UNKNOWN")

    def describe(self) -> str:
        """A one-line human description, for diagnostics."""
        if self.is_default:
            prefix = "unrecognised panel, assuming"
        elif self.from_reported_size:
            prefix = f"{self.name}, sized from device report:"
        else:
            prefix = self.name
        return (
            f"{prefix} {self.canvas_width}x{self.canvas_height} "
            f"({self.displays} x {self.width}x{self.height}, driver {self.driver})"
        )

    @property
    def canvas_width(self) -> int:
        return self.width

    @property
    def canvas_height(self) -> int:
        return self.height * self.displays

    @property
    def driver_spec(self) -> Driver:
        return DRIVERS.get(self.driver, DRIVERS["unknown"])


DISPLAY_TYPE_NAMES: dict[int, str] = {
    0: "DISPLAY_NONE",
    1: "DISPLAY_EINK_6_0",
    2: "DISPLAY_EINK_9_7",
    3: "DISPLAY_EINK_13_3",
    4: "DISPLAY_PLASTIC_LOGIC_10_7",
    5: "DISPLAY_EINK_30_0",
    6: "DISPLAY_EINK_6_0_NEW",
    7: "DISPLAY_EINK_9_7_C228",
    8: "DISPLAY_EINK_6_0_C219",
    9: "DISPLAY_EINK_6_0_C246",
    10: "DISPLAY_EINK_9_7_C242",
    11: "DISPLAY_EINK_9_7_HVOLT",
    12: "DISPLAY_EINK_13_3_C222",
    13: "DISPLAY_EINK_31_2_D039",
    14: "DISPLAY_EINK_31_2_D041",
    15: "DISPLAY_EINK_31_2_R064",
    16: "DISPLAY_EINK_31_2_W001",
    17: "DISPLAY_EINK_31_2_C247",
    0x60110154: "DISPLAY_EINK_42_V2",
    0x60110191: "DISPLAY_EINK_42_V2",
    0x80000000: "DISPLAY_EINK_42",
    0xA30500F3: "DISPLAY_EINK_9_7_C243",
    0xAD0500F3: "DISPLAY_EINK_13_3_C243",
}
"""``status.(*DisplayType).FwServerString`` @ ``0x69baa0``.

Anything absent is ``DISPLAY_UNKNOWN`` -- including our sign's ``0xC2050128``.
"""

DISPLAY_TYPE_DRIVER: dict[int, str] = {
    0: "no display",
    1: "eink-generic",
    2: "eink-generic",
    3: "eink-generic",
    4: "pl-generic",
    5: "eink-flip",
    6: "eink-generic",
    7: "eink-generic",
    8: "eink-generic",
    9: "eink-generic",
    10: "eink-generic",
    11: "eink-generic",
    12: "eink-generic",
    13: "eink-flip",
    14: "eink-flip",
    15: "eink-flip",
    16: "eink-flip",
    17: "eink-flip",
    0x60110154: "eink-42-v2",
    0x60110191: "eink-42-v2",
    0x7FFFFFFD: "eink-generic",
    0x80000000: "eink-42-flip",
    0xA30500F3: "eink-generic",
    0xAD0500F3: "eink-generic",
}
"""``status.(*DisplayType).String`` @ ``0x69b9c0`` -- the driver class."""


DEFAULT_PANEL = Panel(
    width=1440, height=640, displays=4, driver="eink-flip", is_default=True
)
"""What we assume when we know neither the ``DisplayType`` nor the size.

The vendor's switch sends ``{5, 13, 14, 15, 16, 17}`` to ``1440x640 forced to
4 displays``, logging ``"We expect 4 virtual displays for one 32\\" eink
display!"``.  Its ``default:`` arm (server 9.2.0, ``config.go:267``) uses the
device-reported size instead, rewriting ``2 x 2880x640`` into ``4 x 1440x640``;
that is how our sign's unknown ``0xC2050128`` ends up on this geometry, and
:func:`panel_for` does the same when it is given the reported size.  Without a
reported size the vendor fails; we use this row so older callers keep working.
"""

PANELS: dict[int, Panel] = {
    0x7FFFFFFD: Panel(80, 32, 1, "eink-generic"),
    1: Panel(600, 800, 1, "eink-generic"),
    6: Panel(1024, 758, 1, "eink-generic"),
    # 8 (EINK_6_0_C219) and 9 (EINK_6_0_C246) are 6" panels and share type 6's
    # 1024x758 arm in device-config.SetupDisplaysType (config.go:234-237) in
    # visionect/visionect-server-v3:9.2.0, /opt/visionect/vss/bin/vss.
    8: Panel(1024, 758, 1, "eink-generic"),
    9: Panel(1024, 758, 1, "eink-generic"),
    # Joan 6, reported in issue #3 and confirmed on real hardware. The vendor has
    # no row for it (visionect/visionect-server-v3:9.2.0, sha256:7f666db9...,
    # /opt/visionect/vss/bin/vss: no case in status.(*DisplayType).String /
    # FwServerString, or in device-config.SetupDisplaysType), so it is
    # DISPLAY_UNKNOWN there too. The vendor's default arm (config.go:267) uses
    # the device-reported DisplayWidth/DisplayHeight and NumberOfSupportedDisplays,
    # and for DISPLAY_UNKNOWN it picks the driver with
    # common/v2.DriverForDisplay(w, h) (display-translations.go:72), which maps
    # 1024x758 to type 6 -> "eink-generic". This row reproduces that result.
    0x501100EB: Panel(1024, 758, 1, "eink-generic"),
    2: Panel(1200, 825, 1, "eink-generic"),
    7: Panel(1200, 825, 1, "eink-generic"),
    10: Panel(1200, 825, 1, "eink-generic"),
    11: Panel(1200, 825, 1, "eink-generic"),
    0xA30500F3: Panel(1200, 825, 1, "eink-generic"),
    3: Panel(1600, 1200, 1, "eink-generic"),
    12: Panel(1600, 1200, 1, "eink-generic"),
    0xAD0500F3: Panel(1600, 1200, 1, "eink-generic"),
    4: Panel(1280, 960, 1, "pl-generic"),
    5: Panel(1440, 640, 4, "eink-flip"),
    13: Panel(1440, 640, 4, "eink-flip"),
    14: Panel(1440, 640, 4, "eink-flip"),
    15: Panel(1440, 640, 4, "eink-flip"),
    16: Panel(1440, 640, 4, "eink-flip"),
    17: Panel(1440, 640, 4, "eink-flip"),
}
"""Keyed on the **raw uint32** ``DisplayType``, with :data:`DEFAULT_PANEL` as the
default row.  Geometry from ``SetupDisplaysType``."""


_SIZE_DISPLAY_TYPES: dict[tuple[int, int], int] = {
    (80, 32): 0x7FFFFFFD,
    (600, 800): 1,
    (1024, 758): 6,
    (1200, 825): 2,
    (1600, 1200): 3,
    (1440, 640): 5,
    (1280, 960): 4,
}
"""``common/v2.DriverForDisplay`` (``display-translations.go:65-85``): the size
of one display mapped to a ``DisplayType``, whose driver name is then used."""


def driver_for_size(width: int, height: int) -> str:
    """Driver name for one display of ``width`` x ``height``, as the vendor picks it.

    Mirrors ``common/v2.DriverForDisplay``. An unrecognised size gives
    ``"no display"``, as in the vendor; like ``"unknown"`` it is not mirrored.
    """
    display_type = _SIZE_DISPLAY_TYPES.get((width, height), 0)
    return DISPLAY_TYPE_DRIVER[display_type]


def _panel_from_reported_size(
    display_type: int, width: int, height: int, num_displays: int
) -> Panel:
    """The default arm of ``SetupDisplaysType`` (``config.go:267-273``).

    Geometry is whatever the device reports.  The one rewrite is the 32"
    sign's: two 2880x640 channels become four 1440x640 virtual displays.  The
    driver comes from the type when the vendor knows its name, and from the
    size otherwise (``config.go:323-325``).
    """
    if num_displays == 2 and width == 2880 and height == 640:
        width, num_displays = 1440, 4
    if display_type in DISPLAY_TYPE_NAMES:
        driver = DISPLAY_TYPE_DRIVER[display_type]
    else:
        driver = driver_for_size(width, height)
    return Panel(
        width,
        height,
        num_displays,
        driver,
        display_type=display_type,
        from_reported_size=True,
    )


def panel_for(
    display_type: int,
    *,
    width: int | None = None,
    height: int | None = None,
    num_displays: int | None = None,
) -> Panel:
    """Panel geometry for a raw ``DisplayType``.

    A type listed in :data:`PANELS` gets its row; the device-reported size is
    ignored, as the vendor ignores it.  The one exception is type 1, which the
    vendor treats as 600x800 only when the device reports width 800
    (``config.go:224-225``); with any other reported width the size decides.

    Any other type is sized the way the vendor server does it: from the
    device's own ``DisplayWidth``/``DisplayHeight`` (status tags 38/39) and
    ``NumberOfSupportedDisplays`` (tag 7).  Pass all three to get that.

    If any of the three is missing or zero, this returns :data:`DEFAULT_PANEL`
    with :attr:`Panel.is_default` set.  The vendor raises an error there
    instead; we keep the old 32" default so a status without a size still works
    and the caller can still say "unrecognised panel, assuming 2880x640".

    The returned :class:`Panel` always carries the ``display_type`` it was
    looked up with.
    """
    found = PANELS.get(display_type)
    if found is not None and not (display_type == 1 and width and width != 800):
        return replace(found, display_type=display_type)
    if width and height and num_displays:
        return _panel_from_reported_size(
            display_type, int(width), int(height), int(num_displays)
        )
    return replace(DEFAULT_PANEL, display_type=display_type)


def driver_for(
    display_type: int,
    *,
    width: int | None = None,
    height: int | None = None,
    num_displays: int | None = None,
) -> Driver:
    """Driver spec for a raw ``DisplayType``.

    Takes the same optional reported size as :func:`panel_for`, so that an
    unknown type gets the same driver from both.
    """
    name = DISPLAY_TYPE_DRIVER.get(display_type)
    if name is None:
        name = panel_for(
            display_type, width=width, height=height, num_displays=num_displays
        ).driver
    return DRIVERS.get(name, DRIVERS["unknown"])


def display_type_name(display_type: int) -> str:
    """Firmware-service name for a raw ``DisplayType``, or ``DISPLAY_UNKNOWN``."""
    return DISPLAY_TYPE_NAMES.get(display_type, "DISPLAY_UNKNOWN")
