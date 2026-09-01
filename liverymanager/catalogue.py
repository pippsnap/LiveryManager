"""The local index of liveries available to download.

Metadata only — titles, authors, sizes and the link back to the page. No files
are mirrored: the packs belong to the people who painted them, and a listing is
a pointer to where they published it.

The index is a JSON file written atomically, the same way the config is. It is
small (a few hundred bytes per listing), it survives restarts, and it is what
makes searching feel instant: the sources are crawled occasionally in the
background, and every search after that is local.

A refresh is incremental. Sources are asked for the newest listings first and
stop as soon as they reach a ref already in the index, so the usual cost of
"what's new?" is one HTTP request.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .config import data_dir
from .models import Library
from .sources import Listing, xplaneto
from .staging import rank_aircraft

#: Every source the app can index itself. Browser-only sites are not here.
SOURCES = (xplaneto,)


def catalogue_path() -> Path:
    return data_dir() / "catalogue.json"


class Catalogue:
    """Listings gathered from the sources, kept on disk between runs."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or catalogue_path()
        self.listings: dict[str, Listing] = {}
        self.refreshed_at: float = 0.0
        #: When the user last looked, so "new" means new to them.
        self.seen_at: float = 0.0
        self.load()

    # --- storage -------------------------------------------------------------

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.refreshed_at = raw.get("refreshed_at", 0.0)
        self.seen_at = raw.get("seen_at", 0.0)
        for item in raw.get("listings", []):
            try:
                listing = Listing.from_dict(item)
            except TypeError:
                continue
            self.listings[listing.id] = listing

    def save(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "refreshed_at": self.refreshed_at,
            "seen_at": self.seen_at,
            "listings": [lst.to_dict() for lst in self.listings.values()],
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        return self.path

    # --- filling it ----------------------------------------------------------

    def known_refs(self, source_name: str) -> set[str]:
        return {lst.ref for lst in self.listings.values() if lst.source == source_name}

    def refresh(self, limit: int = 200, full: bool = False, progress=None) -> list[Listing]:
        """Pull the newest listings from every indexable source.

        Returns only what was not already indexed, so the caller can show
        "12 new" rather than the whole catalogue again.
        """
        added: list[Listing] = []
        for source in SOURCES:
            if not source.indexable:
                continue
            seen = set() if full else self.known_refs(source.name)
            for listing in source.pages(limit=limit, seen=seen, progress=progress):
                if listing.id not in self.listings:
                    added.append(listing)
                self.listings[listing.id] = listing
        self.refreshed_at = time.time()
        self.save()
        return added

    # --- reading it ----------------------------------------------------------

    def all(self) -> list[Listing]:
        return sorted(self.listings.values(), key=lambda lst: lst.indexed_at, reverse=True)

    def new_listings(self) -> list[Listing]:
        """Listings indexed since the user last looked."""
        return [lst for lst in self.all() if lst.indexed_at > self.seen_at]

    def mark_seen(self) -> None:
        self.seen_at = time.time()
        self.save()

    def search(
        self,
        query: str = "",
        library: Library | None = None,
        owned_only: bool = False,
        limit: int = 100,
    ) -> list[Listing]:
        """Find listings, optionally only for aircraft the user actually owns.

        Matching against the library is the point of the whole feature: a
        catalogue of 40,000 paints for aircraft you do not have is noise.
        """
        needle = query.strip().lower()
        results: list[Listing] = []
        for listing in self.all():
            if needle and needle not in listing.search_text().lower():
                continue
            if library is not None:
                # The site's own aircraft tag is the strongest signal there is,
                # so it leads; the title only fills in when the tag is generic.
                hint = listing.aircraft_tag if listing.aircraft_tag else listing.title
                listing.matches = rank_aircraft(f"{hint} {listing.title}", library, limit=3)
                if owned_only and not listing.matches:
                    continue
            results.append(listing)
            if len(results) >= limit:
                break
        return results

    def stats(self) -> dict:
        return {
            "listings": len(self.listings),
            "sources": [s.label for s in SOURCES],
            "refreshed_at": self.refreshed_at,
            "new": len(self.new_listings()),
        }


__all__ = ["Catalogue", "SOURCES", "catalogue_path"]
