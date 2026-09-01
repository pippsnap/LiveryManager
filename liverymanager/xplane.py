"""Locating and validating an X-Plane 12 installation.

Detection order, best source first:

1. ``x-plane_install_12.txt`` - written by the official installer, one install
   path per line. This is authoritative and covers custom drives.
2. A short list of conventional install locations per platform.
3. Whatever the user types in during setup.

Every candidate is then validated against the folder layout X-Plane actually
ships, so a wrong path is rejected at setup time instead of producing an empty
library later.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

#: Folders that must exist directly under the X-Plane root.
REQUIRED_DIRS = ("Aircraft", "Resources")

#: Any one of these marks the root as a real install rather than a copy of
#: a single aircraft folder. Names differ per platform and X-Plane build.
EXECUTABLE_MARKERS = (
    "X-Plane.exe",
    "X-Plane-x86_64",
    "X-Plane.app",
    "X-Plane",
    "X-Plane-arm64",
)


@dataclass
class Check:
    """One pass/fail line in the setup report."""

    name: str
    ok: bool
    detail: str = ""
    required: bool = True

    def to_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail, "required": self.required}


@dataclass
class Validation:
    path: Path
    checks: list[Check] = field(default_factory=list)
    version: str | None = None

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks if c.required)

    @property
    def problems(self) -> list[str]:
        return [f"{c.name}: {c.detail}" for c in self.checks if c.required and not c.ok]

    def to_dict(self) -> dict:
        return {
            "path": str(self.path),
            "ok": self.ok,
            "version": self.version,
            "checks": [c.to_dict() for c in self.checks],
        }


def install_record_files() -> list[Path]:
    """Paths where the X-Plane installer records its install locations."""
    home = Path.home()
    names = ("x-plane_install_12.txt", "x-plane_install_11.txt")
    if sys.platform == "win32":
        import os

        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        return [local / n for n in names]
    if sys.platform == "darwin":
        return [home / "Library" / "Preferences" / n for n in names]
    return [home / ".x-plane" / n for n in names]


def read_install_records() -> list[Path]:
    """Install paths recorded by the official installer, in file order."""
    found: list[Path] = []
    for record in install_record_files():
        try:
            lines = record.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            entry = line.strip()
            if entry:
                found.append(Path(entry))
    return found


def common_locations() -> list[Path]:
    """Conventional install spots, checked when no installer record exists."""
    home = Path.home()
    names = ("X-Plane 12", "X-Plane12", "XPlane 12")
    roots: list[Path] = [home, home / "Games", home / "Desktop", home / "Documents"]
    if sys.platform == "win32":
        roots += [Path(f"{d}:/") for d in "CDEFGH"]
        roots += [Path(f"{d}:/Games") for d in "CDEFGH"]
        roots += [Path(f"{d}:/SteamLibrary/steamapps/common") for d in "CDEFGH"]
    elif sys.platform == "darwin":
        roots += [Path("/Applications")]
    else:
        roots += [Path("/mnt"), Path("/media") / home.name, Path("/opt")]
        roots += [home / ".steam/steam/steamapps/common", home / ".local/share/Steam/steamapps/common"]
        # One level under /mnt and /media covers mounted game drives.
        for mount_base in (Path("/mnt"), Path("/media") / home.name):
            try:
                roots += [p for p in mount_base.iterdir() if p.is_dir()]
            except OSError:
                pass

    candidates: list[Path] = []
    for root in roots:
        for name in names:
            candidates.append(root / name)
            # Installers often nest: "/mnt/games/Xplane 12/X-Plane 12".
            for nested in ("Xplane 12", "X-Plane", "XPlane"):
                candidates.append(root / nested / name)
    return candidates


def detect_installs(limit: int = 10) -> list[Validation]:
    """Every plausible install we can find, valid ones first."""
    seen: set[Path] = set()
    results: list[Validation] = []
    for candidate in [*read_install_records(), *common_locations()]:
        try:
            path = candidate.expanduser()
        except (OSError, RuntimeError):
            continue
        if not path.is_dir():
            continue
        # Symlinked and duplicated entries point at the same install.
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        validation = validate(path)
        if validation.ok:
            results.append(validation)
        if len(results) >= limit:
            break
    return results


def read_version(root: Path) -> str | None:
    """Version string from Log.txt, which X-Plane rewrites on every launch."""
    log = root / "Log.txt"
    try:
        with log.open("r", encoding="utf-8", errors="replace") as fh:
            first = fh.readline()
    except OSError:
        return None
    match = re.search(r"X-Plane (\d+\.[\w.\-]+)", first)
    return match.group(1) if match else None


def validate(path: str | Path) -> Validation:
    """Check a folder really is an X-Plane install and report every finding."""
    root = Path(path).expanduser()
    result = Validation(path=root)
    add = result.checks.append

    if not root.exists():
        add(Check("Folder exists", False, f"No such folder: {root}"))
        return result
    if not root.is_dir():
        add(Check("Folder exists", False, f"Not a folder: {root}"))
        return result
    add(Check("Folder exists", True, str(root)))

    for name in REQUIRED_DIRS:
        target = root / name
        add(Check(f"{name}/ folder", target.is_dir(), str(target) if target.is_dir() else "missing"))

    executable = next((m for m in EXECUTABLE_MARKERS if (root / m).exists()), None)
    add(
        Check(
            "X-Plane executable",
            executable is not None,
            executable or "no X-Plane binary found in this folder",
            required=False,
        )
    )

    aircraft_dir = root / "Aircraft"
    if aircraft_dir.is_dir():
        try:
            entries = [p for p in aircraft_dir.iterdir() if p.is_dir()]
        except OSError as exc:
            entries = []
            add(Check("Aircraft/ readable", False, str(exc)))
        else:
            add(Check("Aircraft/ readable", True, f"{len(entries)} top-level folders"))

    writable = _is_writable(aircraft_dir if aircraft_dir.is_dir() else root)
    add(
        Check(
            "Write access",
            writable,
            "liveries can be enabled, renamed and deleted"
            if writable
            else "read-only - LiveryManager can browse but not change anything",
            required=False,
        )
    )

    result.version = read_version(root)
    if result.version:
        add(Check("X-Plane version", True, result.version, required=False))
    return result


def _is_writable(path: Path) -> bool:
    probe = path / ".liverymanager_write_test"
    try:
        probe.touch()
        probe.unlink()
        return True
    except OSError:
        return False
