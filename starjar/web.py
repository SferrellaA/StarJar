"""Sloppy routes, jailed reads. The debug route does not know the code."""

from __future__ import annotations

import hmac
import json
import traceback
from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import unquote

from aiohttp import web

from starjar.jail import JailError, resolve_inside
from starjar.keeper import KEEPER_SHA256, phrase_matches
from starjar.scoreboard import load_public
from starjar.secrets import Attempt

SECRET_PATH = "/debrief"
TAUNT_PATH = "Nothing in the jar by that name."
TAUNT_CODE = "That is not what the jar is spelling."
TAUNT_PHRASE = "That is not what they said."
STAGE3_COOKIE = "starjar-stage3"
TEXT_SUFFIXES = {".py", ".txt", ".toml", ".md", ".html", ".css"}
# Concrete pages only. The glob is the hint, not a page.
VALID_PAGES = ("/", "/debug", SECRET_PATH, "/scoreboard", "/get/", "/get/images")


@dataclass
class AppState:
    www: Path
    challenge_tree: Path
    scoreboard: Path
    attempt: Attempt
    # idle, phase1, phase1-dry, phase2, victory, leds. Not a secret.
    stage: str = "phase2"
    # Digest of the phrase a person says. Not the phrase.
    keeper_sha256: str = KEEPER_SHA256


STATE_KEY = web.AppKey("state", AppState)
# Laptop serve only. The Pi leaves this unset so a player never sees a traceback.
SHOW_ERRORS = web.AppKey("show_errors", bool)


def make_app(state: AppState) -> web.Application:
    app = web.Application(middlewares=[guard])
    app[STATE_KEY] = state
    app.router.add_get("/", index)
    app.router.add_get("/brython.js", www_file("brython.js"))
    app.router.add_get("/brython_stdlib.js", www_file("brython_stdlib.js"))
    app.router.add_get("/debug", debug)
    app.router.add_get(SECRET_PATH, debrief_form)
    app.router.add_post(SECRET_PATH, debrief_submit)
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
    except (JailError, FileNotFoundError):
        return _taunt(TAUNT_PATH, status=404)
    except Exception:
        if request.app.get(SHOW_ERRORS, False):
            traceback.print_exc()
        return _taunt(TAUNT_PATH, status=404)


async def index(request: web.Request) -> web.StreamResponse:
    state = _state(request)
    if state.stage == "victory":
        return web.Response(text=_stage3_page(), content_type="text/html")
    return await _www(request, "index.html")


def www_file(name: str):
    async def handler(request: web.Request) -> web.StreamResponse:
        return await _www(request, name)

    return handler


async def debug(request: web.Request) -> web.Response:
    return web.Response(text=debug_text(_state(request).stage) + "\n", content_type="text/plain")


def debug_text(stage: str) -> str:
    """Stage narration. Never the SID or the code."""

    lines = {
        "idle": "Idle. The strip is dark. The hunt has not started.",
        "phase1": "Phase one. The jar is spelling the network name, and trying to join it.",
        "phase1-dry": (
            "Phase one, dry. The jar is spelling the network name. "
            "It has not left its current network."
        ),
        "phase2": "Phase two. The jar is now spelling the code.",
        "victory": "Victory. The page is asking for the phrase. The strip is not spelling the code.",
        "leds": "LED self-test. The strip is not spelling a code.",
    }
    prose = lines.get(stage, "The jar is between stages.")
    label = stage if stage in lines else "unknown"
    return f"{prose}\nstage: {label}"


async def debrief_form(_request: web.Request) -> web.Response:
    body = (
        "<!DOCTYPE html><html><body>"
        '<form method="post" action="/debrief">'
        '<label>Code <input name="code" autocomplete="off"></label>'
        '<button type="submit">Enter</button>'
        "</form></body></html>"
    )
    return web.Response(text=body, content_type="text/html")


async def debrief_submit(request: web.Request) -> web.Response:
    state = _state(request)
    form = await request.post()
    phrase = form.get("phrase", "")
    if not isinstance(phrase, str):
        phrase = ""
    # A phrase with no LED cookie is just a wrong code. Do not confirm the second gate.
    if phrase and _may_offer_phrase(request, state):
        return _phrase_result(state, phrase.strip())
    given = form.get("code", "")
    if not isinstance(given, str):
        given = ""
    if not _same(given, state.attempt.code):
        return _taunt(TAUNT_CODE, status=200)
    response = web.Response(text=_stage3_page(), content_type="text/html")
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
        return _pages_error()
    return _serve_tree(request, requested)


async def scoreboard_route(request: web.Request) -> web.Response:
    path = _state(request).scoreboard
    try:
        entries = load_public(path)
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        entries = []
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


def _stage3_page(note: str = "") -> str:
    note_html = "<p>" + escape(note) + "</p>" if note else ""
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        "<title>After the code</title></head><body>"
        "<h1>After the code</h1>"
        "<p>Ask someone who was there.</p>"
        + note_html
        + '<form method="post" action="/debrief">'
        '<label>What did they say? <input name="phrase" autocomplete="off"></label> '
        '<button type="submit">Enter</button>'
        "</form></body></html>"
    )


def _phrase_result(state: AppState, given: str) -> web.Response:
    if phrase_matches(given, state.keeper_sha256):
        page = (
            '<!DOCTYPE html><html><head><meta charset="utf-8">'
            "<title>After the code</title></head><body>"
            "<h1>After the code</h1>"
            "<p>That is the one.</p>"
            "</body></html>"
        )
        return web.Response(text=page, content_type="text/html")
    return web.Response(text=_stage3_page(TAUNT_PHRASE), content_type="text/html")


def _may_offer_phrase(request: web.Request, state: AppState) -> bool:
    if state.stage == "victory":
        return True
    return _cookie_ok(request, state)


def _cookie_ok(request: web.Request, state: AppState) -> bool:
    return _same(request.cookies.get(STAGE3_COOKIE, ""), _stage3_token(state.attempt.code))


def _stage3_token(code: str) -> str:
    return hmac.new(code.encode("ascii"), b"starjar-stage3", "sha256").hexdigest()


def _same(given: str, expected: str) -> bool:
    if not expected or len(given) != len(expected):
        return False
    return hmac.compare_digest(given, expected)


def _pages_error() -> web.Response:
    text = "Valid pages:\n" + "\n".join(VALID_PAGES) + "\n"
    return web.Response(status=400, text=text, content_type="text/plain")


def _taunt(text: str, status: int) -> web.Response:
    return web.Response(status=status, text=text + "\n", content_type="text/plain")
