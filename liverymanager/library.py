"""The service layer shared by the CLI and the web UI.

Holds the current configuration and the last scan, and wraps every mutation so
callers never have to remember to re-scan afterwards. A lock makes it safe for
the threaded HTTP server to handle overlapping requests.
"""

from __future__ import annotations

import json
import threading

from . import actions
from .actions import ActionError, ActionResult
from .config import Config, data_dir
from .models import Aircraft, Library, Livery
from .scanner import scan
from pathlib import Path

from .staging import Staged, StagingArea, StagingError
from .xplane import Validation, detect_installs, validate


def _seen_path() -> Path:
    """Downloads already dealt with, remembered across runs.

    Without this every restart re-unpacks the whole downloads folder and
    offers to install paints that are already installed. Only files this app
    took are listed; the folder itself is never indexed.
    """
    return data_dir() / "downloads-seen.json"


def _load_seen() -> dict[str, list]:
    try:
        raw = json.loads(_seen_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


#: How many archives one sweep of the downloads folder will take. A real one
#: holds years of unrelated zips, and unpacking all of them would tie up the
#: request for minutes and fill the cache. The newest are taken first, so
#: pressing Scan again works through the rest.
SWEEP_LIMIT = 20


class LiveryLibrary:
    """Configuration plus the scanned library, with mutations attached."""

    def __init__(self, config: Config | None = None) -> None:
        self.config = config or Config.load()
        self._library: Library | None = None
        self._lock = threading.RLock()
        self.staging = StagingArea()
        #: Packs that have been unpacked but not yet installed, by staged id.
        self._staged: dict[str, Staged] = {}
        #: Archives already taken from the downloads folder, by path, so
        #: neither a sweep nor a restart stages the same file twice.
        self._taken: dict[str, list] = _load_seen()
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

    # --- watching the downloads folder ---------------------------------------

    def downloads_dir(self):
        from .watcher import default_downloads_dir

        configured = self.config.downloads_dir
        return Path(configured) if configured else default_downloads_dir()

    @property
    def watching(self) -> bool:
        return self._watcher is not None

    def adopt_staged(self) -> int:
        """Pick up packs an earlier run left in staging. Returns how many.

        Packs nobody ever installed are dropped here rather than on a timer;
        this runs at startup, which is the only moment none of them are in use.
        """
        self.staging.cleanup()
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

    def scan_downloads(self, limit: int = SWEEP_LIMIT) -> list[Staged]:
        """Stage every archive already sitting in the downloads folder.

        The watcher reports only what arrives while the app is running, which
        leaves anything downloaded beforehand invisible. This is the user
        pointing at those files, so it reads the whole folder - and nothing
        reads it unless they ask.
        """
        from .watcher import settled_archives

        folder = self.downloads_dir()
        if folder is None or not folder.is_dir():
            raise ActionError("No downloads folder to scan - choose one first.")
        found, taken = [], 0
        for path in settled_archives(folder):
            if self._already_taken(path):
                continue
            if taken >= limit:
                break
            # The poller must not hand over what this sweep is taking.
            if self._watcher is not None:
                self._watcher.mark_handled(path)
            taken += 1
            staged = self._on_downloaded(path)
            if staged is not None:
                found.append(staged)
        return found

    def _already_taken(self, path: Path) -> bool:
        """Whether this exact file has been through here before.

        Size and time are part of it: a browser that saves a second, different
        download under a name it has used before is a new file, not this one.
        """
        record = self._taken.get(str(path))
        if record is None:
            return False
        try:
            stat = path.stat()
        except OSError:
            return True
        return record == [int(stat.st_mtime), stat.st_size]

    def _remember_taken(self, path: Path) -> None:
        try:
            stat = path.stat()
        except OSError:
            return
        self._taken[str(path)] = [int(stat.st_mtime), stat.st_size]
        # Drop what has been deleted from the folder since, so the list stays
        # the size of a downloads folder rather than growing forever.
        self._taken = {p: r for p, r in self._taken.items() if Path(p).exists()}
        try:
            target = _seen_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._taken, indent=1), encoding="utf-8")
            tmp.replace(target)
        except OSError:
            pass  # remembering is an optimisation, not a requirement

    def _on_downloaded(self, path) -> Staged | None:
        """A finished archive turned up in the downloads folder.

        The single funnel for both ways one arrives - the watcher noticing it
        and the user asking for a sweep - so what is staged, what is installed
        without asking, and what the user is told is decided in one place.
        """
        self._remember_taken(Path(path))
        try:
            staged = self.stage_file(path)
        except Exception as exc:
            self.watch_events.append({"file": Path(path).name, "error": str(exc)})
            return None

        self.staging.remember(staged)

        event = {"file": Path(path).name, "staged_id": staged.id, "installed": None}
        if self.config.auto_install and self._certain(staged):
            try:
                result = self.install_staged(staged.id, staged.matches[0]["aircraft_id"])
                event["installed"] = result.message
            except (ActionError, StagingError) as exc:
                event["error"] = str(exc)
        self.watch_events.append(event)
        return staged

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
