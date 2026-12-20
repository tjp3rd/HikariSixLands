"""Hash-only private-term matching for clean-room doc and data sweeps.

Private project, lore, character, and bot names are stored ONLY as SHA-256 hex
digests of their lowercase form, so no plain or split private name lives in tests/.
Matching hashes every lowercase substring window, which preserves substring semantics.
"""

from __future__ import annotations

import hashlib

PRIVATE_TERM_HASHES = frozenset({
    "d5e70eb9b007396d7c29bc1244a57b6c8c2fbe8959986d59cc3af33278c699fd",
    "720e8c5da0dafa670f09d4be23ec8484491a6a7763103079a4d2e98500dfef84",
    "292a7cdef3731a2f1b15ff81035ecd995eabe4d8e6a8d88eaa96bc4bb613249a",
    "9f94fe8ec99e848fe7349d72257f8226a771de3655aaff0e18e075bdc367d1b6",
    "837f63a468c9eebe9c439a7233d795f6b8f7b0f0f9afcda43900b45f8349503d",
    "d55b828a8770c69e1980fbeba9c74677fe96a6df5e8c51cb1a8eb1f494f634f3",
    "337fdd5f2e6755baba8f77889f6628823fa8ed7e78365ed7fd81b646fd5fd7c0",
    "cd48778622e132e80108f63cb552570306f292c9ddaccc43bc72b872adf37cf6",
    "bf5b1a77289a1fcacf2eb34c8c1ae7a0b6243b7c58437d175ff8ca1921e1021a",
    "57f62077f2be1597bc218171dfd22f1ae5cef287735b393a6615d670d8c8376a",})

_MAX_WINDOW = 24


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def private_term_hit_count(text: str, hashes: frozenset[str] = PRIVATE_TERM_HASHES) -> int:
    """Count lowercase substring windows of text whose SHA-256 is a private-term hash."""
    low = text.lower()
    n = len(low)
    count = 0
    for i in range(n):
        for j in range(i + 3, min(n, i + _MAX_WINDOW) + 1):
            if _digest(low[i:j]) in hashes:
                count += 1
    return count


def contains_private_term(text: str) -> bool:
    return private_term_hit_count(text) > 0
