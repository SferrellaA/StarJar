"""PWM on GPIO 18. Fake strip for tests. The real driver is imported only when opened."""

import sys
from dataclasses import dataclass, field

DOT_COLOR = (246, 209, 6)
DASH_COLOR = (1, 22, 137)
OFF = (0, 0, 0)
GREEN = (0, 200, 40)
RED = (200, 0, 0)
# Longer than a dash (0.75s). Each color holds this long.
PHASE3_HOLD_S = 1.5
CYCLE_HOLD_S = 0.45
JOIN_FLASHES = 3
JOIN_ON_S = 0.15
JOIN_OFF_S = 0.1
# Blue, then yellow. The same two Morse colors, not a code.
PHASE3_COLORS = (DASH_COLOR, DOT_COLOR)


@dataclass
class FakeStrip:
    """Records setPixelColor/show. Same methods as PixelStrip, no GPIO."""

    count: int
    frames: list[tuple[int, ...]] = field(default_factory=list)
    _current: list[int] = field(init=False)

    def __post_init__(self) -> None:
        self._current = [0] * self.count

    def numPixels(self) -> int:
        return self.count

    def setPixelColor(self, index: int, packed: int) -> None:
        self._current[index] = packed

    def show(self) -> None:
        self.frames.append(tuple(self._current))


class MockLed:
    """Laptop stand-in. One status line, rewritten when the color changes."""

    def __init__(self, count: int = 1, stream=None) -> None:
        self.count = count
        self._stream = sys.stdout if stream is None else stream
        self._current = [0] * count
        self._shown: tuple[int, ...] | None = None
        self._width = 0
        self._open = False

    def numPixels(self) -> int:
        return self.count

    def setPixelColor(self, index: int, packed: int) -> None:
        self._current[index] = packed

    def show(self) -> None:
        state = tuple(self._current)
        if state == self._shown:
            return
        self._shown = state
        text = f"LED: {led_name(state)}"
        self._width = max(self._width, len(text))
        self._stream.write("\r" + text.ljust(self._width))
        self._stream.flush()
        self._open = True

    def finish(self) -> None:
        """End the status line so the next print is not glued to it."""

        if not self._open:
            return
        self._stream.write("\n")
        self._stream.flush()
        self._open = False


def led_name(pixels: tuple[int, ...]) -> str:
    if not pixels:
        return "Off"
    colors = {_unpack(value) for value in pixels}
    if len(colors) != 1:
        return "Mixed"
    rgb = colors.pop()
    names = {
        OFF: "Off",
        RED: "Red",
        GREEN: "Green",
        DASH_COLOR: "Blue",
        DOT_COLOR: "Yellow",
    }
    if rgb in names:
        return names[rgb]
    red, green, blue = rgb
    return f"{red},{green},{blue}"


def _unpack(value: int) -> tuple[int, int, int]:
    return ((value >> 16) & 255, (value >> 8) & 255, value & 255)


def pwm_kwargs(count: int, pin: int, order: str) -> dict[str, object]:
    # Channel 0 is the PWM channel on GPIO 18. Not SPI, not GPIO 10.
    strip_type = {"RGB": "WS2811_STRIP_RGB", "GRB": "WS2811_STRIP_GRB"}[order]
    return {
        "num": count,
        "pin": pin,
        "freq_hz": 800_000,
        "dma": 10,
        "invert": False,
        "brightness": 255,
        "channel": 0,
        "strip_type_name": strip_type,
    }


def open_strip(count: int, pin: int = 18, order: str = "RGB"):
    from rpi_ws281x import PixelStrip, ws

    kwargs = pwm_kwargs(count, pin, order)
    strip_type = getattr(ws, str(kwargs.pop("strip_type_name")))
    strip = PixelStrip(strip_type=strip_type, **kwargs)
    strip.begin()
    return strip


def packed(rgb: tuple[int, int, int]) -> int:
    red, green, blue = rgb
    return (red << 16) | (green << 8) | blue


def wheel(step: int, steps: int = 12) -> tuple[int, int, int]:
    """One solid color in a repeating hue loop. Not a per-pixel rainbow."""

    if steps < 1:
        raise ValueError(steps)
    sector = (step % steps) * 6 / steps
    index = int(sector)
    frac = sector - index
    rise = int(255 * frac)
    fall = 255 - rise
    ramps = (
        (255, rise, 0),
        (fall, 255, 0),
        (0, 255, rise),
        (0, fall, 255),
        (rise, 0, 255),
        (255, 0, fall),
    )
    return ramps[index]


def cycle_colors(steps: int = 12) -> tuple[tuple[int, int, int], ...]:
    return tuple(wheel(step, steps) for step in range(steps))


def flash_colors(color: tuple[int, int, int]) -> tuple[tuple[int, int, int], ...]:
    """Three quick flashes of one color. Same timing as the green join cue."""

    frames: list[tuple[int, int, int]] = []
    for _ in range(JOIN_FLASHES):
        frames.append(color)
        frames.append(OFF)
    return tuple(frames)


def join_flash_colors() -> tuple[tuple[int, int, int], ...]:
    """Three greens, each followed by off. The connect cue, not a code."""

    return flash_colors(GREEN)


def fail_flash_colors() -> tuple[tuple[int, int, int], ...]:
    """Three reds. A missed network, a wrong code, or a wrong phrase."""

    return flash_colors(RED)


def paint(strip, rgb: tuple[int, int, int]) -> None:
    color = packed(rgb)
    for index in range(strip.numPixels()):
        strip.setPixelColor(index, color)


def play(signals, strip, sleep_units) -> None:
    from starjar.morse import DOT

    for signal in signals:
        if not signal.on:
            color = OFF
        elif signal.units == DOT:
            color = DOT_COLOR
        else:
            color = DASH_COLOR
        paint(strip, color)
        strip.show()
        sleep_units(signal.units)
