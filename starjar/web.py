"""Sloppy routes, jailed reads. The debug route does not know the code."""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import unquote

from aiohttp import web

from starjar.jail import JailError, resolve_inside
from starjar.keeper import KEEPER_SHA256, phrase_matches
from starjar.scoreboard import load_public, record
from starjar.secrets import Attempt, valid_secret_path

TAUNT_PATH = "Nothing in the jar by that name."
TAUNT_CODE = "That is not what the jar is spelling."
TAUNT_PHRASE = "That is not what they said."
STAGE3_COOKIE = "starjar-stage3"
FINAL_COOKIE = "starjar-final"
_SIGN_LOCK = threading.Lock()
TEXT_SUFFIXES = {".py", ".txt", ".toml", ".md", ".html", ".css"}


@dataclass
class AppState:
    www: Path
    challenge_tree: Path
    scoreboard: Path
    attempt: Attempt
    # Random each boot. /get/* names it. robots.txt does not.
    secret_path: str
    # /run/starjar on the jar. The once-per-boot sign lives here, not on the board.
    attempt_dir: Path | None = None
    # idle, phase1, phase1-dry, phase2, phase3, victory, leds. Not a secret.
    stage: str = "phase2"
    # Digest of the phrase a person says. Not the phrase.
    keeper_sha256: str = KEEPER_SHA256
    signed: bool = False
    # Service wires these to the LED loop. Tests may leave them unset.
    on_stage: Callable[[str], None] | None = None
    on_fail: Callable[[], None] | None = None
    # ("red"|"green", monotonic deadline). Replaced, never mutated. Not a Morse element.
    strip_cue: tuple[str, float] = ("", 0.0)


STATE_KEY = web.AppKey("state", AppState)
# Laptop serve only. The Pi leaves this unset so a player never sees a traceback.
SHOW_ERRORS = web.AppKey("show_errors", bool)


def make_app(state: AppState) -> web.Application:
    if not valid_secret_path(state.secret_path):
        raise ValueError("secret path")
    app = web.Application(middlewares=[guard])
    app[STATE_KEY] = state
    app.router.add_get("/", index)
    app.router.add_get("/brython.js", www_file("brython.js"))
    app.router.add_get("/brython_stdlib.js", www_file("brython_stdlib.js"))
    app.router.add_get("/debug", debug)
    app.router.add_get("/robots.txt", robots)
    secret = state.secret_path
    app.router.add_get(secret, debrief_form)
    app.router.add_post(secret, debrief_submit)
    app.router.add_get("/get", listing_root)
    app.router.add_get("/get/", listing_root)
    app.router.add_get("/get/{path:.*}", read_tail)
    app.router.add_get("/scoreboard", scoreboard_route)
    return app


@web.middleware
async def guard(request: web.Request, handler):
    raw = request.raw_path or ""
    if ".." in raw or ".." in unquote(raw) or ".." in request.path:
        return _taunt(TAUNT_PATH, status=404)
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except (JailError, FileNotFoundError):
        return _taunt(TAUNT_PATH, status=404)
    except Exception:
        if request.app.get(SHOW_ERRORS, False):
            traceback.print_exc()
        return _taunt(TAUNT_PATH, status=404)


async def index(request: web.Request) -> web.StreamResponse:
    state = _state(request)
    if state.stage == "victory":
        return web.Response(text=_stage3_page(request), content_type="text/html")
    return await _www(request, "index.html")


def www_file(name: str):
    async def handler(request: web.Request) -> web.StreamResponse:
        return await _www(request, name)

    return handler


async def debug(request: web.Request) -> web.Response:
    state = _state(request)
    flash = flash_name(state.strip_cue, time.monotonic())
    return web.Response(text=debug_text(state.stage, flash) + "\n", content_type="text/plain")


def flash_name(cue: tuple[str, float], now: float) -> str:
    """Red or green, and only while the cue is still current. Anything else is blank."""

    name, until = cue
    if now < until and name in {"red", "green"}:
        return name
    return ""


def debug_text(stage: str, flash: str = "") -> str:
    """Stage narration. Never the SID, the code, or a Morse element."""

    lines = {
        "idle": "Idle. The strip is dark. The hunt has not started.",
        "phase1": "Phase one. The jar is spelling the network name, and trying to join it.",
        "phase1-dry": (
            "Phase one, dry. The jar is spelling the network name. "
            "It has not left its current network."
        ),
        "phase2": "Phase two. The jar is now spelling the code.",
        "phase3": (
            "Phase three. The strip is alternating blue and yellow. "
            "It is not spelling the code."
        ),
        "victory": (
            "Victory. The phrase was accepted. "
            "The strip is cycling colors. It is not spelling the code."
        ),
        "leds": "LED self-test. The strip is not spelling a code.",
    }
    prose = lines.get(stage, "The jar is between stages.")
    label = stage if stage in lines else "unknown"
    flash_line = ""
    if flash == "red":
        flash_line = "\nThe strip is red flashing."
    elif flash == "green":
        flash_line = "\nThe strip is green flashing."
    return f"{prose}{flash_line}\nstage: {label}"


async def robots(request: web.Request) -> web.Response:
    path = _state(request).challenge_tree / "robots.txt"
    if not path.is_file() or path.is_symlink():
        return _taunt(TAUNT_PATH, status=404)
    return web.Response(text=path.read_text(encoding="utf-8"), content_type="text/plain")


async def debrief_form(request: web.Request) -> web.Response:
    state = _state(request)
    # The form is phase three. Blue and yellow until the phrase is accepted.
    if state.stage == "phase2":
        _advance(state, "phase3")
    action = escape(state.secret_path, quote=True)
    body = (
        "<!DOCTYPE html><html><body>"
        f'<form method="post" action="{action}">'
        '<label>Code <input name="code" autocomplete="off"></label>'
        '<button type="submit">Enter</button>'
        "</form></body></html>"
    )
    return web.Response(text=body, content_type="text/html")


async def debrief_submit(request: web.Request) -> web.Response:
    state = _state(request)
    form = await request.post()
    phrase = _text(form.get("phrase"))
    initials = _text(form.get("initials"))
    message = _text(form.get("message"))
    # A phrase with no LED cookie is just a wrong code. Do not confirm the second gate.
    if phrase and _may_offer_phrase(request, state):
        return _phrase_result(request, state, phrase.strip(), initials, message)
    if _final_ok(request, state):
        return _sign_or_ask(request, state, initials, message)
    given = _text(form.get("code"))
    if not _same(given, state.attempt.code):
        _fail(state)
        return _taunt(TAUNT_CODE, status=200)
    # The code opens the phrase. The strip stays blue and yellow until that matches.
    if state.stage != "victory":
        _advance(state, "phase3")
    response = web.Response(text=_stage3_page(request), content_type="text/html")
    response.set_cookie(
        STAGE3_COOKIE,
        _stage3_token(state.attempt.code),
        httponly=True,
        samesite="Lax",
        path="/",
    )
    return response


async def listing_root(request: web.Request) -> web.Response:
    return _listing(_state(request).challenge_tree)


async def read_tail(request: web.Request) -> web.StreamResponse:
    requested = request.match_info.get("path", "")
    if requested == "*":
        return _pages_error(request)
    return _serve_tree(request, requested)


async def scoreboard_route(request: web.Request) -> web.Response:
    entries = _board(request)
    if _wants_html(request):
        page = (
            '<!DOCTYPE html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>Challengers</title></head><body>"
            "<h1>Challengers</h1><ul>"
            + _board_list(entries)
            + "</ul></body></html>"
        )
        return web.Response(text=page, content_type="text/html")
    return web.json_response(entries)


def _serve_tree(request: web.Request, requested: str) -> web.StreamResponse:
    root = _state(request).challenge_tree
    path = resolve_inside(root, requested)
    if path.is_dir():
        return _listing(path)
    return _file(path)


def _listing(path: Path) -> web.Response:
    names = []
    for child in sorted(path.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            names.append(child.name)
        else:
            names.append(child.name + "/")
    text = ("\n".join(names) + "\n") if names else ""
    return web.Response(text=text, content_type="text/plain")


def _file(path: Path) -> web.Response:
    if path.suffix.lower() in TEXT_SUFFIXES:
        return web.Response(text=path.read_text(encoding="utf-8"), content_type="text/plain")
    return web.FileResponse(path)


async def _www(request: web.Request, name: str) -> web.StreamResponse:
    path = _state(request).www / name
    if not path.is_file() or path.is_symlink():
        return _taunt(TAUNT_PATH, status=404)
    return web.FileResponse(path)


def _state(request: web.Request) -> AppState:
    return request.app[STATE_KEY]


def _advance(state: AppState, stage: str) -> None:
    """Move the shared stage. The callback wakes the strip."""

    if state.stage == stage:
        return
    state.stage = stage
    if state.on_stage is not None:
        state.on_stage(stage)


def _fail(state: AppState) -> None:
    """Wrong code or phrase. The strip cuts in, then starts its pattern over."""

    if state.on_fail is not None:
        state.on_fail()


def _stage3_page(request: web.Request, note: str = "", solved: bool = False) -> str:
    note_html = "<p>" + escape(note) + "</p>" if note else ""
    if solved:
        lead = "<p>That is the one.</p>"
    else:
        lead = "<p>Ask someone who was there.</p>"
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        "<title>After the code</title></head><body>"
        "<h1>After the code</h1>"
        + lead
        + note_html
        + _sign_form(_state(request).secret_path, solved)
        + "<h2>Challengers</h2><ul>"
        + _board_list(_board(request))
        + "</ul></body></html>"
    )


def _sign_form(path: str, solved: bool) -> str:
    phrase = ""
    if not solved:
        phrase = (
            '<label>What did they say? <input name="phrase" autocomplete="off"></label> '
        )
    button = "Sign" if solved else "Enter"
    action = escape(path, quote=True)
    return (
        f'<form method="post" action="{action}">'
        + phrase
        + '<label>Name or initials <input name="initials" maxlength="24" autocomplete="off"></label> '
        '<label>Message <input name="message" maxlength="160" autocomplete="off"></label> '
        f'<button type="submit">{button}</button>'
        "</form>"
    )


def _phrase_result(
    request: web.Request,
    state: AppState,
    given: str,
    initials: str,
    message: str,
) -> web.Response:
    if not phrase_matches(given, state.keeper_sha256):
        _fail(state)
        return web.Response(text=_stage3_page(request, TAUNT_PHRASE), content_type="text/html")
    _advance(state, "victory")
    if _already_signed(state):
        raise web.HTTPSeeOther("/scoreboard")
    if not initials.strip():
        return _ask_for_name(request, state, "")
    return _sign_or_ask(request, state, initials, message)


def _sign_or_ask(request: web.Request, state: AppState, initials: str, message: str) -> web.Response:
    if _already_signed(state):
        raise web.HTTPSeeOther("/scoreboard")
    if not initials.strip():
        return _ask_for_name(request, state, "Write a name or initials.")
    with _SIGN_LOCK:
        if _already_signed(state):
            raise web.HTTPSeeOther("/scoreboard")
        try:
            record(state.scoreboard, initials, message, secrets=_secrets(state))
        except ValueError:
            return _ask_for_name(request, state, "Write a name or initials.")
        except OSError:
            return _ask_for_name(request, state, "The jar could not keep that.")
        _mark_signed(state)
    raise web.HTTPSeeOther("/scoreboard")


def _ask_for_name(request: web.Request, state: AppState, note: str) -> web.Response:
    response = web.Response(text=_stage3_page(request, note, solved=True), content_type="text/html")
    response.set_cookie(
        FINAL_COOKIE,
        _final_token(state.attempt.code),
        httponly=True,
        samesite="Lax",
        path="/",
    )
    return response


def _already_signed(state: AppState) -> bool:
    if state.signed:
        return True
    path = _signed_path(state)
    return path is not None and path.is_file()


def _mark_signed(state: AppState) -> None:
    state.signed = True
    path = _signed_path(state)
    if path is None:
        return
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return
    os.close(fd)


def _signed_path(state: AppState) -> Path | None:
    if state.attempt_dir is None:
        return None
    path = state.attempt_dir / "signed"
    if path.is_symlink():
        return None
    return path


def _board(request: web.Request) -> list[dict]:
    state = _state(request)
    try:
        return load_public(state.scoreboard, _secrets(state))
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []


def _board_list(entries: list[dict]) -> str:
    rows = []
    for entry in entries:
        name = escape(str(entry.get("initials", "")))
        message = escape(str(entry.get("message", "")))
        if not name:
            continue
        if message:
            rows.append(f"<li>{name} — {message}</li>")
        else:
            rows.append(f"<li>{name}</li>")
    return "".join(rows) if rows else "<li>No one has signed yet.</li>"


def _wants_html(request: web.Request) -> bool:
    accept = request.headers.get("Accept", "")
    html_at = accept.find("text/html")
    if html_at < 0:
        return False
    json_at = accept.find("application/json")
    return json_at < 0 or html_at < json_at


def _secrets(state: AppState) -> tuple[str, ...]:
    return (state.attempt.sid, state.attempt.code)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _may_offer_phrase(request: web.Request, state: AppState) -> bool:
    if state.stage == "victory":
        return True
    return _cookie_ok(request, state, STAGE3_COOKIE, _stage3_token(state.attempt.code))


def _final_ok(request: web.Request, state: AppState) -> bool:
    return _cookie_ok(request, state, FINAL_COOKIE, _final_token(state.attempt.code))


def _cookie_ok(request: web.Request, state: AppState, name: str, expected: str) -> bool:
    return _same(request.cookies.get(name, ""), expected)


def _stage3_token(code: str) -> str:
    return hmac.new(code.encode("ascii"), b"starjar-stage3", "sha256").hexdigest()


def _final_token(code: str) -> str:
    return hmac.new(code.encode("ascii"), b"starjar-final", "sha256").hexdigest()


def _same(given: str, expected: str) -> bool:
    if not expected or len(given) != len(expected):
        return False
    return hmac.compare_digest(given, expected)


def valid_pages(state: AppState) -> tuple[str, ...]:
    """Concrete pages only. The glob is the hint, not a page."""

    return (
        "/",
        "/debug",
        state.secret_path,
        "/scoreboard",
        "/robots.txt",
        "/get/",
        "/get/images",
    )


def _pages_error(request: web.Request) -> web.Response:
    text = "Valid pages:\n" + "\n".join(valid_pages(_state(request))) + "\n"
    return web.Response(status=400, text=text, content_type="text/plain")


def _taunt(text: str, status: int) -> web.Response:
    return web.Response(status=status, text=text + "\n", content_type="text/plain")
