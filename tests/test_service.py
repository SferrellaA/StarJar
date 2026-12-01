from pathlib import Path

from starjar.mode import Profile, Snapshot
from starjar.leds import GREEN, RED, FakeStrip
from starjar.secrets import Attempt
from starjar.service import (
    Box,
    _attempt,
    _flash_name,
    _flashes,
    command_result,
    phase1_still,
    radio_wanted,
    scrub,
    wait_for_mode,
)
from starjar.web import AppState, flash_name


def test_scrub_removes_attempt_secrets():
    assert scrub("wlan0 connect attempt failed", ("AB12CD34", "Q7K2")) == (
        "wlan0 connect attempt failed"
    )
    assert "AB12CD34" not in scrub("saw AB12CD34", ("AB12CD34", "Q7K2"))
    assert "Q7K2" not in scrub("code Q7K2", ("AB12CD34", "Q7K2"))


def test_only_phase1_brings_up_the_client():
    assert radio_wanted("phase1") is True
    assert radio_wanted("phase1-dry") is False
    assert radio_wanted("phase2") is False
    assert radio_wanted("idle") is False
    assert radio_wanted("phase3") is False
    assert radio_wanted("victory") is False


def test_a_stage_change_cancels_an_in_flight_hunt():
    assert phase1_still("phase1", 3, 3) is True
    assert phase1_still("idle", 4, 3) is False
    assert phase1_still("phase1", 4, 3) is False
    assert phase1_still("phase2", 3, 3) is False


class _Helper:
    def __init__(self, joined_after_up: bool = False, already: bool = False):
        self.calls: list[str] = []
        self.joined_after_up = joined_after_up
        self.already = already
        self._up = False

    def ensure(self) -> None:
        self.calls.append("ensure")

    def joined(self) -> bool:
        self.calls.append("joined")
        return self.already or (self._up and self.joined_after_up)

    def up(self) -> bool:
        self.calls.append("up")
        self._up = True
        return True

    def delete_attempts(self) -> None:
        self.calls.append("delete")


def _box() -> Box:
    attempt = Attempt("AB12CD34", "Q7K2")
    web = AppState(
        www=Path("www"),
        challenge_tree=Path("challenge_tree"),
        scoreboard=Path("scoreboard.json"),
        attempt=attempt,
        secret_path="/adhaienidgaitbad",
        stage="phase1",
    )
    return Box(mode="challenge", stage="phase1", associated=False, attempt=attempt, web=web)


def test_a_missed_network_is_not_a_join_and_a_hit_is():
    missed = _box()
    helper = _Helper()
    _attempt(missed, helper, missed.generation)  # type: ignore[arg-type]
    assert helper.calls == ["ensure", "joined", "up", "joined"]
    assert missed.stage == "phase1"
    assert missed.take_join_flash() is False

    hit = _box()
    helper = _Helper(joined_after_up=True)
    _attempt(hit, helper, hit.generation)  # type: ignore[arg-type]
    assert helper.calls == ["ensure", "joined", "up", "joined"]
    assert hit.stage == "phase2"
    assert hit.associated is True
    assert hit.take_join_flash() is True


def test_a_cancelled_hunt_drops_the_attempt_and_does_not_join():
    box = _box()

    class _Cancel(_Helper):
        def up(self) -> bool:
            self.calls.append("up")
            box.set_stage("idle")
            return False

    helper = _Cancel()
    _attempt(box, helper, box.generation)  # type: ignore[arg-type]
    assert "delete" in helper.calls
    assert box.stage == "idle"
    assert box.take_join_flash() is False


def test_a_wrong_answer_cuts_the_pattern_without_leaving_the_stage():
    box = _box()
    box.set_stage("phase3")
    gen = box.generation
    cue = box.cue
    assert box.live(gen, cue)
    box.arm_fail_flash()
    assert box.stage == "phase3"
    assert box.live(gen, cue) is False
    assert box.take_fail_flash() is True
    assert box.live(box.generation, box.cue)


def test_debug_hears_only_a_red_or_green_flash():
    box = _box()
    box.note_flash("red")
    assert flash_name(box.web.strip_cue, box.web.strip_cue[1] - 0.1) == "red"
    box.note_flash(box.attempt.code)
    assert box.web.strip_cue[0] == "red"
    box.note_flash("green")
    assert flash_name(box.web.strip_cue, box.web.strip_cue[1] - 0.1) == "green"
    assert _flash_name(RED) == "red"
    assert _flash_name(GREEN) == "green"
    assert _flash_name((246, 209, 6)) == ""
    cut = _box()
    assert _flashes(FakeStrip(1), cut, cut.generation + 1, cut.cue, RED) is False
    assert cut.web.strip_cue == ("", 0.0)
    shown = _box()
    assert _flashes(FakeStrip(1), shown, shown.generation, shown.cue, GREEN) is True
    assert flash_name(shown.web.strip_cue, shown.web.strip_cue[1] - 0.5) == "green"
    assert shown.attempt.sid not in shown.web.strip_cue[0]
    assert shown.attempt.code not in shown.web.strip_cue[0]


def test_status_has_no_secret_fields():
    stage, payload = command_result("status", "challenge", "phase1", False)
    assert stage == "phase1"
    assert payload == {
        "ok": True,
        "mode": "challenge",
        "stage": "phase1",
        "associated": False,
    }
    assert "sid" not in payload
    assert "code" not in payload
    stage, payload = command_result("phase2", "diagnostic", "idle", False)
    assert stage == "phase2"
    assert payload["stage"] == "phase2"
    assert radio_wanted(stage) is False


def test_visible_operator_ssid_is_not_settled_by_the_short_timeout():
    clock = {"now": 0.0}

    def collect():
        return Snapshot(
            associated_name=None,
            activating_name="Bench",
            visible_ssids=frozenset({"BenchWiFi"}),
            profiles=(Profile("Bench", "BenchWiFi", True),),
        )

    def sleep(_seconds: float) -> None:
        clock["now"] += 1

    def monotonic() -> float:
        return clock["now"]

    assert wait_for_mode(collect, sleep, monotonic, timeout=3, cap=2) == "diagnostic"
    assert clock["now"] >= 5


def test_absent_operator_ssid_is_challenge_without_waiting():
    def collect():
        return Snapshot(
            associated_name=None,
            activating_name=None,
            visible_ssids=frozenset({"Cafe"}),
            profiles=(Profile("Bench", "BenchWiFi", True),),
        )

    assert wait_for_mode(collect, lambda _s: None, lambda: 0.0) == "challenge"
