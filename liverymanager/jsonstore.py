"""Reading and writing the app's own files: the logbook, the fleet, config.

These are the user's records, so the rules are about never losing them:

* **Only a missing file is empty.** Any other failure to read - a sharing
  violation from antivirus or a backup tool on Windows, a permission error -
  is raised, so the caller cannot mistake it for "no flights yet" and save
  over the real thing.
* **A damaged file is set aside, never overwritten.** Unparseable JSON, or
  JSON of the wrong shape, is renamed to ``<name>.corrupt-<time>`` before
  anything else is written. If it cannot be moved, reading fails.
* **A write is all or nothing.** It goes to a uniquely named temporary file,
  is flushed to disk, and then replaces the old one; the previous version is
  kept as ``<name>.bak``. Unique names matter because several threads save.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

#: One writer at a time per process. Saves are small and rare.
_WRITE_LOCK = threading.Lock()


class StoreError(OSError):
    """A record file that could not be read, and so must not be written."""


def read_json(path: Path, default, valid: Callable[[object], bool] | None = None):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return default
    except OSError as exc:
        raise StoreError(f"Could not read {path.name}: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        data = _DAMAGED
    if data is _DAMAGED or (valid is not None and not valid(data)):
        set_aside(path)
        return default
    return data


_DAMAGED = object()


def set_aside(path: Path) -> Path:
    """Move a damaged file out of the way, keeping it for the user."""
    target = path.with_name(f"{path.stem}.corrupt-{int(time.time())}{path.suffix}")
    try:
        path.replace(target)
    except OSError as exc:
        raise StoreError(f"{path.name} is damaged and could not be set aside: {exc}") from exc
    return target


def write_text(path: Path, text: str, backup: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if backup and path.is_file():
                shutil.copy2(path, path.with_name(path.name + ".bak"))
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def write_json(path: Path, data, backup: bool = True) -> None:
    write_text(path, json.dumps(data, indent=1, allow_nan=False), backup=backup)
