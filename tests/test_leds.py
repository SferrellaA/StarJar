import io

import pytest

from starjar.leds import (
    DASH_COLOR,
    DOT_COLOR,
    GREEN,
    JOIN_FLASHES,
    OFF,
    PHASE3_COLORS,
    PHASE3_HOLD_S,
    RED,
    FakeStrip,
    MockLed,
    cycle_colors,
    fail_flash_colors,
    join_flash_colors,
    packed,
    paint,
    play,
)
from starjar.morse import DASH, Signal, encode


def test_play_uses_set_pixel_color():
    strip = FakeStrip(count=2)
    play(encode("T"), strip, lambda _units: None)
    assert strip.frames == [(packed(DASH_COLOR), packed(DASH_COLOR))]


def test_missing_driver_method_raises():
    with pytest.raises(AttributeError):
        play([Signal(True, 3)], object(), lambda _units: None)


def test_phase3_alternates_blue_and_yellow_longer_than_a_dash():
    assert PHASE3_COLORS == (DASH_COLOR, DOT_COLOR)
    assert PHASE3_HOLD_S > DASH * 0.25


def test_join_flash_is_three_greens():
    assert join_flash_colors() == (GREEN, OFF, GREEN, OFF, GREEN, OFF)
    assert join_flash_colors().count(GREEN) == JOIN_FLASHES


def test_fail_flash_is_three_reds():
    assert fail_flash_colors() == (RED, OFF, RED, OFF, RED, OFF)
    assert RED != GREEN
    assert fail_flash_colors().count(RED) == JOIN_FLASHES


def test_color_cycle_steps_and_repeats():
    colors = cycle_colors()
    assert len(colors) >= 6
    assert len(set(colors)) == len(colors)
    assert colors[0] != colors[1]


def test_mock_led_overwrites_the_status_line_on_change():
    stream = io.StringIO()
    led = MockLed(count=2, stream=stream)
    paint(led, RED)
    led.show()
    led.show()
    paint(led, OFF)
    led.show()
    paint(led, DOT_COLOR)
    led.show()
    paint(led, GREEN)
    led.show()
    led.finish()
    led.finish()
    text = stream.getvalue()
    assert text.count("\n") == 1
    assert text.endswith("\n")
    shown = [part.strip() for part in text.rstrip("\n").split("\r") if part.strip()]
    assert shown == ["LED: Red", "LED: Off", "LED: Yellow", "LED: Green"]
    # A shorter name has to cover the longer one, or the old tail stays on screen.
    chunks = text.rstrip("\n").split("\r")[1:]
    assert chunks[2].strip() == "LED: Yellow"
    assert len(chunks[-1]) >= len(chunks[2])
    assert chunks[-1].endswith(" ")
    paint(led, (9, 8, 7))
    led.show()
    assert stream.getvalue().split("\r")[-1].strip() == "LED: 9,8,7"


def test_mock_led_follows_morse_without_a_new_line_per_mark():
    stream = io.StringIO()
    led = MockLed(count=3, stream=stream)
    play(encode("A"), led, lambda _units: None)
    shown = [part.strip() for part in stream.getvalue().split("\r") if part.strip()]
    assert shown == ["LED: Yellow", "LED: Off", "LED: Blue"]
    assert "\n" not in stream.getvalue()
    paint(led, DASH_COLOR)
    led.setPixelColor(0, packed(DOT_COLOR))
    led.show()
    assert stream.getvalue().split("\r")[-1].strip() == "LED: Mixed"
