"""Boot the jar. A restart rereads /run/starjar and does not roll a new attempt."""

from __future__ import annotations

import json
import os
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import web

from starjar.config import load_config
from starjar.ipc import COMMANDS, CONTROL_SOCKET
from starjar.ledpipe import SocketStrip
from starjar.leds import (
    CYCLE_HOLD_S,
    DOT_COLOR,
    DASH_COLOR,
    GREEN,
    JOIN_FLASHES,
    JOIN_OFF_S,
    JOIN_ON_S,
    OFF,
    PHASE3_COLORS,
    PHASE3_HOLD_S,
    RED,
    cycle_colors,
    paint,
)
from starjar.mode import association_in_progress, decide
from starjar.morse import WORD_GAP, Signal, encode, iter_signals, phase_one_phrase
from starjar.radio import RadioError, RadioHelper
from starjar.secrets import Attempt, load_or_create, load_or_create_gate
from starjar.web import AppState, make_app

UNIT_S = 0.25
SETTLE_S = 45
ACTIVATING_CAP_S = 180
# After the blinks themselves, so /debug can still name them.
FLASH_LINGER_S = 1.0


def scrub(message: str, secrets: tuple[str, ...]) -> str:
    clean = message
    for secret in secrets:
        if secret:
            clean = clean.replace(secret, "[redacted]")
    return clean


def radio_wanted(stage: str) -> bool:
    return stage == "phase1"


def phase1_still(stage: str, generation: int, seen: int) -> bool:
    """False once jump idle, or any other stage change, landed during a connect."""

    return stage == "phase1" and generation == seen


def wait_for_mode(collect, sleep, monotonic, timeout: float = SETTLE_S, cap: float = ACTIVATING_CAP_S) -> str:
    """diagnostic or challenge. Still activating after the short timeout is not settled."""

    start = monotonic()
    while True:
        snapshot = collect()
        elapsed = monotonic() - start
        decision = decide(snapshot, timed_out=elapsed >= timeout)
        if decision != "settling":
            return decision
        if association_in_progress(snapshot) and elapsed >= timeout + cap:
            return "diagnostic"
        sleep(1)


def command_result(cmd: str, mode: str, stage: str, associated: bool) -> tuple[str, dict]:
    if cmd == "status":
        return stage, _status(True, mode, stage, associated)
    if cmd not in COMMANDS:
        return stage, {"ok": False}
    return cmd, _status(True, mode, cmd, associated)


def _status(ok: bool, mode: str, stage: str, associated: bool) -> dict:
    return {"ok": ok, "mode": mode, "stage": stage, "associated": associated}


@dataclass
class Box:
    mode: str
    stage: str
    associated: bool
    attempt: Attempt
    web: AppState
    stop: threading.Event = field(default_factory=threading.Event)
    changed: threading.Event = field(default_factory=threading.Event)
    generation: int = 0
    resume: str = "idle"
    join_flash: bool = False
    fail_flash: bool = False
    cue: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def secrets(self) -> tuple[str, str]:
        return (self.attempt.sid, self.attempt.code)

    def set_stage(self, stage: str) -> None:
        with self.lock:
            if stage == "leds" and self.stage != "leds":
                self.resume = self.stage
            self.stage = stage
            self.generation += 1
            self.web.stage = stage
            self.changed.set()

    def set_associated(self, associated: bool) -> None:
        with self.lock:
            self.associated = associated

    def arm_join_flash(self) -> None:
        with self.lock:
            self.join_flash = True

    def take_join_flash(self) -> bool:
        with self.lock:
            armed = self.join_flash
            self.join_flash = False
            return armed

    def arm_fail_flash(self) -> None:
        """Cut the current pattern. The stage does not change."""

        with self.lock:
            self.fail_flash = True
            self.cue += 1
            self.changed.set()

    def take_fail_flash(self) -> bool:
        with self.lock:
            armed = self.fail_flash
            self.fail_flash = False
            return armed

    def note_flash(self, name: str) -> None:
        """Publish a red or green cue for /debug. The extra second is so a refresh can still see it."""

        if name not in {"red", "green"}:
            return
        hold = JOIN_FLASHES * (JOIN_ON_S + JOIN_OFF_S) + FLASH_LINGER_S
        with self.lock:
            self.web.strip_cue = (name, time.monotonic() + hold)

    def clear_flash(self, name: str) -> None:
        if not name:
            return
        with self.lock:
            if self.web.strip_cue[0] == name:
                self.web.strip_cue = ("", 0.0)

    def live(self, gen: int, cue: int) -> bool:
        with self.lock:
            return not self.stop.is_set() and self.generation == gen and self.cue == cue

    def frame(self) -> tuple[str, int, int]:
        with self.lock:
            return self.stage, self.generation, self.cue

    def snapshot(self) -> tuple[str, str, bool, int]:
        with self.lock:
            return self.mode, self.stage, self.associated, self.generation

    def wait(self, timeout: float) -> None:
        self.changed.wait(timeout)


def main() -> None:
    config_path = Path(os.environ.get("STARJAR_CONFIG", "config.toml"))
    if not config_path.is_file():
        config_path = Path("config.example.toml")
    config = load_config(config_path)
    attempt_dir = config.attempt
    if not attempt_dir.is_dir():
        _log("attempt directory is missing")
        raise SystemExit(1)
    helper = RadioHelper()
    try:
        helper.delete_attempts()
    except RadioError:
        _log("could not delete an attempt profile")
    # /run/starjar/hold keeps the bench dark. Unplug clears it. The jar tests touch it.
    held = (attempt_dir / "hold").is_file()
    if held:
        mode = "challenge"
    else:
        try:
            mode = wait_for_mode(helper.snapshot, time.sleep, time.monotonic)
        except RadioError:
            _log("could not read the radio")
            mode = "challenge"
    _log(f"mode {mode}")
    rng_mod = __import__("random")
    rng = rng_mod.SystemRandom()
    attempt = load_or_create(attempt_dir, rng)
    secret_path = load_or_create_gate(attempt_dir, rng)
    stage = "idle" if held or mode == "diagnostic" else "phase1"
    web_state = AppState(
        www=config.www,
        challenge_tree=config.challenge_tree,
        scoreboard=config.scoreboard,
        attempt=attempt,
        secret_path=secret_path,
        attempt_dir=attempt_dir,
        stage=stage,
    )
    box = Box(
        mode=mode,
        stage=web_state.stage,
        associated=False,
        attempt=attempt,
        web=web_state,
    )
    web_state.on_stage = box.set_stage
    web_state.on_fail = box.arm_fail_flash
    strip = SocketStrip(config.led_count)
    paint(strip, OFF)
    strip.show()
    _start_web(web_state, config.host, config.port)
    control = threading.Thread(target=_control, args=(box,), name="control", daemon=True)
    control.start()
    morse = threading.Thread(target=_morse, args=(box, strip, helper), name="morse", daemon=True)
    morse.start()
    radio = threading.Thread(target=_radio, args=(box, helper), name="radio", daemon=True)
    radio.start()
    _install_stop(box)
    _log("ready")
    while not box.stop.wait(3600):
        pass
    paint(strip, OFF)
    strip.show()


def _start_web(state: AppState, host: str, port: int) -> None:
    def run() -> None:
        web.run_app(make_app(state), host=host, port=port, access_log=None, handle_signals=False)

    threading.Thread(target=run, name="web", daemon=True).start()


def _control(box: Box, path: Path = CONTROL_SOCKET) -> None:
    if path.exists():
        path.unlink()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    os.chmod(path, 0o660)
    sock.listen(4)
    sock.settimeout(0.5)
    try:
        while not box.stop.is_set():
            try:
                conn, _ = sock.accept()
            except TimeoutError:
                continue
            with conn:
                _one_command(conn, box)
    finally:
        sock.close()


def _one_command(conn: socket.socket, box: Box) -> None:
    try:
        data = b""
        conn.settimeout(2)
        while b"\n" not in data and len(data) < 1024:
            chunk = conn.recv(256)
            if not chunk:
                break
            data += chunk
        cmd = json.loads(data.decode("ascii")).get("cmd", "")
        mode, stage, associated, _gen = box.snapshot()
        new_stage, payload = command_result(str(cmd), mode, stage, associated)
        if cmd != "status" and payload.get("ok") and new_stage != stage:
            box.set_stage(new_stage)
            payload = _status(True, mode, new_stage, associated)
        conn.sendall((json.dumps(payload) + "\n").encode("ascii"))
    except Exception:
        try:
            conn.sendall(b'{"ok":false}\n')
        except OSError:
            pass


def _radio(box: Box, helper: RadioHelper) -> None:
    """Drop a cancelled hunt. The connect itself waits until the Morse finishes."""

    hunting = False
    while not box.stop.is_set():
        _mode, stage, associated, _gen = box.snapshot()
        if radio_wanted(stage):
            hunting = True
            box.wait(0.5)
            continue
        if hunting and not associated:
            _drop_attempt(helper)
        hunting = False
        box.wait(0.5)


def _phase1(box: Box, seen: int) -> bool:
    _mode, stage, _associated, gen = box.snapshot()
    return phase1_still(stage, gen, seen)


def _joined(box: Box) -> None:
    """Association landed. The strip flashes green, then spells the code."""

    box.set_associated(True)
    box.arm_join_flash()
    box.set_stage("phase2")


def _drop_attempt(helper: RadioHelper) -> None:
    try:
        helper.delete_attempts()
    except RadioError:
        _log("could not drop the attempt network")


def _attempt(box: Box, helper: RadioHelper, seen: int) -> None:
    """One connect, after the SID has been spelled. A miss leaves the stage alone."""

    if not _phase1(box, seen):
        return
    try:
        helper.ensure()
        if not _phase1(box, seen):
            _drop_attempt(helper)
            return
        if helper.joined():
            _joined(box)
            return
        if not _phase1(box, seen):
            _drop_attempt(helper)
            return
        helper.up()
        if _phase1(box, seen) and helper.joined():
            _joined(box)
            return
        if not _phase1(box, seen):
            _drop_attempt(helper)
    except RadioError:
        _log("wlan0 connect attempt failed", box.secrets())
        if not _phase1(box, seen):
            _drop_attempt(helper)


def _morse(box: Box, strip: SocketStrip, helper: RadioHelper) -> None:
    while not box.stop.is_set():
        stage, gen, cue = box.frame()
        if box.take_fail_flash():
            _flashes(strip, box, gen, cue, RED)
            continue
        if stage in {"phase1", "phase1-dry"}:
            signals = iter_signals(phase_one_phrase(box.attempt.sid))
            signals.append(Signal(False, WORD_GAP))
            _play(signals, strip, box, gen, cue)
            if not box.live(gen, cue):
                continue
            if not radio_wanted(stage):
                continue
            _attempt(box, helper, gen)
            if box.live(gen, cue) and _phase1(box, gen):
                _flashes(strip, box, gen, cue, RED)
        elif stage == "phase2":
            if box.take_join_flash() and not _flashes(strip, box, gen, cue, GREEN):
                continue
            signals = encode(box.attempt.code) + [Signal(False, WORD_GAP)]
            _play(signals, strip, box, gen, cue)
        elif stage == "phase3":
            _hold_colors(PHASE3_COLORS, PHASE3_HOLD_S, strip, box, gen, cue)
        elif stage == "victory":
            _hold_colors(cycle_colors(), CYCLE_HOLD_S, strip, box, gen, cue)
        elif stage == "leds":
            _self_test(strip, box, gen, cue)
            if box.live(gen, cue):
                box.set_stage(box.resume or "idle")
        else:
            paint(strip, OFF)
            strip.show()
            box.wait(0.5)


def _play(signals, strip: SocketStrip, box: Box, gen: int, cue: int) -> None:
    def sleep_units(units: int) -> None:
        remaining = units * UNIT_S
        while remaining > 0:
            if not box.live(gen, cue):
                raise _Cut
            step = min(0.05, remaining)
            time.sleep(step)
            remaining -= step

    try:
        from starjar.leds import play

        play(signals, strip, sleep_units)
    except _Cut:
        return


def _flashes(strip: SocketStrip, box: Box, gen: int, cue: int, color) -> bool:
    if not box.live(gen, cue):
        return False
    name = _flash_name(color)
    if name:
        box.note_flash(name)
    for _ in range(JOIN_FLASHES):
        if not _paint_for(strip, box, gen, cue, color, JOIN_ON_S):
            box.clear_flash(name)
            return False
        if not _paint_for(strip, box, gen, cue, OFF, JOIN_OFF_S):
            box.clear_flash(name)
            return False
    return True


def _flash_name(color) -> str:
    if color == GREEN:
        return "green"
    if color == RED:
        return "red"
    return ""


def _hold_colors(colors, seconds: float, strip: SocketStrip, box: Box, gen: int, cue: int) -> None:
    for color in colors:
        if not _paint_for(strip, box, gen, cue, color, seconds):
            return


def _paint_for(strip: SocketStrip, box: Box, gen: int, cue: int, color, seconds: float) -> bool:
    if not box.live(gen, cue):
        return False
    paint(strip, color)
    strip.show()
    remaining = seconds
    while remaining > 0:
        if not box.live(gen, cue):
            return False
        step = min(0.05, remaining)
        time.sleep(step)
        remaining -= step
    return box.live(gen, cue)


def _self_test(strip: SocketStrip, box: Box, gen: int, cue: int) -> None:
    for color in (DOT_COLOR, DASH_COLOR, OFF):
        if not _paint_for(strip, box, gen, cue, color, 0.4):
            return


def _log(message: str, secrets: tuple[str, ...] = ()) -> None:
    print(scrub(message, secrets), file=sys.stderr, flush=True)


class _Cut(Exception):
    pass


def _install_stop(box: Box) -> None:
    def _stop(_signum, _frame) -> None:
        box.stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
