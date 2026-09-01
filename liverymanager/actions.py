"""Operations that change files inside the X-Plane folder.

Every function here touches the user's simulator install, so each one:

* refuses to act on a path outside ``<X-Plane>/Aircraft``,
* refuses to overwrite an existing folder,
* validates any user-supplied name before it becomes a folder name, and
* moves rather than deletes, so a mistake can always be undone.

Enabling and disabling is a move between ``liveries/`` and a sibling
``liveries_disabled/`` folder. X-Plane only reads ``liveries/``, so a disabled
livery is invisible to the sim while staying next to the aircraft it belongs to.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .config import DEFAULT_DISABLED_DIR, trash_dir
from .models import Aircraft, Livery

#: Characters that are illegal or troublesome in folder names on some platform.
_ILLEGAL_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
MAX_NAME_LENGTH = 120


class ActionError(Exception):
    """A refused operation, with a message meant for the user."""


@dataclass
class ActionResult:
    ok: bool
    message: str
    path: Path | None = None

    def to_dict(self) -> dict:
        return {"ok": self.ok, "message": self.message, "path": str(self.path) if self.path else None}


def validate_name(name: str) -> str:
    """Return a cleaned folder name or raise ActionError explaining why not."""
    cleaned = name.strip().rstrip(". ")
    if not cleaned:
        raise ActionError("The name cannot be empty.")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ActionError(f"The name is longer than {MAX_NAME_LENGTH} characters.")
    if cleaned in {".", ".."} or cleaned.startswith(".."):
        raise ActionError("The name cannot start with '..'.")
    if _ILLEGAL_NAME_CHARS.search(cleaned):
        raise ActionError('A livery name cannot contain / \\ : * ? " < > | or control characters.')
    if cleaned.split(".")[0].lower() in _WINDOWS_RESERVED:
        raise ActionError(f"'{cleaned}' is a reserved name on Windows.")
    return cleaned


def ensure_inside(path: Path, root: Path) -> Path:
    """Guard every mutation against escaping the aircraft folder."""
    resolved = Path(os.path.abspath(path))
    root_resolved = Path(os.path.abspath(root))
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ActionError(f"Refusing to touch {path}: outside {root}.")
    return resolved


def _move(source: Path, destination: Path) -> None:
    """Move a folder, preferring a rename and falling back across devices."""
    if destination.exists():
        raise ActionError(f"'{destination.name}' already exists in {destination.parent.name}/.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, destination)
    except OSError:
        shutil.move(str(source), str(destination))


def _aircraft_root(livery: Livery) -> Path:
    """The aircraft folder a livery lives in: <aircraft>/<liveries dir>/<name>."""
    return livery.path.parent.parent


def set_enabled(
    livery: Livery,
    enabled: bool,
    xplane_root: Path,
    disabled_dir_name: str = DEFAULT_DISABLED_DIR,
) -> ActionResult:
    """Move a livery into or out of X-Plane's view."""
    aircraft_dir = _aircraft_root(livery)
    ensure_inside(livery.path, xplane_root / "Aircraft")

    if livery.enabled == enabled:
        state = "enabled" if enabled else "disabled"
        return ActionResult(True, f"'{livery.name}' is already {state}.", livery.path)

    target_parent = aircraft_dir / ("liveries" if enabled else disabled_dir_name)
    destination = target_parent / livery.path.name
    ensure_inside(destination, xplane_root / "Aircraft")
    _move(livery.path, destination)

    if not enabled:
        _write_disabled_readme(target_parent)
    else:
        _prune_empty(aircraft_dir / disabled_dir_name)

    verb = "Enabled" if enabled else "Disabled"
    return ActionResult(True, f"{verb} '{livery.name}'.", destination)


def rename(livery: Livery, new_name: str, xplane_root: Path) -> ActionResult:
    """Rename a livery folder in place."""
    cleaned = validate_name(new_name)
    ensure_inside(livery.path, xplane_root / "Aircraft")
    if cleaned == livery.path.name:
        return ActionResult(True, "The name is unchanged.", livery.path)

    destination = livery.path.parent / cleaned
    ensure_inside(destination, xplane_root / "Aircraft")
    _move(livery.path, destination)
    return ActionResult(True, f"Renamed to '{cleaned}'.", destination)


def resolve_trash_dir(xplane_root: Path) -> Path:
    """Where deleted liveries go.

    Preferred spot is inside the X-Plane folder: it is on the same filesystem,
    so deleting a multi-gigabyte livery is an instant rename instead of a copy.
    Falls back to the user data folder when the install is read-only.
    """
    local = xplane_root / ".liverymanager" / "trash"
    try:
        local.mkdir(parents=True, exist_ok=True)
        probe = local / ".write_test"
        probe.touch()
        probe.unlink()
        return local
    except OSError:
        fallback = trash_dir()
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def delete(livery: Livery, xplane_root: Path) -> ActionResult:
    """Move a livery to LiveryManager's trash so it can be restored."""
    ensure_inside(livery.path, xplane_root / "Aircraft")
    trash = resolve_trash_dir(xplane_root)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    holder = trash / f"{stamp}_{livery.id}"
    destination = holder / livery.path.name
    _move(livery.path, destination)

    entry = {
        "id": f"{stamp}_{livery.id}",
        "name": livery.name,
        "aircraft": livery.aircraft_name,
        "original_path": str(livery.path),
        "was_enabled": livery.enabled,
        "size_bytes": livery.size_bytes,
        "deleted_at": time.time(),
    }
    _append_trash_manifest(trash, entry)
    return ActionResult(True, f"Moved '{livery.name}' to the trash.", destination)


def list_trash(xplane_root: Path) -> list[dict]:
    """Deleted liveries that are still restorable, newest first."""
    entries = _read_trash_manifest(resolve_trash_dir(xplane_root))
    return sorted(entries, key=lambda e: e.get("deleted_at", 0), reverse=True)


def restore(entry_id: str, xplane_root: Path) -> ActionResult:
    """Put a deleted livery back where it came from."""
    trash = resolve_trash_dir(xplane_root)
    entries = _read_trash_manifest(trash)
    entry = next((e for e in entries if e.get("id") == entry_id), None)
    if entry is None:
        raise ActionError("That deleted livery is no longer in the trash.")

    holder = trash / entry_id
    original = Path(entry["original_path"])
    source = holder / original.name
    if not source.is_dir():
        raise ActionError(f"The folder for '{entry['name']}' is missing from the trash.")

    ensure_inside(original, xplane_root / "Aircraft")
    _move(source, original)
    _prune_empty(holder)
    _write_trash_manifest(trash, [e for e in entries if e.get("id") != entry_id])
    return ActionResult(True, f"Restored '{entry['name']}'.", original)


def purge_trash(xplane_root: Path, entry_id: str | None = None) -> ActionResult:
    """Permanently remove one trashed livery, or all of them."""
    trash = resolve_trash_dir(xplane_root)
    entries = _read_trash_manifest(trash)
    targets = [e for e in entries if entry_id is None or e.get("id") == entry_id]
    if not targets:
        raise ActionError("Nothing to purge.")
    for entry in targets:
        holder = trash / entry["id"]
        if holder.is_dir():
            ensure_inside(holder, trash)
            shutil.rmtree(holder, ignore_errors=True)
    remaining = [e for e in entries if e not in targets]
    _write_trash_manifest(trash, remaining)
    return ActionResult(True, f"Permanently deleted {len(targets)} livery folder(s).")


def install_from_dir(
    source: Path,
    aircraft: Aircraft,
    name: str,
    xplane_root: Path,
    enabled: bool = True,
    disabled_dir_name: str = DEFAULT_DISABLED_DIR,
) -> ActionResult:
    """Move an unpacked livery folder into an aircraft.

    `source` must already have been extracted and checked by ``archive.py``;
    this only does the last step, under the same rules as every other write:
    a validated name, a destination proven to be inside the aircraft folder,
    and a refusal rather than an overwrite if the name is taken.

    The move is the last thing that happens, so a failure anywhere earlier
    leaves the X-Plane folder untouched.
    """
    cleaned = validate_name(name)
    if not source.is_dir():
        raise ActionError("The unpacked livery folder is missing.")

    aircraft_dir = ensure_inside(aircraft.path, xplane_root / "Aircraft")
    parent = aircraft_dir / ("liveries" if enabled else disabled_dir_name)
    destination = ensure_inside(parent / cleaned, xplane_root / "Aircraft")

    # Refuse if the name is taken on either side: installing a livery that is
    # merely disabled would leave two copies of the same paint in the aircraft.
    for sibling in (aircraft_dir / "liveries" / cleaned, aircraft_dir / disabled_dir_name / cleaned):
        if sibling.exists():
            raise ActionError(
                f"'{cleaned}' already exists in {aircraft.name}. Rename it, or remove the old one first."
            )

    _move(source, destination)
    if not enabled:
        _write_disabled_readme(parent)
    return ActionResult(True, f"Installed '{cleaned}' into {aircraft.name}.", destination)


#: What to run, most preferred first, per platform. An install shared between
#: a Linux and a Windows boot holds both binaries, so the platform decides
#: rather than "whichever exists" - see docs/XPLANE_LIVERIES.md.
_EXECUTABLES = {
    "linux": ("X-Plane-x86_64",),
    "darwin": ("X-Plane.app",),
    "win32": ("X-Plane.exe",),
}


def find_executable(xplane_root: Path) -> Path | None:
    """The X-Plane binary for this platform, or None if it is not there."""
    key = "linux" if sys.platform.startswith("linux") else sys.platform
    for name in _EXECUTABLES.get(key, ("X-Plane.exe", "X-Plane-x86_64", "X-Plane.app")):
        candidate = xplane_root / name
        if candidate.exists():
            return candidate
    return None


#: X-Plane processes this app started. Checked alongside /proc so the answer
#: is right on the platforms where /proc cannot be consulted.
_STARTED: list[subprocess.Popen] = []


def is_running(xplane_root: Path) -> bool:
    """Best effort: is an X-Plane from this install already up?

    Two sources, because neither is enough alone: anything we started
    ourselves and is still alive, and - on Linux - any process running a
    binary from inside the install, which catches an X-Plane the user started
    from their desktop. A False on other platforms means "not started from
    here", not "definitely not running".
    """
    _STARTED[:] = [p for p in _STARTED if p.poll() is None]
    if _STARTED:
        return True
    if not sys.platform.startswith("linux"):
        return False
    root = os.path.abspath(xplane_root)
    try:
        entries = os.listdir("/proc")
    except OSError:
        return False
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            target = os.readlink(f"/proc/{entry}/exe")
        except OSError:
            continue  # not ours, or gone already
        if target.startswith(root + os.sep):
            return True
    return False


def launch_xplane(xplane_root: Path) -> ActionResult:
    """Start X-Plane, detached, so it outlives this app.

    This is the one thing the app runs that is not its own code, so the path
    is proven to be inside the configured install before it is executed - a
    misconfigured folder must not turn into "run any binary".
    """
    executable = find_executable(xplane_root)
    if executable is None:
        raise ActionError(
            f"No X-Plane executable found in {xplane_root}. "
            "Is the folder still the one you set up?"
        )
    ensure_inside(executable, xplane_root)

    if is_running(xplane_root):
        raise ActionError("X-Plane is already running.")

    try:
        if sys.platform == "darwin":
            command = ["open", "-a", str(executable)]
        else:
            if not os.access(executable, os.X_OK):
                raise ActionError(f"{executable.name} is not executable.")
            command = [str(executable)]
        # X-Plane resolves its own resources relative to the working directory,
        # and start_new_session keeps it alive when LiveryManager is closed.
        process = subprocess.Popen(
            command,
            cwd=str(xplane_root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=(sys.platform != "win32"),
        )
    except OSError as exc:
        raise ActionError(f"Could not start X-Plane: {exc}") from exc

    _STARTED.append(process)
    return ActionResult(True, f"Starting {executable.name}...", executable)


def reveal(path: Path) -> ActionResult:
    """Open a folder in the desktop file manager."""
    target = path if path.is_dir() else path.parent
    if not target.exists():
        raise ActionError(f"{target} no longer exists.")
    try:
        if sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except OSError as exc:
        raise ActionError(f"Could not open the file manager: {exc}") from exc
    return ActionResult(True, f"Opened {target}.", target)


# --- trash bookkeeping -------------------------------------------------------


def _manifest_path(trash: Path) -> Path:
    return trash / "manifest.json"


def _read_trash_manifest(trash: Path) -> list[dict]:
    path = _manifest_path(trash)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _write_trash_manifest(trash: Path, entries: list[dict]) -> None:
    path = _manifest_path(trash)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _append_trash_manifest(trash: Path, entry: dict) -> None:
    _write_trash_manifest(trash, [*_read_trash_manifest(trash), entry])


def _write_disabled_readme(directory: Path) -> None:
    """Explain the folder to anyone who finds it without this app."""
    readme = directory / "README.txt"
    if readme.exists():
        return
    try:
        readme.write_text(
            "Liveries in this folder are disabled.\n\n"
            "X-Plane only loads liveries from the 'liveries' folder next to this one,\n"
            "so anything here is hidden from the sim but not deleted. Move a folder\n"
            "back into 'liveries' to use it again, or re-enable it in LiveryManager.\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def _prune_empty(directory: Path) -> None:
    """Remove a leftover folder that only holds our own README."""
    if not directory.is_dir():
        return
    try:
        remaining = [p for p in directory.iterdir() if p.name != "README.txt"]
        if not remaining:
            shutil.rmtree(directory)
    except OSError:
        pass
