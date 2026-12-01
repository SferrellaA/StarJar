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
    # Set when this boot's code was accepted. Not a cookie, so a phone can lose that and still finish.
    code_accepted: bool = False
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
    app.router.add_post("/scoreboard", scoreboard_submit)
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
    return await _www(request, "index.html")


def www_file(name: str):
    async def handler(request: web.Request) -> web.StreamResponse:
        return await _www(request, name)

    return handler


async def debug(request: web.Request) -> web.Response:
    state = _state(request)
    flash = flash_name(state.strip_cue, time.monotonic())
    return web.Response(text=_debug_page(state.stage, flash), content_type="text/html")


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
    if _may_offer_phrase(request, state):
        return web.Response(text=_phrase_page(state.secret_path), content_type="text/html")
    return web.Response(text=_code_page(state.secret_path), content_type="text/html")


async def debrief_submit(request: web.Request) -> web.Response:
    state = _state(request)
    form = await request.post()
    phrase = _text(form.get("phrase")).strip()
    # A phrase before the code is accepted is just a wrong code. Do not confirm the second gate.
    # An empty phrase field is still that form, not a code guess.
    posted_phrase = "phrase" in form and "code" not in form
    if (phrase or posted_phrase) and _may_offer_phrase(request, state):
        return _phrase_result(request, state, phrase)
    given = _text(form.get("code")).strip()
    if not _same(given, state.attempt.code):
        _fail(state)
        return web.Response(text=_notice(TAUNT_CODE), content_type="text/html")
    _mark_code_accepted(state)
    # The code opens the phrase. The strip stays blue and yellow until that matches.
    if state.stage != "victory":
        _advance(state, "phase3")
    response = web.Response(text=_phrase_page(state.secret_path), content_type="text/html")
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
        return web.Response(text=_board_page(request, entries), content_type="text/html")
    return web.json_response(entries)


async def scoreboard_submit(request: web.Request) -> web.Response:
    state = _state(request)
    # The boxes are not on the page unless this boot is already in victory.
    if state.stage != "victory":
        raise web.HTTPMethodNotAllowed(method="POST", allowed_methods={"GET"})
    if _already_signed(state):
        raise web.HTTPSeeOther("/scoreboard")
    form = await request.post()
    return _sign_or_ask(request, state, _text(form.get("initials")), _text(form.get("message")))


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


# Same look as the landing page. Brython writes the style element. No stylesheet file.
LOOK = """
html { min-height: 100%; background-color: #e5f4f8; background-image: linear-gradient(148deg, #fbfdfe 0%, #e5f4f8 46%, #c7e6f1 100%); background-attachment: fixed; }
body { margin: 2rem auto; max-width: 40rem; line-height: 1.45; font-family: Georgia, serif; color: #222; background: transparent; padding: 0 1rem 2rem; }
h1 { font-family: Impact, sans-serif; letter-spacing: 0.03em; }
h2 { font-family: Georgia, serif; font-weight: 700; }
aside { font-family: sans-serif; font-weight: 700; }
li { margin: 0.4rem 0; }
form { margin: 1.2rem 0 1.6rem; }
label { display: block; margin: 0.75rem 0; font-family: sans-serif; font-weight: 700; }
input { display: block; width: 100%; max-width: 28rem; box-sizing: border-box; margin-top: 0.35rem; font: 1rem Georgia, serif; padding: 0.45rem 0.55rem; border: 1px solid #bbb; background: #fff; }
button { font-family: sans-serif; font-weight: 700; margin-top: 0.4rem; padding: 0.45rem 0.9rem; border: 1px solid #222; background: #fff; }
.scrollmenu { display: flex; gap: 1rem; overflow-x: auto; align-items: flex-start; }
figure { margin: 0; flex: 0 0 auto; text-align: center; }
figcaption { color: #c40000; font-family: sans-serif; font-weight: 700; font-size: 0.9rem; max-width: 28rem; white-space: normal; }
svg, img { background: #fff; border: 1px solid #bbb; }
""".strip()


def _py(value: object) -> str:
    """A Python literal that cannot close the surrounding script tag."""

    dumped = json.dumps(value, ensure_ascii=False)
    return dumped.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def _page(title: str, script: str) -> str:
    program = (
        "from browser import document\n"
        "from browser.html import *\n"
        "\n"
        "document.select_one('head') <= STYLE('''"
        + LOOK
        + "''')\n"
        + script
    )
    return (
        "<!DOCTYPE html>\n<html>\n<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{title}</title>\n"
        '<script src="/brython.js"></script>\n'
        '<script src="/brython_stdlib.js"></script>\n'
        "</head>\n"
        '<body onload="brython()">\n'
        '<script type="text/python">\n'
        f"{program}\n"
        "</script>\n</body>\n</html>\n"
    )


def _debug_page(stage: str, flash: str) -> str:
    script = (
        'document.select_one("head") <= TITLE("Jar")\n'
        "header = HEADER()\n"
        'header <= H1("Jar")\n'
        "document <= header\n"
        f"for line in {_py(debug_text(stage, flash))}.splitlines():\n"
        "    if line:\n"
        "        document <= P(line)\n"
    )
    return _page("Jar", script)


def _code_page(path: str) -> str:
    script = (
        'document.select_one("head") <= TITLE("Enter")\n'
        "header = HEADER()\n"
        'header <= H1("Enter")\n'
        "document <= header\n"
        f'form = FORM(method="post", action={_py(path)})\n'
        'form <= LABEL("Code ") <= INPUT(name="code", autocomplete="off")\n'
        'form <= BUTTON("Enter", type="submit")\n'
        "document <= form\n"
    )
    return _page("Enter", script)


def _notice(text: str) -> str:
    script = (
        'document.select_one("head") <= TITLE("Jar")\n'
        "header = HEADER()\n"
        'header <= H1("Jar")\n'
        "document <= header\n"
        f"document <= P({_py(text)})\n"
    )
    return _page("Jar", script)


def _rows(entries: list[dict]) -> list[list[str]]:
    rows = []
    for entry in entries:
        name = str(entry.get("initials") or "")
        message = str(entry.get("message") or "")
        if name:
            rows.append([name, message])
    return rows


def _listing_script(rows: list[list[str]]) -> str:
    return (
        "listing = UL()\n"
        "document <= listing\n"
        f"rows = {_py(rows)}\n"
        "if not rows:\n"
        '    listing <= LI("No one has signed yet.")\n'
        "else:\n"
        "    for name, message in rows:\n"
        '        listing <= LI(name + " \u2014 " + message if message else name)\n'
    )


def _phrase_page(path: str, note: str = "") -> str:
    note_line = f"document <= P({_py(note)})\n" if note else ""
    script = (
        'document.select_one("head") <= TITLE("After the code")\n'
        "header = HEADER()\n"
        'header <= H1("After the code")\n'
        "document <= header\n"
        'document <= P("Ask someone who was there.")\n'
        + note_line
        + f'form = FORM(method="post", action={_py(path)})\n'
        + 'form <= LABEL("What did they say? ") <= INPUT(name="phrase", autocomplete="off")\n'
        + 'form <= BUTTON("Enter", type="submit")\n'
        + "document <= form\n"
    )
    return _page("After the code", script)


def _board_page(request: web.Request, entries: list[dict], note: str = "") -> str:
    note_line = f"document <= P({_py(note)})\n" if note else ""
    form = ""
    if _may_sign(request):
        form = (
            'form = FORM(method="post", action="/scoreboard")\n'
            'form <= LABEL("Name or initials ") <= INPUT(name="initials", maxlength="24", autocomplete="off")\n'
            'form <= LABEL("Message ") <= INPUT(name="message", maxlength="160", autocomplete="off")\n'
            'form <= BUTTON("Sign", type="submit")\n'
            "document <= form\n"
        )
    script = (
        'document.select_one("head") <= TITLE("Challengers")\n'
        "header = HEADER()\n"
        'header <= H1("Challengers")\n'
        "document <= header\n"
        + note_line
        + form
        + _listing_script(_rows(entries))
    )
    return _page("Challengers", script)


def _phrase_result(request: web.Request, state: AppState, given: str) -> web.Response:
    if not phrase_matches(given, state.keeper_sha256):
        _fail(state)
        return web.Response(text=_phrase_page(state.secret_path, TAUNT_PHRASE), content_type="text/html")
    _advance(state, "victory")
    raise web.HTTPSeeOther("/scoreboard")


def _sign_or_ask(request: web.Request, state: AppState, initials: str, message: str) -> web.Response:
    if _already_signed(state):
        raise web.HTTPSeeOther("/scoreboard")
    if not initials.strip():
        return _ask_for_name(request, "Write a name or initials.")
    with _SIGN_LOCK:
        if _already_signed(state):
            raise web.HTTPSeeOther("/scoreboard")
        try:
            record(state.scoreboard, initials, message, secrets=_secrets(state))
        except ValueError:
            return _ask_for_name(request, "Write a name or initials.")
        except OSError:
            return _ask_for_name(request, "The jar could not keep that.")
        _mark_signed(state)
    raise web.HTTPSeeOther("/scoreboard")


def _ask_for_name(request: web.Request, note: str) -> web.Response:
    return web.Response(text=_board_page(request, _board(request), note), content_type="text/html")


def _already_signed(state: AppState) -> bool:
    if state.signed:
        return True
    path = _attempt_file(state, "signed")
    return path is not None and path.is_file()


def _mark_signed(state: AppState) -> None:
    state.signed = True
    _mark_file(state, "signed")


def _code_accepted(state: AppState) -> bool:
    if state.code_accepted:
        return True
    path = _attempt_file(state, "code_ok")
    if path is not None and path.is_file():
        state.code_accepted = True
        return True
    return False


def _mark_code_accepted(state: AppState) -> None:
    state.code_accepted = True
    _mark_file(state, "code_ok")


def _attempt_file(state: AppState, name: str) -> Path | None:
    if state.attempt_dir is None:
        return None
    path = state.attempt_dir / name
    if path.is_symlink():
        return None
    return path


def _mark_file(state: AppState, name: str) -> None:
    path = _attempt_file(state, name)
    if path is None:
        return
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return
    os.close(fd)


def _board(request: web.Request) -> list[dict]:
    state = _state(request)
    try:
        return load_public(state.scoreboard, _secrets(state))
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []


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


def _may_sign(request: web.Request) -> bool:
    state = _state(request)
    return state.stage == "victory" and not _already_signed(state)


def _may_offer_phrase(request: web.Request, state: AppState) -> bool:
    if state.stage == "victory" or _code_accepted(state):
        return True
    # A browser that kept the cookie can finish after this process forgot the flag.
    return _cookie_ok(request, state, STAGE3_COOKIE, _stage3_token(state.attempt.code))


def _cookie_ok(request: web.Request, state: AppState, name: str, expected: str) -> bool:
    return _same(request.cookies.get(name, ""), expected)


def _stage3_token(code: str) -> str:
    return hmac.new(code.encode("ascii"), b"starjar-stage3", "sha256").hexdigest()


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
