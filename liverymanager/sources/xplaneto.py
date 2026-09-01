"""x-plane.to — the source the app can index itself.

Its listing pages are plain server-rendered HTML and reachable without a
browser check, and each card already carries the thing that makes matching
work: the aircraft the pack is for.

What this deliberately does not do:

* it does not touch ``/download/`` or ``/ajax/``, which the site's robots.txt
  closes to automated clients — the download button on a listing goes through
  the user's browser, and only files the user then points the app at are
  fetched;
* it does not hammer the site: one page at a time, a pause between them, and
  an incremental refresh that stops as soon as it reaches a listing already in
  the local index.

Parsing someone's markup is inherently brittle. Every field except the link is
optional, so a redesign degrades the catalogue instead of breaking the app.
"""

from __future__ import annotations

import html
import re
import time
import urllib.parse

from ..download import DownloadError, _open
from . import Listing

name = "xplaneto"
label = "X-Plane.to"
indexable = True

BASE = "https://x-plane.to"
LISTING_URL = BASE + "/liveries"

#: Seconds between page requests. The catalogue is never urgent.
CRAWL_DELAY = 1.5
#: Cards per page, as the site paginates today. Only used to spot the last page.
PAGE_SIZE = 17
MAX_PAGES = 200

#: Each card opens with this container. Splitting on it is more robust than
#: trying to balance <div> tags with a regular expression.
_CARD_SPLIT = re.compile(r'<div class="bg-white rounded-lg shadow-sm overflow-hidden')

_FILE_LINK = re.compile(r'href="(/file/(\d+)/([^"]*))"')
_THUMB = re.compile(r'src="(https://cdn\.x-plane\.to/images/[^"]+)"')
_TAG = re.compile(r'fa-paint-brush[^>]*></i>\s*([^<]+?)\s*</span>')
_TITLE = re.compile(r'<h3[^>]*>\s*<a[^>]*>\s*(.*?)\s*</a>', re.S)
_DESCRIPTION = re.compile(r'<p class="text-gray-600 text-sm text-justify">\s*(.*?)\s*</p>', re.S)
_AUTHOR = re.compile(r'<span>by\s+([^<]+?)\s*</span>')
_VERSION_SIZE = re.compile(r'<span>\s*([^<•]*?)\s*•\s*([\d.]+\s*[KMG]B)\s*</span>')
_DOWNLOADS = re.compile(r'<span class="text-gray-600 text-sm">\s*([\d,]+)\s*</span>')


def _text(raw: str) -> str:
    """Strip tags and unescape - card fields carry the odd <i> or &amp;."""
    return html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()


def parse_listings(page_html: str) -> list[Listing]:
    """Pull every card out of one listing page."""
    stamp = time.time()
    found: list[Listing] = []
    seen_refs: set[str] = set()

    for chunk in _CARD_SPLIT.split(page_html)[1:]:
        link = _FILE_LINK.search(chunk)
        if not link:
            continue
        ref = link.group(2)
        if ref in seen_refs:
            continue
        seen_refs.add(ref)

        title = _TITLE.search(chunk)
        version_size = _VERSION_SIZE.search(chunk)
        author = _AUTHOR.search(chunk)
        tag = _TAG.search(chunk)
        thumb = _THUMB.search(chunk)
        description = _DESCRIPTION.search(chunk)
        downloads = _DOWNLOADS.search(chunk)

        found.append(
            Listing(
                source=name,
                ref=ref,
                title=_text(title.group(1)) if title else link.group(3).replace("-", " "),
                url=urllib.parse.urljoin(BASE, link.group(1)),
                aircraft_tag=_text(tag.group(1)) if tag else "",
                author=_text(author.group(1)) if author else "",
                version=_text(version_size.group(1)).rstrip(".") if version_size else "",
                size_human=version_size.group(2) if version_size else "",
                downloads=int(downloads.group(1).replace(",", "")) if downloads else 0,
                thumbnail=thumb.group(1) if thumb else "",
                description=_text(description.group(1)) if description else "",
                indexed_at=stamp,
            )
        )
    return found


def fetch_page(page: int = 1) -> list[Listing]:
    """One page of listings, newest first."""
    url = LISTING_URL if page <= 1 else f"{LISTING_URL}?page={page}"
    with _open(url) as response:
        body = response.read(4 * 1024 * 1024).decode("utf-8", "replace")
    return parse_listings(body)


def pages(limit: int = 200, seen: set[str] | None = None, progress=None) -> list[Listing]:
    """Walk listing pages until `limit` listings, a known ref, or the end.

    Passing the refs already in the local index makes a refresh cheap: the
    newest page normally contains one and the walk stops after a single
    request.
    """
    seen = seen or set()
    collected: list[Listing] = []

    for page in range(1, MAX_PAGES + 1):
        if page > 1:
            time.sleep(CRAWL_DELAY)
        try:
            batch = fetch_page(page)
        except DownloadError:
            # A refresh that fails halfway still leaves the catalogue usable.
            break
        if not batch:
            break

        for listing in batch:
            if listing.ref in seen:
                return collected
            collected.append(listing)
            if len(collected) >= limit:
                return collected

        if progress is not None:
            progress(page, len(collected))
        if len(batch) < PAGE_SIZE:
            break
    return collected


__all__ = ["fetch_page", "indexable", "label", "name", "pages", "parse_listings"]
