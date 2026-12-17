from __future__ import annotations


def is_unstable_error(err: str) -> bool:
    m = (err or "").lower()
    return any(s in m for s in [
        "timeout",
        "timed out",
        "401",
        "403",
        "captcha",
        "anti-bot",
        "servicepipe",
        "empty response",
        "parse",
        "handshake",
        "handshake operation timed out",
    ])


def weight_for_book(book_status: dict | None, book: str, unstable_weight: float = 0.5) -> float:
    if not book_status:
        return 1.0
    st = book_status.get(book)
    if not st:
        return 1.0
    if st.get("unstable"):
        return float(unstable_weight)
    return 1.0
