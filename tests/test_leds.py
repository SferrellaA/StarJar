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
    cycle_colors,
    fail_flash_colors,
    join_flash_colors,
    packed,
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
