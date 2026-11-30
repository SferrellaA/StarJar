import asyncio
import hashlib
import os
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from starjar.bench import LOCAL_CODE, LOCAL_SID, prepare_local
from starjar.keeper import KEEPER_SHA256
from starjar.secrets import Attempt, reset_attempt
from starjar.web import (
    SECRET_PATH,
    TAUNT_CODE,
    TAUNT_PATH,
    TAUNT_PHRASE,
    VALID_PAGES,
    AppState,
    debug_text,
    make_app,
)
from tests.conftest import writable_run_dir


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
    )


async def test_debug_hides_the_code_and_secret_route_requires_it(tmp_path: Path):
    attempt = Attempt("AB12CD34", "Q7K2")
    app = make_app(_state(tmp_path, attempt))
    async with TestClient(TestServer(app)) as client:
        debug = await client.get("/debug")
        debug_body = await debug.text()
        assert debug.status == 200
        assert debug_body.strip() == debug_text("phase2")
        assert "The jar is now spelling the code." in debug_body
        assert "stage: phase2" in debug_body
        assert attempt.code not in debug_body
        assert attempt.sid not in debug_body

        wrong = await client.post(SECRET_PATH, data={"code": "NOPE"})
        wrong_body = await wrong.text()
        assert wrong.status == 200
        assert TAUNT_CODE.strip() in wrong_body
        assert attempt.code not in wrong_body
        assert "Traceback" not in wrong_body

        right = await client.post(SECRET_PATH, data={"code": attempt.code})
        right_body = await right.text()
        assert right.status == 200
        assert "Ask someone who was there." in right_body
        assert "What did they say?" in right_body
        assert "<li>" not in right_body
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
    app = make_app(state)

    async with TestClient(TestServer(app)) as client:
        listing = await client.get("/get/")
        listed = await listing.text()
        assert "images/" in listed
        assert "routes.py.bak" not in listed
        assert "robots.txt" not in listed
        assert SECRET_PATH not in listed
        assert attempt.code not in listed

        hint = await client.get("/get/*")
        hint_body = await hint.text()
        assert hint.status == 400
        assert "Valid pages:" in hint_body
        for page in VALID_PAGES:
            assert page in hint_body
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
        assert SECRET_PATH not in missing_body
        assert "Valid pages:" not in missing_body
        assert "Traceback" not in missing_body

        robots = await client.get("/robots.txt")
        robots_body = await robots.text()
        assert robots.status == 404
        assert SECRET_PATH not in robots_body

        images = await client.get("/get/images")
        assert images.status == 200
        assert "Traceback" not in await images.text()

        board = await client.get("/scoreboard")
        payload = await board.json()
        assert payload == [{"initials": "AL", "time": 9}]
        assert "code" not in await board.text()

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

        early = await client.post(SECRET_PATH, data={"phrase": phrase})
        early_body = await early.text()
        assert phrase not in early_body
        assert "That is the one." not in early_body
        assert TAUNT_CODE.strip() in early_body

        opened = await client.post(SECRET_PATH, data={"code": attempt.code})
        opened_body = await opened.text()
        assert opened.status == 200
        assert "What did they say?" in opened_body
        assert "Ask someone who was there." in opened_body
        assert phrase not in opened_body
        assert state.keeper_sha256 not in opened_body
        assert KEEPER_SHA256 not in opened_body
        assert attempt.code not in opened_body

        wrong = await client.post(SECRET_PATH, data={"phrase": "nope"})
        wrong_body = await wrong.text()
        assert TAUNT_PHRASE in wrong_body
        assert "What did they say?" in wrong_body
        assert phrase not in wrong_body
        assert state.keeper_sha256 not in wrong_body
        assert "That is the one." not in wrong_body

        right = await client.post(SECRET_PATH, data={"phrase": phrase})
        right_body = await right.text()
        assert "That is the one." in right_body
        assert phrase not in right_body
        assert state.keeper_sha256 not in right_body
        assert attempt.code not in right_body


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
    for stage in ("idle", "phase1", "phase1-dry", "phase2", "victory", "leds", "nope"):
        text = debug_text(stage)
        assert attempt.sid not in text
        assert attempt.code not in text
        assert "stage: " in text
    assert "The jar is now spelling the code." in debug_text("phase2")
    assert "now spelling the code" not in debug_text("idle")
    assert "stage: unknown" in debug_text("nope")
    assert "nope" not in debug_text("nope")


def test_committed_tree_names_the_list_and_the_secret_path():
    html = Path("www/index.html").read_text(encoding="utf-8")
    assert 'src="/brython.js"' in html
    assert 'src="/brython_stdlib.js"' in html
    assert "/get/" in html
    assert "cdn" not in html.lower()
    assert "http://" not in html.lower()
    assert "https://" not in html.lower()
    version = Path("www/brython.version").read_text(encoding="utf-8")
    assert version.startswith("3.15.0\n")
    assert Path("www/brython.js").stat().st_size > 100_000
    assert Path("www/brython_stdlib.js").stat().st_size > 100_000
    assert not Path("challenge_tree/routes.py.bak").exists()
    assert not Path("challenge_tree/robots.txt").exists()
    assert SECRET_PATH in VALID_PAGES
    images = Path("challenge_tree/images")
    figures = [
        path
        for path in images.iterdir()
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}
    ]
    assert figures == []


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
            wrong = await client.post(SECRET_PATH, data={"code": "NOPE"})
            assert TAUNT_CODE.strip() in await wrong.text()
            right = await client.post(SECRET_PATH, data={"code": LOCAL_CODE})
            body = await right.text()
            assert "What did they say?" in body
            assert "<li>" not in body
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
