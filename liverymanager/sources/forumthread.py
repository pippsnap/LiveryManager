"""Livery links pulled out of a forum thread.

Threads like the ToLiss A330-900 livery topic on x-plane.org are the real
index for a lot of add-ons: one post per painter, each with a link to a file
host. The thread itself cannot be fetched — forums.x-plane.org answers 403 to
anything that is not a browser — so the browser that can already read it does
that half: the user saves the page (Ctrl+S) or drops it onto the panel, and
this module turns it into a list of links.

Nothing here talks to the network. It is a parser over HTML the user handed
us, which is why it works for a site the app cannot reach at all, and why it
works just as well for any other forum.

The links themselves are downloaded by ``download.py`` under its usual rules.
Some hosts (Mega above all) hand out files only to a browser that can run
their JavaScript; those are marked ``browser_only`` so the UI can offer to
open them rather than failing on a click.
"""

from __future__ import annotations

import html
import re
import time
import urllib.parse

from ..models import make_id
from . import Listing

name = "thread"
label = "Forum thread"
#: The app cannot reach these pages itself; the user supplies the HTML.
indexable = False

#: Hosts a livery link normally points at. Anything else is only taken when
#: the URL itself ends in an archive extension.
FILE_HOSTS = (
    "dropbox.com", "drive.google.com", "docs.google.com", "mediafire.com",
    "1drv.ms", "onedrive.live.com", "mega.nz", "mega.co.nz", "we.tl",
    "wetransfer.com", "github.com", "githubusercontent.com", "gofile.io",
    "pcloud.com", "box.com", "icedrive.net", "sync.com",
)

#: Hosts whose downloads only work in a real browser session.
BROWSER_ONLY_HOSTS = ("mega.nz", "mega.co.nz", "we.tl", "wetransfer.com", "gofile.io")

ARCHIVE_SUFFIXES = (".zip", ".rar", ".7z", ".tar", ".gz", ".tgz")

_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_HEADING = re.compile(r"<h1[^>]*>(.*?)</h1>", re.I | re.S)

_ANCHOR = re.compile(r'<a\b([^>]*)>(.*?)</a>', re.I | re.S)
_HREF = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.I)
_TAG = re.compile(r"<[^>]+>")

#: Boilerplate that is a link but never a livery.
_NOISE = re.compile(
    r"(quote|report|share|reply|edit|profile|member|signature|sign in|register"
    r"|terms|privacy|cookie|home|forums?|search|paint\s*kit|paintkit)",
    re.I,
)


def _clean(raw: str) -> str:
    return html.unescape(_TAG.sub(" ", raw)).strip()


def _is_download(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        return False
    host = (parts.hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in FILE_HOSTS):
        return True
    return parts.path.lower().endswith(ARCHIVE_SUFFIXES)


def is_browser_only(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in BROWSER_ONLY_HOSTS)


def _title_for(text: str, url: str) -> str:
    """Prefer the link's own words; fall back to the file name in the URL."""
    label_text = " ".join(text.split())
    if label_text and not label_text.lower().startswith(("http://", "https://")) and len(label_text) > 2:
        return label_text[:120]
    tail = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    tail = re.sub(r"\.(zip|rar|7z|tar|gz|tgz)$", "", tail, flags=re.I)
    return (re.sub(r"[._-]+", " ", tail).strip() or "Livery")[:120]


def thread_subject(page_html: str) -> str:
    """The thread's own title, which is where the aircraft is usually named.

    Link text in these threads is an airline and a registration - "Swiss
    HB-JHA" - and says nothing about the airframe. The heading above them
    ("ToLiss A330-900 Addon Liveries") is what identifies it, so it is what
    the matcher is given.
    """
    for pattern in (_HEADING, _TITLE):
        found = pattern.search(page_html)
        if found:
            subject = _clean(found.group(1))
            # Trim the site name forums habitually append.
            subject = re.split(r"\s+[-|]\s+(?:x-plane|forums?)\b", subject, flags=re.I)[0]
            if subject:
                return subject[:160]
    return ""


def parse_thread(page_html: str, page_url: str = "") -> list[Listing]:
    """Extract every plausible livery download from a saved forum page."""
    stamp = time.time()
    found: list[Listing] = []
    seen: set[str] = set()

    for attributes, inner in _ANCHOR.findall(page_html):
        href = _HREF.search(attributes)
        if not href:
            continue
        url = html.unescape(href.group(1)).strip()
        if page_url:
            url = urllib.parse.urljoin(page_url, url)
        if not _is_download(url) or url in seen:
            continue

        text = _clean(inner)
        # A file host link is kept even when its text is boilerplate, but a
        # bare .zip on some random host with "reply"-ish text is not a livery.
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        on_file_host = any(host == h or host.endswith("." + h) for h in FILE_HOSTS)
        if not on_file_host and _NOISE.search(text):
            continue

        seen.add(url)
        found.append(
            Listing(
                source=name,
                ref=make_id(url),
                title=_title_for(text, url),
                url=url,
                aircraft_tag="",
                indexed_at=stamp,
            )
        )
    return found


__all__ = ["BROWSER_ONLY_HOSTS", "FILE_HOSTS", "indexable", "is_browser_only", "label", "name", "parse_thread", "thread_subject"]
