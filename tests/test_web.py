import asyncio
import hashlib
import os
import time
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from starjar.bench import LOCAL_CODE, LOCAL_SID, prepare_local
from starjar.keeper import KEEPER_SHA256
from starjar.secrets import Attempt, reset_attempt
from starjar.web import (
    TAUNT_CODE,
    TAUNT_PATH,
    TAUNT_PHRASE,
    AppState,
    debug_text,
    make_app,
    valid_pages,
)
from tests.conftest import writable_run_dir

GATE = "/adhaienidgaitbad"


def _state(tmp_path: Path, attempt: Attempt) -> AppState:
    root = tmp_path / "challenge_tree"
    (root / "images").mkdir(parents=True)
    www = tmp_path / "www"
    www.mkdir()
    (www / "index.html").write_text("brython.js\n/get/\n", encoding="utf-8")
    (www / "brython.js").write_text("brython", encoding="utf-8")
    (www / "brython_stdlib.js").write_text("stdlib", encoding="utf-8")
    return AppState(
        www=www,
        challenge_tree=root,
        scoreboard=tmp_path / "scoreboard.json",
        attempt=attempt,
        secret_path=GATE,
    )


async def test_debug_hides_the_code_and_secret_route_requires_it(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    app = make_app(_state(tmp_path, attempt))
    async with TestClient(TestServer(app)) as client:
        debug = await client.get("/debug")
        debug_body = await debug.text()
        assert debug.status == 200
        assert "text/html" in debug.headers["Content-Type"]
        assert 'src="/brython.js"' in debug_body
        assert "linear-gradient" in debug_body
        assert ".css" not in debug_body
        for line in debug_text("phase2").splitlines():
            assert line in debug_body
        assert "The jar is now spelling the code." in debug_body
        assert "stage: phase2" in debug_body
        assert attempt.code not in debug_body
        assert attempt.sid not in debug_body

        wrong = await client.post(GATE, data={"code": "NOPE"})
        wrong_body = await wrong.text()
        assert wrong.status == 200
        assert TAUNT_CODE.strip() in wrong_body
        assert attempt.code not in wrong_body
        assert "Traceback" not in wrong_body

        right = await client.post(GATE, data={"code": attempt.code})
        right_body = await right.text()
        assert right.status == 200
        assert "Ask someone who was there." in right_body
        assert "What did they say?" in right_body
        assert f'action="{GATE}"' in right_body
        assert "/debrief" not in right_body
        assert "Name or initials" not in right_body
        assert 'name="message"' not in right_body
        assert "STOP DOING" not in right_body
        assert attempt.code not in right_body
        assert "Traceback" not in right_body


async def test_jail_over_http_and_scoreboard_is_not_the_reader(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    outside = tmp_path / "outside.txt"
    outside.write_text("One.\n", encoding="utf-8")
    state = _state(tmp_path, attempt)
    (state.challenge_tree / "leak").symlink_to(outside)
    state.scoreboard.write_text('[{"initials":"AL","time":9,"code":"Q7K2"}]\n', encoding="utf-8")
    (state.challenge_tree / "scoreboard.json").write_text('[{"initials":"NO","time":1}]\n', encoding="utf-8")
    (state.challenge_tree / "robots.txt").write_text(
        Path("challenge_tree/robots.txt").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    app = make_app(state)

    async with TestClient(TestServer(app)) as client:
        listing = await client.get("/get/")
        listed = await listing.text()
        assert "images/" in listed
        assert "robots.txt" in listed
        assert "routes.py.bak" not in listed
        assert GATE not in listed
        assert "debrief" not in listed
        assert attempt.code not in listed

        hint = await client.get("/get/*")
        hint_body = await hint.text()
        assert hint.status == 400
        assert "Valid pages:" in hint_body
        for page in valid_pages(state):
            assert page in hint_body
        assert "debrief" not in hint_body
        assert attempt.code not in hint_body
        assert attempt.sid not in hint_body

        leak = await client.get("/get/leak")
        leak_body = await leak.text()
        assert leak.status == 404
        assert "One." not in leak_body
        assert TAUNT_PATH.strip() in leak_body
        assert "Traceback" not in leak_body

        missing = await client.get("/get/images/nope.png")
        missing_body = await missing.text()
        assert missing.status == 404
        assert GATE not in missing_body
        assert "Valid pages:" not in missing_body
        assert "Traceback" not in missing_body

        robots = await client.get("/robots.txt")
        robots_body = await robots.text()
        assert robots.status == 200
        assert "Disallow: /get/" in robots_body
        assert GATE not in robots_body
        assert "debrief" not in robots_body
        via_get = await client.get("/get/robots.txt")
        assert via_get.status == 200
        assert GATE not in await via_get.text()

        images = await client.get("/get/images")
        assert images.status == 200
        assert "Traceback" not in await images.text()

        board = await client.get("/scoreboard")
        payload = await board.json()
        assert payload == [{"initials": "AL", "message": "", "time": 9}]
        assert "code" not in await board.text()
        shown = await client.get("/scoreboard", headers={"Accept": "text/html"})
        shown_body = await shown.text()
        assert shown.status == 200
        assert "text/html" in shown.headers["Content-Type"]
        assert 'src="/brython.js"' in shown_body
        assert "linear-gradient" in shown_body
        assert ".css" not in shown_body
        assert "AL" in shown_body
        assert "Q7K2" not in shown_body
        assert "code" not in shown_body
        assert 'name="initials"' not in shown_body
        assert 'name="message"' not in shown_body

        page = await client.get("/")
        assert page.status == 200


async def test_keeper_phrase_is_asked_for_and_never_shown(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    phrase = "told-by-the-keeper"
    state = _state(tmp_path, attempt)
    state.keeper_sha256 = hashlib.sha256(phrase.encode("utf-8")).hexdigest()
    app = make_app(state)
    async with TestClient(TestServer(app)) as client:
        debug = await client.get("/debug")
        assert phrase not in await debug.text()
        assert KEEPER_SHA256 not in await debug.text()

        early = await client.post(GATE, data={"phrase": phrase})
        early_body = await early.text()
        assert phrase not in early_body
        assert "That is the one." not in early_body
        assert TAUNT_CODE.strip() in early_body

        opened = await client.post(GATE, data={"code": attempt.code})
        opened_body = await opened.text()
        assert opened.status == 200
        assert state.stage == "phase3"
        assert "What did they say?" in opened_body
        assert "Ask someone who was there." in opened_body
        assert phrase not in opened_body
        assert state.keeper_sha256 not in opened_body
        assert KEEPER_SHA256 not in opened_body
        assert attempt.code not in opened_body

        wrong = await client.post(GATE, data={"phrase": "nope"})
        wrong_body = await wrong.text()
        assert state.stage == "phase3"
        assert TAUNT_PHRASE in wrong_body
        assert "What did they say?" in wrong_body
        assert phrase not in wrong_body
        assert state.keeper_sha256 not in wrong_body
        assert "That is the one." not in wrong_body

        right = await client.post(GATE, data={"phrase": phrase}, allow_redirects=False)
        assert right.status == 303
        assert right.headers["Location"].endswith("/scoreboard")
        assert state.stage == "victory"
        assert phrase not in right.headers["Location"]
        assert state.keeper_sha256 not in right.headers.get("Location", "")
        assert attempt.code not in right.headers.get("Location", "")
        board = await client.get("/scoreboard", headers={"Accept": "text/html"})
        board_body = await board.text()
        assert "Name or initials" in board_body
        assert 'name="message"' in board_body
        assert phrase not in board_body
        assert state.keeper_sha256 not in board_body
        assert attempt.code not in board_body


async def test_final_stage_signs_once_per_boot_and_sends_them_to_the_board(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    phrase = "told-by-the-keeper"
    state = _state(tmp_path, attempt)
    state.keeper_sha256 = hashlib.sha256(phrase.encode("utf-8")).hexdigest()
    state.attempt_dir = writable_run_dir() / f"starjar-pytest-sign-{os.getpid()}"
    state.attempt_dir.mkdir(mode=0o700)
    state.scoreboard.write_text(
        '[{"initials":"Sam","message":"was here","time":3,"code":"Q7K2"}]\n',
        encoding="utf-8",
    )
    app = make_app(state)
    try:
        async with TestClient(TestServer(app)) as client:
            blocked = await client.post("/scoreboard", data={"initials": "Nope", "message": "hi"})
            assert blocked.status == 405
            assert "Nope" not in state.scoreboard.read_text(encoding="utf-8")

            opened = await client.post(GATE, data={"code": attempt.code})
            opened_body = await opened.text()
            assert "What did they say?" in opened_body
            assert "Name or initials" not in opened_body
            assert 'name="message"' not in opened_body
            assert "Sam" not in opened_body
            assert attempt.code not in opened_body
            assert attempt.sid not in opened_body

            wrong = await client.post(
                GATE,
                data={"phrase": "nope", "initials": "Nope", "message": "hi"},
            )
            assert TAUNT_PHRASE in await wrong.text()
            assert "Name or initials" not in await wrong.text()
            assert "Nope" not in state.scoreboard.read_text(encoding="utf-8")

            client.session.cookie_jar.clear()
            signed = await client.post(
                GATE,
                data={
                    "phrase": phrase,
                    "initials": " <b>Al</b> ",
                    "message": "<script>alert(1)</script> Q7K2",
                },
                allow_redirects=False,
            )
            assert signed.status == 303
            assert signed.headers["Location"].endswith("/scoreboard")
            assert phrase not in signed.headers["Location"]
            assert attempt.code not in signed.headers.get("Location", "")
            assert "Al" not in state.scoreboard.read_text(encoding="utf-8")
            assert state.stage == "victory"

            waiting = await client.get("/scoreboard", headers={"Accept": "text/html"})
            waiting_body = await waiting.text()
            assert "Name or initials" in waiting_body
            assert 'name="message"' in waiting_body
            assert "Sam" in waiting_body
            assert "was here" in waiting_body

            blank = await client.post("/scoreboard", data={"initials": "  ", "message": "hi"})
            assert "Write a name or initials." in await blank.text()
            assert not (state.attempt_dir / "signed").exists()

            kept = await client.post(
                "/scoreboard",
                data={
                    "initials": " <b>Al</b> ",
                    "message": "<script>alert(1)</script> Q7K2",
                },
                allow_redirects=False,
            )
            assert kept.status == 303
            assert kept.headers["Location"].endswith("/scoreboard")

            board = await client.get("/scoreboard", headers={"Accept": "text/html"})
            body = await board.text()
            assert "Al" in body
            assert "alert(1)" in body
            assert "<script>alert" not in body
            assert "<b>" not in body
            assert "linear-gradient" in body
            assert "Sam" in body
            assert "was here" in body
            assert attempt.code not in body
            assert 'name="initials"' not in body
            stored = state.scoreboard.read_text(encoding="utf-8")
            assert stored.count("Al") == 1
            assert "Q7K2" not in stored
            assert "AB12CD34" not in stored
            assert "<script>" not in stored
            flag = (state.attempt_dir / "signed").read_text(encoding="utf-8")
            assert flag == ""
            assert phrase not in flag

            again = await client.post(
                "/scoreboard",
                data={"initials": "Bea", "message": "second"},
                allow_redirects=False,
            )
            assert again.status == 303
            assert again.headers["Location"].endswith("/scoreboard")
            assert "Bea" not in state.scoreboard.read_text(encoding="utf-8")

        restarted = AppState(
            www=state.www,
            challenge_tree=state.challenge_tree,
            scoreboard=state.scoreboard,
            attempt=attempt,
            secret_path=GATE,
            attempt_dir=state.attempt_dir,
            keeper_sha256=state.keeper_sha256,
        )
        async with TestClient(TestServer(make_app(restarted))) as client:
            client.session.cookie_jar.clear()
            late = await client.post(
                GATE,
                data={"phrase": phrase, "initials": "Cy", "message": "after restart"},
                allow_redirects=False,
            )
            assert late.status == 303
            assert late.headers["Location"].endswith("/scoreboard")
            denied = await client.post(
                "/scoreboard",
                data={"initials": "Cy", "message": "after restart"},
                allow_redirects=False,
            )
            assert denied.status == 303
            assert "Cy" not in state.scoreboard.read_text(encoding="utf-8")
    finally:
        for name in ("signed", "code_ok"):
            flag = state.attempt_dir / name
            if flag.exists() or flag.is_symlink():
                flag.unlink()
        state.attempt_dir.rmdir()


async def test_raw_dotdot_does_not_escape(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    outside = tmp_path / "passwd"
    outside.write_text("root:x:0:0:root:/root:/bin/sh\n", encoding="utf-8")
    app = make_app(_state(tmp_path, attempt))
    runner = __import__("aiohttp").web.AppRunner(app)
    await runner.setup()
    site = __import__("aiohttp").web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = [sock for sock in site._server.sockets]  # type: ignore[attr-defined]
    port = sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /get/../../etc/passwd HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        await writer.drain()
        body = await reader.read()
        writer.close()
        await writer.wait_closed()
    finally:
        await runner.cleanup()
    assert b"Traceback" not in body
    assert b"root:x:" not in body
    assert outside.read_text(encoding="utf-8").encode() not in body


def test_debug_narrates_the_stage_and_hides_the_code():
    attempt = Attempt("AB12CD34", "Q7K2")
    for stage in ("idle", "phase1", "phase1-dry", "phase2", "phase3", "victory", "leds", "nope"):
        text = debug_text(stage)
        assert attempt.sid not in text
        assert attempt.code not in text
        assert "stage: " in text
    assert "The jar is now spelling the code." in debug_text("phase2")
    assert "alternating blue and yellow" in debug_text("phase3")
    assert "not spelling the code" in debug_text("phase3")
    assert "cycling colors" in debug_text("victory")
    assert "not spelling the code" in debug_text("victory")
    assert "now spelling the code" not in debug_text("idle")
    assert "stage: unknown" in debug_text("nope")
    assert "nope" not in debug_text("nope")


def test_committed_tree_names_the_list_and_the_secret_path():
    html = Path("www/index.html").read_text(encoding="utf-8")
    assert 'src="/brython.js"' in html
    assert 'src="/brython_stdlib.js"' in html
    assert "/get/" in html
    assert "/scoreboard" in html
    assert "cdn" not in html.lower()
    assert "http://" not in html.lower()
    assert "https://" not in html.lower()
    version = Path("www/brython.version").read_text(encoding="utf-8")
    assert version.startswith("3.15.0\n")
    assert Path("www/brython.js").stat().st_size > 100_000
    assert Path("www/brython_stdlib.js").stat().st_size > 100_000
    assert not Path("challenge_tree/routes.py.bak").exists()
    robots = Path("challenge_tree/robots.txt").read_text(encoding="utf-8")
    assert "Disallow: /get/" in robots
    assert "debrief" not in robots
    assert "routes.py.bak" not in robots
    images = Path("challenge_tree/images")
    figures = [
        path
        for path in images.iterdir()
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    ]
    assert figures == []


async def test_debug_names_a_live_red_or_green_flash(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    state = _state(tmp_path, attempt)
    state.strip_cue = ("red", time.monotonic() + 30)
    app = make_app(state)
    async with TestClient(TestServer(app)) as client:
        red = await (await client.get("/debug")).text()
        assert "The strip is red flashing." in red
        assert "stage: phase2" in red
        assert attempt.code not in red
        assert attempt.sid not in red
        state.strip_cue = ("green", time.monotonic() + 30)
        green = await (await client.get("/debug")).text()
        assert "The strip is green flashing." in green
        assert "red flashing" not in green
        state.strip_cue = ("red", time.monotonic() - 1)
        stale = await (await client.get("/debug")).text()
        assert "red flashing" not in stale
        assert "green flashing" not in stale
        for line in debug_text("phase2").splitlines():
            assert line in stale


async def test_the_secret_page_changes_the_strip_stage(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    state = _state(tmp_path, attempt)
    seen: list[str] = []
    fails: list[str] = []
    state.on_stage = seen.append
    state.on_fail = lambda: fails.append("fail")
    app = make_app(state)
    async with TestClient(TestServer(app)) as client:
        opened = await client.get(GATE)
        assert opened.status == 200
        assert attempt.code not in await opened.text()
        assert state.stage == "phase3"
        assert seen == ["phase3"]

        wrong = await client.post(GATE, data={"code": "NOPE"})
        assert TAUNT_CODE.strip() in await wrong.text()
        assert state.stage == "phase3"
        assert seen == ["phase3"]
        assert fails == ["fail"]

        right = await client.post(GATE, data={"code": attempt.code})
        assert "What did they say?" in await right.text()
        assert attempt.code not in await right.text()
        assert state.stage == "phase3"
        assert seen == ["phase3"]
        assert fails == ["fail"]

        phrase = "told-by-the-keeper"
        state.keeper_sha256 = hashlib.sha256(phrase.encode("utf-8")).hexdigest()
        missed = await client.post(GATE, data={"phrase": "nope"})
        assert TAUNT_PHRASE in await missed.text()
        assert state.stage == "phase3"
        assert seen == ["phase3"]
        assert fails == ["fail", "fail"]
        assert phrase not in await missed.text()

        solved = await client.post(GATE, data={"phrase": phrase}, allow_redirects=False)
        assert solved.status == 303
        assert solved.headers["Location"].endswith("/scoreboard")
        assert state.stage == "victory"
        assert seen == ["phase3", "victory"]
        assert phrase not in solved.headers["Location"]
        home = await client.get("/")
        assert "What did they say?" not in await home.text()
        quiet = await client.get("/scoreboard", headers={"Accept": "text/html"})
        assert "Name or initials" in await quiet.text()


async def test_local_site_serves_the_fixture_without_the_pi(tmp_path: Path):
    attempt_dir = writable_run_dir() / f"starjar-pytest-web-{os.getpid()}"
    reset_attempt(attempt_dir)
    scoreboard = tmp_path / "scoreboard.json"
    try:
        state = prepare_local(Path("."), attempt_dir, scoreboard)
        assert state.attempt == Attempt(LOCAL_SID, LOCAL_CODE)
        app = make_app(state)
        async with TestClient(TestServer(app)) as client:
            page = await client.get("/")
            assert page.status == 200
            assert "brython.js" in await page.text()
            debug = await client.get("/debug")
            debug_body = await debug.text()
            assert LOCAL_CODE not in debug_body
            assert LOCAL_SID not in debug_body
            wrong = await client.post(state.secret_path, data={"code": "NOPE"})
            assert TAUNT_CODE.strip() in await wrong.text()
            right = await client.post(state.secret_path, data={"code": LOCAL_CODE})
            body = await right.text()
            assert "What did they say?" in body
            assert "Name or initials" not in body
            assert "STOP DOING" not in body
            assert LOCAL_CODE not in body
            assert "Traceback" not in body
    finally:
        reset_attempt(attempt_dir)


def test_config_example_has_pin_18_and_no_secrets():
    from starjar.config import load_config

    text = Path("config.example.toml").read_text(encoding="utf-8").lower()
    assert "password" not in text
    assert "ssid" not in text
    config = load_config(Path("config.example.toml"), base=Path("."))
    assert config.led_pin == 18
    assert config.led_count == 50
    assert config.attempt == Path("/run/starjar")
    assert "trivia" not in text
    assert config.scoreboard == Path("/var/lib/starjar/scoreboard.json")
    assert not Path("trivia.example.toml").exists()
    assert not Path("starjar/trivia.py").exists()
    from starjar.leds import pwm_kwargs

    kwargs = pwm_kwargs(config.led_count, config.led_pin, config.led_order)
    assert kwargs["pin"] == 18
    assert kwargs["channel"] == 0
    assert "spi" not in kwargs
