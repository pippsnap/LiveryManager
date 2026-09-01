"""Watching the Downloads folder for liveries.

This is how a livery gets installed. The browser does the part only a browser
can do — pass a site's checks, use the session that is already signed in — and
the moment the archive lands on disk the app picks it up, unpacks it, works out
which aircraft it is for and puts it there.

It is deliberately narrow about what it will touch:

* only files created after the app started, so an existing folder full of
  other things is never scanned or indexed;
* only archive extensions, so documents, images and everything else in there
  are not read, listed, or reported anywhere;
* only files that have stopped growing, so a part-downloaded archive is left
  alone until the browser has finished writing it.

Polling rather than inotify: it is a handful of ``stat`` calls every few
seconds on one directory, it behaves the same on every platform, and it needs
nothing outside the standard library.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

#: Extensions that can hold a livery. Anything else is ignored outright.
ARCHIVE_SUFFIXES = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".tbz", ".xz"}

#: A file must be this old and unchanged before it is considered complete.
SETTLE_SECONDS = 2.0
POLL_SECONDS = 3.0

#: Ignore anything the browser is still writing under a temporary name.
PARTIAL_SUFFIXES = (".crdownload", ".part", ".partial", ".download", ".tmp", ".opdownload")


def _is_archive(path: Path) -> bool:
    """Whether a name is one the app will even look inside."""
    if path.name.lower().endswith(PARTIAL_SUFFIXES):
        return False
    return path.suffix.lower() in ARCHIVE_SUFFIXES


def settled_archives(folder: Path) -> list[Path]:
    """Every finished archive sitting in a folder right now, newest first.

    The watcher only ever reports files that arrive while the app is running,
    so anything downloaded beforehand is invisible to it. This is how those
    are found, and it runs only when the user asks for it outright.
    """
    cutoff = time.time() - SETTLE_SECONDS
    found: list[tuple[float, Path]] = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not _is_archive(entry):
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        # A file still being written is left for the next sweep.
        if not entry.is_file() or stat.st_size == 0 or stat.st_mtime > cutoff:
            continue
        found.append((stat.st_mtime, entry))
    return [path for _, path in sorted(found, reverse=True)]


def default_downloads_dir() -> Path | None:
    """Where the browser most likely puts things, per platform."""
    if sys.platform == "win32":
        candidates = [Path(os.environ.get("USERPROFILE", "~")).expanduser() / "Downloads"]
    else:
        candidates = []
        # Honour the XDG user-dirs config before guessing, so a localised or
        # relocated Downloads folder is found rather than a missing English one.
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "user-dirs.dirs"
        try:
            for line in config.read_text(encoding="utf-8").splitlines():
                if line.startswith("XDG_DOWNLOAD_DIR="):
                    raw = line.split("=", 1)[1].strip().strip('"')
                    candidates.append(Path(raw.replace("$HOME", str(Path.home()))))
        except OSError:
            pass
        candidates += [Path.home() / "Downloads", Path.home() / "Downloads".lower()]

    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


@dataclass
class Seen:
    """A file the watcher is waiting to settle."""

    size: int
    first_seen: float
    last_change: float


class DownloadWatcher:
    """Polls one folder and hands finished archives to a callback."""

    def __init__(
        self,
        folder: Path,
        on_archive,
        since: float | None = None,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self.folder = Path(folder)
        self.on_archive = on_archive
        #: Only files touched after this are candidates. Defaults to "now", so
        #: starting the app never sweeps up what was already there.
        self.since = time.time() if since is None else since
        self.poll_seconds = poll_seconds
        self._pending: dict[Path, Seen] = {}
        self._handled: set[Path] = set()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.errors: list[str] = []

    # --- the check itself ----------------------------------------------------

    def _candidates(self) -> list[Path]:
        try:
            entries = list(self.folder.iterdir())
        except OSError as exc:
            self.errors.append(str(exc))
            return []

        found = []
        for entry in entries:
            if not _is_archive(entry) or entry in self._handled:
                continue
            try:
                stat = entry.stat()
            except OSError:
                continue
            if not entry.is_file() or stat.st_mtime < self.since:
                continue
            found.append(entry)
        return found

    def poll(self) -> list[Path]:
        """One pass. Returns the archives that were handed over this time."""
        now = time.time()
        delivered: list[Path] = []

        for path in self._candidates():
            try:
                size = path.stat().st_size
            except OSError:
                continue
            record = self._pending.get(path)
            if record is None:
                self._pending[path] = Seen(size, now, now)
                continue
            if size != record.size:
                # Still being written; reset the clock rather than reading it.
                record.size = size
                record.last_change = now
                continue
            if size > 0 and now - record.last_change >= SETTLE_SECONDS:
                delivered.append(path)

        for path in delivered:
            self.deliver(path)
        return delivered

    def deliver(self, path: Path) -> None:
        """Hand one archive over, marking it done either way."""
        self.mark_handled(path)
        try:
            self.on_archive(path)
        except Exception as exc:  # a bad archive must not stop the watcher
            self.errors.append(f"{path.name}: {exc}")

    def mark_handled(self, path: Path) -> None:
        """Never hand this file over: it has been dealt with already.

        A manual sweep of the folder and the poller can otherwise both reach
        the same file, and the pack would be staged twice.
        """
        path = Path(path)
        self._handled.add(path)
        self._pending.pop(path, None)

    # --- running in the background -------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="lm-watcher", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            self.poll()

    def stop(self) -> None:
        self._stop.set()
        self._thread = None


__all__ = [
    "ARCHIVE_SUFFIXES",
    "DownloadWatcher",
    "default_downloads_dir",
    "settled_archives",
]
