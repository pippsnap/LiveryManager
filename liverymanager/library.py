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
from .models import Library, Livery
from .scanner import scan
from .xplane import Validation, detect_installs, validate


class LiveryLibrary:
    """Configuration plus the scanned library, with mutations attached."""

    def __init__(self, config: Config | None = None) -> None:
        self.config = config or Config.load()
        self._library: Library | None = None
        self._lock = threading.RLock()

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
