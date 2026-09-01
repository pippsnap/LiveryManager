"""The service layer shared by the CLI and the web UI.

Holds the current configuration and the last scan, and wraps every mutation so
callers never have to remember to re-scan afterwards. A lock makes it safe for
the threaded HTTP server to handle overlapping requests.
"""

from __future__ import annotations

import threading

from . import actions
from .actions import ActionError, ActionResult
from .config import Config
from .models import Aircraft, Library, Livery
from .scanner import scan
from pathlib import Path

from .catalogue import Catalogue
from .staging import Staged, StagingArea, StagingError, rank_aircraft
from .xplane import Validation, detect_installs, validate


class LiveryLibrary:
    """Configuration plus the scanned library, with mutations attached."""

    def __init__(self, config: Config | None = None) -> None:
        self.config = config or Config.load()
        self._library: Library | None = None
        self._lock = threading.RLock()
        self.staging = StagingArea()
        self._catalogue: Catalogue | None = None
        #: Packs that have been unpacked but not yet installed, by staged id.
        self._staged: dict[str, Staged] = {}
        #: The last forum page imported, kept so a page reload does not lose it.
        self._thread: dict | None = None
        #: The aircraft the user was last looking for, used to match a download
        #: that arrives with a name that says nothing useful.
        self._intent: str | None = None
        self._watcher = None
        #: Filled by the watcher so the UI can announce what turned up.
        self.watch_events: list[dict] = []

    # --- setup ---------------------------------------------------------------

    @property
    def configured(self) -> bool:
        return self.config.configured

    def detect(self) -> list[Validation]:
        return detect_installs()

    def validate(self, path: str) -> Validation:
        return validate(path)

    def set_xplane_path(self, path: str) -> Validation:
        """Validate a path and, if it holds up, store it and scan."""
        result = validate(path)
        if not result.ok:
            raise ActionError("; ".join(result.problems) or "That folder is not an X-Plane installation.")
        with self._lock:
            self.config.set_xplane_path(result.path)
            self.config.save()
            self._library = None
        self.refresh()
        return result

    # --- reading -------------------------------------------------------------

    def get(self, refresh: bool = False) -> Library:
        with self._lock:
            if refresh or self._library is None:
                self._library = self._scan()
            return self._library

    def refresh(self) -> Library:
        return self.get(refresh=True)

    def _scan(self) -> Library:
        if not self.config.xplane_path:
            raise ActionError("No X-Plane folder configured yet.")
        return scan(self.config.xplane_path, self.config.disabled_dir_name)

    def livery(self, livery_id: str) -> Livery:
        found = self.get().livery_by_id(livery_id)
        if found is None:
            raise ActionError("That livery is no longer in the library - try rescanning.")
        return found

    # --- mutations -----------------------------------------------------------

    def _root(self):
        root = self.config.root
        if root is None:
            raise ActionError("No X-Plane folder configured yet.")
        return root

    def set_enabled(self, livery_id: str, enabled: bool) -> ActionResult:
        with self._lock:
            result = actions.set_enabled(
                self.livery(livery_id), enabled, self._root(), self.config.disabled_dir_name
            )
            self.refresh()
            return result

    def rename(self, livery_id: str, new_name: str) -> ActionResult:
        with self._lock:
            result = actions.rename(self.livery(livery_id), new_name, self._root())
            self.refresh()
            return result

    def delete(self, livery_id: str) -> ActionResult:
        with self._lock:
            result = actions.delete(self.livery(livery_id), self._root())
            self.refresh()
            return result

    # --- finding liveries to download ----------------------------------------

    @property
    def catalogue(self) -> Catalogue:
        """Loaded on first use: reading the index costs nothing until asked."""
        if self._catalogue is None:
            self._catalogue = Catalogue()
        return self._catalogue

    def refresh_catalogue(self, full: bool = False, limit: int = 200, progress=None):
        with self._lock:
            return self.catalogue.refresh(limit=limit, full=full, progress=progress)

    def browse(self, query: str = "", owned_only: bool = True, limit: int = 100):
        """Search the catalogue, ranked against the aircraft actually owned."""
        return self.catalogue.search(
            query, library=self.get() if self.configured else None,
            owned_only=owned_only, limit=limit,
        )

    def import_thread(self, path, page_url: str = "") -> dict:
        """Turn a saved forum page into a list of livery links.

        The links are not fetched here. They are returned for the user to pick
        from, because a thread holds a hundred paints for one aeroplane and
        almost none of them are the one they want.
        """
        from .sources import forumthread

        text = Path(path).read_text(encoding="utf-8", errors="replace")
        links = forumthread.parse_thread(text, page_url)
        # The thread names the aeroplane; the individual links do not.
        subject = forumthread.thread_subject(text) or Path(path).stem
        if not links:
            raise ActionError(
                "No livery download links found on that page. Save the thread itself "
                "(Ctrl+S) rather than a link to it."
            )
        library = self.get() if self.configured else None
        rows = []
        for link in links:
            if library is not None:
                link.matches = rank_aircraft(f"{subject} {link.title}", library)
            row = link.to_dict()
            row["browser_only"] = forumthread.is_browser_only(link.url)
            rows.append(row)
        self._thread = {"links": rows, "count": len(rows), "subject": subject}
        return {"thread": self._thread}

    # --- watching the downloads folder ---------------------------------------

    def set_intent(self, aircraft_id: str | None) -> None:
        """Remember which aircraft the user just went shopping for."""
        self._intent = aircraft_id or None

    def downloads_dir(self):
        from .watcher import default_downloads_dir

        configured = self.config.downloads_dir
        return Path(configured) if configured else default_downloads_dir()

    @property
    def watching(self) -> bool:
        return self._watcher is not None

    def adopt_staged(self) -> int:
        """Pick up packs an earlier run left in staging. Returns how many."""
        try:
            found = self.staging.restore(self.get() if self.configured else None)
        except ActionError:
            return 0
        with self._lock:
            for staged in found:
                self._staged.setdefault(staged.id, staged)
        return len(found)

    def start_watching(self):
        """Begin watching the download folder. Safe to call more than once."""
        from .watcher import DownloadWatcher

        if self._watcher is not None or not self.config.watch_downloads:
            return None
        folder = self.downloads_dir()
        if folder is None or not folder.is_dir():
            return None
        self._watcher = DownloadWatcher(folder, self._on_downloaded)
        self._watcher.start()
        return self._watcher

    def stop_watching(self) -> None:
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None

    def _on_downloaded(self, path) -> None:
        """A finished archive appeared in the downloads folder."""
        try:
            staged = self.stage_file(path)
        except Exception as exc:
            self.watch_events.append({"file": Path(path).name, "error": str(exc)})
            return

        # An explicit "find liveries for this aircraft" beats guessing from a
        # file name, which is often just a registration.
        if self._intent and not any(m["aircraft_id"] == self._intent for m in staged.matches):
            try:
                aircraft = self.aircraft(self._intent)
                staged.matches.insert(0, {
                    "aircraft_id": aircraft.id,
                    "aircraft_name": aircraft.name,
                    "developer": aircraft.developer,
                    "score": 99.0,
                    "matched": ["you were browsing for this aircraft"],
                })
            except ActionError:
                self._intent = None

        self.staging.remember(staged)

        event = {"file": Path(path).name, "staged_id": staged.id, "installed": None}
        if self.config.auto_install and self._certain(staged):
            try:
                result = self.install_staged(staged.id, staged.matches[0]["aircraft_id"])
                event["installed"] = result.message
            except (ActionError, StagingError) as exc:
                event["error"] = str(exc)
        self.watch_events.append(event)

    @staticmethod
    def _certain(staged: Staged) -> bool:
        """Whether the aircraft is known, rather than merely most likely.

        The strong case is an exact one: the pack's picker icon names an .acf
        the user owns, which is how X-Plane itself ties a livery to an
        aeroplane. A pack with icons for two airframes is ambiguous again, so
        it takes exactly one.

        Failing that, a single plausible aircraft, or one well clear of the
        runner-up, is good enough - the install is a move into a folder and
        one click puts it in the trash.
        """
        if len(staged.candidates) != 1 or not staged.matches:
            return False
        exact = [m for m in staged.matches if m.get("exact")]
        if exact:
            return len(exact) == 1 and staged.matches[0].get("exact", False)
        if len(staged.matches) == 1:
            return True
        return staged.matches[0]["score"] >= staged.matches[1]["score"] * 2

    def take_watch_events(self) -> list[dict]:
        events, self.watch_events = self.watch_events, []
        return events

    def thread(self) -> dict | None:
        return self._thread

    def clear_thread(self) -> None:
        self._thread = None

    def listing(self, listing_id: str):
        found = self.catalogue.listings.get(listing_id)
        if found is None:
            raise ActionError("That listing is not in the catalogue any more.")
        return found

    # --- installing new liveries ---------------------------------------------

    def aircraft(self, aircraft_id: str) -> Aircraft:
        found = self.get().aircraft_by_id(aircraft_id)
        if found is None:
            raise ActionError("That aircraft is no longer in the library - try rescanning.")
        return found

    def stage_file(self, path) -> Staged:
        """Unpack a local archive and hold it until the user confirms."""
        staged = self.staging.add_from_file(path, library=self.get())
        with self._lock:
            self._staged[staged.id] = staged
        return staged

    def stage_url(self, url: str, progress=None) -> Staged:
        """Download an archive and hold it until the user confirms."""
        staged = self.staging.add_from_url(url, library=self.get(), progress=progress)
        with self._lock:
            self._staged[staged.id] = staged
        return staged

    def staged(self, staged_id: str) -> Staged:
        found = self._staged.get(staged_id)
        if found is None:
            raise StagingError("That download is no longer waiting to be installed.")
        return found

    def list_staged(self) -> list[Staged]:
        return sorted(self._staged.values(), key=lambda s: s.created_at, reverse=True)

    def install_staged(
        self,
        staged_id: str,
        aircraft_id: str,
        candidate_name: str | None = None,
        name: str | None = None,
        enabled: bool = True,
    ) -> ActionResult:
        """Move one livery out of staging and into an aircraft."""
        with self._lock:
            staged = self.staged(staged_id)
            candidate = staged.candidate(candidate_name)
            result = actions.install_from_dir(
                candidate.path,
                self.aircraft(aircraft_id),
                name or candidate.name,
                self._root(),
                enabled=enabled,
                disabled_dir_name=self.config.disabled_dir_name,
            )
            staged.candidates = [c for c in staged.candidates if c.name != candidate.name]
            if not staged.candidates:
                self.discard_staged(staged_id)
            self.refresh()
            return result

    def discard_staged(self, staged_id: str) -> None:
        with self._lock:
            staged = self._staged.pop(staged_id, None)
            if staged is not None:
                self.staging.discard(staged)

    # --- the simulator itself ------------------------------------------------

    def xplane_status(self) -> dict:
        """What the UI needs to draw the launch button."""
        root = self.config.root
        if root is None:
            return {"available": False, "running": False, "executable": ""}
        executable = actions.find_executable(root)
        return {
            "available": executable is not None,
            "running": actions.is_running(root),
            "executable": executable.name if executable else "",
        }

    def launch_xplane(self) -> ActionResult:
        return actions.launch_xplane(self._root())

    def reveal(self, livery_id: str) -> ActionResult:
        return actions.reveal(self.livery(livery_id).path)

    def trash(self) -> list[dict]:
        return actions.list_trash(self._root())

    def restore(self, entry_id: str) -> ActionResult:
        with self._lock:
            result = actions.restore(entry_id, self._root())
            self.refresh()
            return result

    def purge(self, entry_id: str | None = None) -> ActionResult:
        with self._lock:
            return actions.purge_trash(self._root(), entry_id)


__all__ = ["LiveryLibrary", "ActionError", "ActionResult"]
