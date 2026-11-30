import json
import os
from pathlib import Path

import pytest

from tests.conftest import writable_run_dir
from starjar.scoreboard import (
    DEFAULT_SCOREBOARD,
    load_public,
    record,
    sanitize,
    save,
)
from starjar.secrets import AttemptPathError, reset_attempt


def test_default_path_is_outside_run_and_the_jail():
    assert DEFAULT_SCOREBOARD == Path("/var/lib/starjar/scoreboard.json")
    assert Path("/run") not in DEFAULT_SCOREBOARD.parents
    assert "challenge_tree" not in DEFAULT_SCOREBOARD.parts


def test_atomic_write_backup_and_reset_does_not_delete_it(tmp_path: Path):
    board = tmp_path / "scoreboard.json"
    save(board, [{"initials": "AL", "time": 12, "sid": "NOPE"}])
    assert not (board.parent / (board.name + ".tmp")).exists()
    stored = json.loads(board.read_text(encoding="utf-8"))
    assert stored == [{"initials": "AL", "message": "", "time": 12}]
    assert "sid" not in board.read_text(encoding="utf-8")
    backup = Path(str(board) + ".bak")
    assert backup.read_text(encoding="utf-8") == board.read_text(encoding="utf-8")
    assert load_public(board) == stored

    attempt = writable_run_dir() / f"starjar-board-{os.getpid()}"
    attempt.mkdir(mode=0o700)
    (attempt / "sid").write_text("AB12CD34\n", encoding="ascii")
    reset_attempt(attempt)
    assert board.exists()
    assert backup.exists()
    with pytest.raises(AttemptPathError):
        reset_attempt(board)


def test_torn_main_file_falls_back_to_the_backup(tmp_path: Path):
    board = tmp_path / "scoreboard.json"
    save(board, [{"initials": "AL", "time": 12}])
    board.write_text("{", encoding="utf-8")
    assert load_public(board) == [{"initials": "AL", "message": "", "time": 12}]
    board.unlink()
    assert load_public(board) == [{"initials": "AL", "message": "", "time": 12}]


def test_record_sanitizes_and_keeps_the_newest(tmp_path: Path):
    board = tmp_path / "scoreboard.json"
    assert sanitize("  <b>Al</b>\x00\nM  ", 24) == "Al M"
    assert sanitize("a" * 40, 24) == "a" * 24
    assert sanitize("hi\u202e there", 24) == "hi there"
    with pytest.raises(ValueError):
        record(board, "   ", "nope", when=1)
    assert not board.exists()
    record(board, "AL", "left a note", secrets=("Q7K2",), when=4)
    record(board, "Q7K2 Be\x00a", "<script>alert(1)</script> Q7K2", secrets=("Q7K2",), when=5, limit=1)
    stored = load_public(board)
    assert stored == [{"initials": "Be a", "message": "alert(1)", "time": 5}]
    assert "Q7K2" not in board.read_text(encoding="utf-8")
    assert "<script>" not in board.read_text(encoding="utf-8")
