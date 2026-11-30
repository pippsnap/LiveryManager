"""User configuration and application directories.

Config is a small JSON file in the platform's standard config location. The
only setting that really matters is ``xplane_path``; everything else has a
sane default so a fresh install works without any editing.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "liverymanager"

# Name of the sibling folder that holds disabled liveries. X-Plane only ever
# reads "<aircraft>/liveries", so moving a livery next to it hides it from the
# sim without deleting anything. See docs/XPLANE_LIVERIES.md.
DEFAULT_DISABLED_DIR = "liveries_disabled"


def _base_dir(kind: str) -> Path:
    home = Path.home()
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        return appdata if kind == "config" else local
    if sys.platform == "darwin":
        return home / "Library" / ("Application Support" if kind != "cache" else "Caches")
    env = {"config": "XDG_CONFIG_HOME", "cache": "XDG_CACHE_HOME", "data": "XDG_DATA_HOME"}[kind]
    default = {"config": home / ".config", "cache": home / ".cache", "data": home / ".local" / "share"}[kind]
    return Path(os.environ.get(env) or default)


def config_dir() -> Path:
    return _base_dir("config") / APP_NAME


def cache_dir() -> Path:
    return _base_dir("cache") / APP_NAME


def data_dir() -> Path:
    return _base_dir("data") / APP_NAME


def config_path() -> Path:
    return config_dir() / "config.json"


def trash_dir() -> Path:
    """Where deleted liveries are moved so a delete stays undoable."""
    return data_dir() / "trash"


@dataclass
class Config:
    xplane_path: str | None = None
    disabled_dir_name: str = DEFAULT_DISABLED_DIR
    port: int = 8756
    open_browser: bool = True
    recent_paths: list[str] = field(default_factory=list)
    #: Watch the browser's download folder and stage liveries that land there.
    watch_downloads: bool = True
    #: Empty means "work it out per platform" - see watcher.default_downloads_dir.
    downloads_dir: str = ""
    #: Install a watched download without asking, but only when the aircraft is
    #: known rather than guessed - see LiveryLibrary._certain. On by default
    #: because the alternative is a click on every download, and an install is
    #: a move that the trash undoes.
    auto_install: bool = True
    #: SimBrief pilot ID, remembered after the first successful import so the
    #: number off the account page is typed once rather than every flight.
    simbrief_id: str = ""
    #: Fetch the latest OFP on a timer, so a plan generated on simbrief.com
    #: shows up without a click. A new plan never replaces the one being
    #: flown - it waits until the flight is logged (see flightops.py).
    simbrief_auto: bool = True
    simbrief_interval_min: int = 3
    #: Log every flight from the sim into the logbook without being asked.
    track_flights: bool = True
    #: How weights are shown. Everything is stored in kilograms.
    weight_unit: str = "kg"

    @property
    def configured(self) -> bool:
        return bool(self.xplane_path) and Path(self.xplane_path).is_dir()

    @property
    def root(self) -> Path | None:
        return Path(self.xplane_path) if self.xplane_path else None

    def set_xplane_path(self, path: str | Path) -> None:
        resolved = str(Path(path).expanduser().resolve())
        self.xplane_path = resolved
        self.recent_paths = [resolved] + [p for p in self.recent_paths if p != resolved][:4]

    @classmethod
    def load(cls) -> "Config":
        path = config_path()
        if not path.is_file():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in raw.items() if k in known})

    def save(self) -> Path:
        # Saved from HTTP threads and the SimBrief poller alike, so through
        # the shared writer: a unique temporary file, under one lock.
        from .jsonstore import write_text

        path = config_path()
        write_text(path, json.dumps(asdict(self), indent=2) + "\n")
        return path
