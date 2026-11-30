import hashlib
from pathlib import Path

from starjar.keeper import KEEPER_SHA256, phrase_matches


def test_keeper_digest_is_compared_and_not_reversible():
    assert KEEPER_SHA256 == "a9a55e166041d783cc64b2629e2a53e0e53a80d169b47d3626cba041992b25cb"
    assert phrase_matches("nope") is False
    fixture = "told-by-the-keeper"
    digest = hashlib.sha256(fixture.encode("utf-8")).hexdigest()
    assert phrase_matches(fixture, digest) is True
    assert phrase_matches(fixture + " ", digest) is False
    assert phrase_matches("NOPE", digest) is False


def test_keeper_phrase_is_not_in_the_repo():
    """The stored form is a digest, so the phrase itself is not committed."""

    forbidden = KEEPER_SHA256
    root = Path(".")
    skip = {".git", ".venv", "__pycache__", ".pytest_cache"}
    for path in root.rglob("*"):
        if not path.is_file() or skip.intersection(path.parts):
            continue
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".js"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for line in text.splitlines():
            tokens = [line.strip(), *line.split()]
            for token in tokens:
                token = token.strip("'\"`")
                digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
                assert digest != forbidden
