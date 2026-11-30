"""The phrase a person tells the player. Only the digest is stored. It is not reversible."""

from __future__ import annotations

import hashlib
import hmac

# SHA-256 of the phrase. Not the phrase. Guessing the input is an accepted path.
KEEPER_SHA256 = "a9a55e166041d783cc64b2629e2a53e0e53a80d169b47d3626cba041992b25cb"


def phrase_matches(given: str, digest: str = KEEPER_SHA256) -> bool:
    hashed = hashlib.sha256(given.encode("utf-8")).hexdigest()
    if len(hashed) != len(digest):
        return False
    return hmac.compare_digest(hashed, digest)
