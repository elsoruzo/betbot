from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar


class FeedError(Exception):
    pass


@dataclass
class Feed:
    name: str
    kind: str
    note: str
    configured: bool = True

    # Book names this feed is responsible for (used to persist unstable flags).
    BOOKS: ClassVar[tuple] = ()

    def fetch(self, cfg) -> list:
        raise FeedError(f"{self.name}: no automatic feed, add odds manually")

    def payload(self) -> dict:
        return {"name": self.name, "kind": self.kind, "configured": self.configured,
                "note": self.note}
