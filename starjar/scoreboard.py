"""Persistent scoreboard. Not attempt state, and not inside the jail."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from pathlib import Path

DEFAULT_SCOREBOARD = Path("/var/lib/starjar/scoreboard.json")
NAME_LIMIT = 24
MESSAGE_LIMIT = 160
# A phone in the room can sign as often as it likes. Cap the file.
BOARD_LIMIT = 200
_LOCK = threading.RLock()
_TAG = re.compile(r"<[^>]*>")


def save(path: Path, entries: list[dict]) -> None:
    public = [item for item in (_public(entry) for entry in entries) if item["initials"]]
    payload = json.dumps(public, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        # Main first. A crash before the backup write keeps the new file.
        # A torn main falls back to the previous backup.
        _atomic_write(path, payload)
        _atomic_write(_backup(path), payload)


def load_public(path: Path, secrets: tuple[str, ...] = ()) -> list[dict]:
    last_error: Exception | None = None
    for candidate in (path, _backup(path)):
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            last_error = exc
            continue
        if not isinstance(data, list):
            return []
        shown = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            item = _public(
                {
                    "initials": redact(entry.get("initials", ""), secrets),
                    "message": redact(entry.get("message", ""), secrets),
                    "time": entry.get("time"),
                }
            )
            if item["initials"]:
                shown.append(item)
        return shown
    if last_error is not None:
        raise last_error
    return []


def record(
    path: Path,
    initials: object,
    message: object,
    *,
    secrets: tuple[str, ...] = (),
    when: int | None = None,
    limit: int = BOARD_LIMIT,
) -> list[dict]:
    """Append one sanitized line. Empty name raises ValueError and does not write."""

    item = _public(
        {
            "initials": redact(initials, secrets),
            "message": redact(message, secrets),
            "time": int(time.time() if when is None else when),
        }
    )
    if not item["initials"]:
        raise ValueError("name")
    with _LOCK:
        try:
            entries = load_public(path, secrets)
        except (UnicodeError, json.JSONDecodeError):
            entries = []
        entries.append(item)
        if limit > 0:
            entries = entries[-limit:]
        save(path, entries)
        return entries


def redact(text: object, secrets: tuple[str, ...]) -> str:
    raw = text if isinstance(text, str) else ""
    for secret in secrets:
        if secret:
            raw = raw.replace(secret, "")
    return raw


def sanitize(text: object, limit: int) -> str:
    """Best effort. Not a promise that a later page will treat it as text."""

    if not isinstance(text, str) or limit < 1:
        return ""
    # A megabyte of combining marks is not a name.
    text = unicodedata.normalize("NFKC", text[:4000])
    text = _TAG.sub(" ", text)
    kept: list[str] = []
    for char in text:
        if char in "<>" or unicodedata.category(char).startswith("C"):
            kept.append(" ")
            continue
        kept.append(char)
    return " ".join("".join(kept).split())[:limit]


def _backup(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def _atomic_write(path: Path, payload: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    data = payload.encode("utf-8")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _public(entry: dict) -> dict:
    return {
        "initials": sanitize(entry.get("initials", ""), NAME_LIMIT),
        "message": sanitize(entry.get("message", ""), MESSAGE_LIMIT),
        "time": entry.get("time"),
    }
