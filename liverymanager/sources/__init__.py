"""Places to find liveries.

A source knows how to list what a site offers. It does not know anything about
the X-Plane folder: it returns ``Listing`` objects, and everything downstream —
matching them to aircraft, downloading, installing — is source-agnostic.

Two kinds of source exist, and the difference is deliberate:

* **indexable** — the listings can be read by this app, so browsing happens
  inside the UI. ``xplaneto`` is one.
* **browser-only** — the site gates access behind a check only a real browser
  passes. Those are not worked around; the app links out and picks the file up
  afterwards. x-plane.org is the one that matters, and the reason is recorded
  in docs/DOWNLOADING.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from ..models import make_id


@dataclass
class Listing:
    """One downloadable pack, as advertised by a source."""

    source: str
    ref: str
    title: str
    url: str
    #: What the site says the pack is for, e.g. "FlyJSim Q4XP". Free text.
    aircraft_tag: str = ""
    author: str = ""
    version: str = ""
    size_human: str = ""
    downloads: int = 0
    thumbnail: str = ""
    description: str = ""
    published: str = ""
    indexed_at: float = 0.0
    #: Filled in against the user's own library, not by the source.
    matches: list[dict] = field(default_factory=list)

    @property
    def id(self) -> str:
        return make_id(self.source, self.ref)

    def search_text(self) -> str:
        return " ".join([self.title, self.aircraft_tag, self.description, self.author])

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "ref": self.ref,
            "title": self.title,
            "url": self.url,
            "aircraft_tag": self.aircraft_tag,
            "author": self.author,
            "version": self.version,
            "size_human": self.size_human,
            "downloads": self.downloads,
            "thumbnail": self.thumbnail,
            "description": self.description,
            "published": self.published,
            "indexed_at": self.indexed_at,
            "matches": self.matches,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Listing":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


class Source(Protocol):
    """What every source has to provide."""

    name: str
    label: str
    #: False when the site can only be reached by the user's own browser.
    indexable: bool

    def pages(self, limit: int, seen: set[str] | None = None) -> list[Listing]:
        """Newest listings first, stopping at `limit` or at a known ref."""


__all__ = ["Listing", "Source"]
