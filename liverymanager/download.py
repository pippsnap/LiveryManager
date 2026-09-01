"""Fetching a livery archive from a URL.

Downloads land in a staging folder under the cache directory and never go near
the X-Plane install; installing them is ``actions.install_from_dir``, after
``archive.py`` has unpacked and checked them.

The rules here exist because the URL comes from outside the app:

* only ``http`` and ``https``, checked again after every redirect, so a pasted
  ``file://`` or ``ftp://`` link cannot make the app read a local path;
* only globally routable addresses, so a link cannot aim the downloader at the
  machine's own services or at something on the LAN;
* a hard byte cap enforced while streaming, because ``Content-Length`` is a
  claim by the server rather than a fact;
* the server never chooses a filename — the name it suggests is stripped to a
  bare, validated basename before it becomes a file.

Some hosts that livery threads link to serve an HTML page where a naive client
expects the file. ``_ADAPTERS`` rewrites those to their direct-download form.
Sites that deliberately gate downloads behind a browser check are not worked
around here; see ``sources`` for how those are handled instead.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .config import cache_dir

#: Identify the app honestly. A site that wants to block this can block it.
USER_AGENT = "LiveryManager/0.1 (X-Plane livery manager; +https://github.com/fabianwuethrich/LiveryManager)"

#: Refuse anything larger. The biggest 8K paint packs are a few hundred MB.
MAX_DOWNLOAD_BYTES = 2 * 1024**3

#: A livery archive that arrives as HTML is a login wall or an error page.
ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"}

CHUNK_SIZE = 256 * 1024
CONNECT_TIMEOUT = 30
MAX_REDIRECTS = 5


class DownloadError(Exception):
    """A refused or failed download, with a message meant for the user."""


@dataclass
class Download:
    """An archive sitting in staging, not yet unpacked."""

    path: Path
    filename: str
    size_bytes: int
    url: str
    content_type: str = ""

    def to_dict(self) -> dict:
        return {
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "url": self.url,
            "content_type": self.content_type,
        }


# --- naming ------------------------------------------------------------------

_UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(candidate: str, fallback: str = "download.zip") -> str:
    """Reduce a server-supplied name to something that cannot be a path.

    Everything before the last separator is thrown away rather than cleaned:
    the name only has to identify a file in a folder we just created.
    """
    name = candidate.replace("\\", "/").rsplit("/", 1)[-1]
    name = urllib.parse.unquote(name)
    name = _UNSAFE_FILENAME.sub("_", name).strip().strip(".")
    if not name or name in {".", ".."}:
        return fallback
    return name[:120]


def _filename_from_headers(headers, url: str) -> str:
    disposition = headers.get("Content-Disposition", "")
    match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition, re.I)
    if match:
        return safe_filename(match.group(1))
    path = urllib.parse.urlsplit(url).path
    if path and not path.endswith("/"):
        return safe_filename(path)
    return "download.zip"


def looks_like_archive(filename: str, content_type: str = "") -> bool:
    ctype = content_type.split(";")[0].strip().lower()
    # Checked before the extension: a login wall or an "are you human" page is
    # routinely served from a URL that still ends in .zip.
    if ctype in {"text/html", "application/xhtml+xml", "text/plain", "application/json"}:
        return False
    if Path(filename).suffix.lower() in ARCHIVE_EXTENSIONS:
        return True
    return ctype in {
        "application/zip",
        "application/x-zip-compressed",
        "application/x-rar-compressed",
        "application/vnd.rar",
        "application/x-7z-compressed",
        "application/octet-stream",
        "application/x-tar",
        "application/gzip",
    }


# --- what we are allowed to talk to -------------------------------------------


def _check_address(host: str) -> None:
    """Refuse anything that is not a public address.

    A URL reaches this app from the browser, so without this a crafted link
    could point the downloader at localhost or at a box on the same network.
    """
    if not host:
        raise DownloadError("That link has no host.")
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise DownloadError(f"Could not look up '{host}': {exc.strerror or exc}.") from exc

    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global or address.is_multicast:
            raise DownloadError(
                f"'{host}' resolves to {address}, which is not a public address. "
                "Only links to the open internet can be downloaded."
            )


def _check_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise DownloadError(f"Only http and https links can be downloaded, not '{parts.scheme or url}'.")
    _check_address(parts.hostname or "")
    return url


class _StrictRedirects(urllib.request.HTTPRedirectHandler):
    """Re-run the URL checks on every hop, not just the one the user pasted."""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(urllib.parse.urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_StrictRedirects())


def _open(url: str, referer: str = ""):
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    request = urllib.request.Request(_check_url(url), headers=headers)
    try:
        return _opener().open(request, timeout=CONNECT_TIMEOUT)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise DownloadError(
                f"{urllib.parse.urlsplit(url).netloc} refused the download ({exc.code}). "
                "That site needs a signed-in browser - use 'Open in browser' instead."
            ) from exc
        raise DownloadError(f"The server returned {exc.code} {exc.reason}.") from exc
    except urllib.error.URLError as exc:
        raise DownloadError(f"Could not reach the server: {exc.reason}.") from exc


# --- hosts that hide the file behind a page -----------------------------------


def _dropbox(url: str, parts) -> str | None:
    if "dropbox.com" not in parts.netloc:
        return None
    query = dict(urllib.parse.parse_qsl(parts.query))
    query["dl"] = "1"
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def _google_drive(url: str, parts) -> str | None:
    if "drive.google.com" not in parts.netloc:
        return None
    match = re.search(r"/file/d/([\w-]+)", parts.path) or re.search(
        r"[?&]id=([\w-]+)", parts.query
    )
    if not match:
        return None
    return (
        "https://drive.usercontent.google.com/download"
        f"?id={match.group(1)}&export=download&confirm=t"
    )


def _onedrive(url: str, parts) -> str | None:
    if "1drv.ms" not in parts.netloc and "onedrive.live.com" not in parts.netloc:
        return None
    query = dict(urllib.parse.parse_qsl(parts.query))
    query["download"] = "1"
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


#: URL rewrites only - each one turns a share page into its direct-file form.
_ADAPTERS = (_dropbox, _google_drive, _onedrive)

#: MediaFire needs the page read to find the link, so it is handled separately.
_MEDIAFIRE_LINK = re.compile(r'href="(https://download[^"]+\.mediafire\.com/[^"]+)"')


def direct_url(url: str) -> str:
    """Rewrite a known share link to the URL that actually serves the file."""
    parts = urllib.parse.urlsplit(url)
    for adapter in _ADAPTERS:
        rewritten = adapter(url, parts)
        if rewritten:
            return rewritten
    return url


def _resolve_mediafire(url: str) -> str:
    """MediaFire puts the real link in the page; read it rather than guess it."""
    with _open(url) as response:
        page = response.read(512 * 1024).decode("utf-8", "replace")
    match = _MEDIAFIRE_LINK.search(page)
    if not match:
        raise DownloadError(
            "MediaFire did not offer a direct link on that page - open it in your browser instead."
        )
    return match.group(1)


# --- the download itself ------------------------------------------------------


def staging_dir() -> Path:
    """Where archives wait between downloading and installing."""
    path = cache_dir() / "downloads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def fetch(
    url: str,
    destination: Path | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    progress=None,
) -> Download:
    """Download `url` into a fresh staging folder and return what landed.

    `progress` is called with (bytes_so_far, total_or_None) and is only there
    to drive the UI; it must not raise.
    """
    url = url.strip()
    if "mediafire.com" in urllib.parse.urlsplit(url).netloc:
        target = _resolve_mediafire(url)
    else:
        target = direct_url(url)

    # mkdtemp rather than a timestamp: two downloads started in the same
    # second must not land in the same folder.
    folder = destination or Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=staging_dir()))
    folder.mkdir(parents=True, exist_ok=True)

    with _open(target, referer=url) as response:
        headers = response.headers
        content_type = headers.get("Content-Type", "")
        filename = _filename_from_headers(headers, response.geturl())

        declared = headers.get("Content-Length")
        total = int(declared) if declared and declared.isdigit() else None
        if total is not None and total > max_bytes:
            raise DownloadError(
                f"That file is {total // 1024 // 1024} MB, over the {max_bytes // 1024 // 1024} MB limit."
            )

        path = folder / filename
        written = 0
        with path.open("wb") as handle:
            while True:
                chunk = response.read(CHUNK_SIZE)
                if not chunk:
                    break
                written += len(chunk)
                # Enforced here as well: Content-Length is only a claim.
                if written > max_bytes:
                    handle.close()
                    path.unlink(missing_ok=True)
                    raise DownloadError(
                        f"The download passed the {max_bytes // 1024 // 1024} MB limit and was stopped."
                    )
                handle.write(chunk)
                if progress is not None:
                    progress(written, total)

    if written == 0:
        path.unlink(missing_ok=True)
        raise DownloadError("The server sent an empty file.")

    if not looks_like_archive(filename, content_type):
        path.unlink(missing_ok=True)
        raise DownloadError(
            f"That link served '{content_type or 'something'}' rather than an archive. "
            "It is probably a download page - open it in your browser and drop the file in."
        )

    return Download(path=path, filename=filename, size_bytes=written, url=url, content_type=content_type)


__all__ = [
    "Download",
    "DownloadError",
    "MAX_DOWNLOAD_BYTES",
    "USER_AGENT",
    "direct_url",
    "fetch",
    "looks_like_archive",
    "safe_filename",
    "staging_dir",
]
