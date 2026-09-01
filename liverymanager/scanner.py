"""Turning an X-Plane folder tree into a Library object.

The scan is deliberately shallow where it can be. Aircraft are found by
looking for ``.acf`` files at the top level of each folder under ``Aircraft/``,
and only the ``liveries``/``liveries_disabled`` folders are walked in full.
That keeps a scan of a multi-gigabyte install to a few seconds because the
aircraft's own textures, sounds and plugins are never touched.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from .brands import identify_developer, identify_manufacturer
from .config import DEFAULT_DISABLED_DIR
from .models import NOTE_EXTENSIONS, TEXTURE_EXTENSIONS, Aircraft, Library, Livery, make_id
from .xplane import read_version

#: Properties worth pulling out of an .acf file. They live in one sorted block.
ACF_PROPERTIES = ("_name", "_ICAO", "_author", "_descrip", "_tailnum")

#: Folder names inside an aircraft that never contain liveries.
LIVERY_DIR_NAMES = ("liveries",)

#: Junk that ends up in livery folders after unzipping.
JUNK_NAMES = {"__macosx", ".ds_store", "thumbs.db", "desktop.ini"}
ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z", ".tar", ".gz"}

#: "[CFMST] Airbus House A321 (by Christoph_T)" -> tags and author.
_TAG_RE = re.compile(r"\[([^\]]{1,24})\]")
_AUTHOR_RE = re.compile(r"\((?:by|By|BY)\s+([^)]{1,60})\)")

#: Preview images, best first. Livery packs ship the aircraft-selector icon
#: that X-Plane itself renders, which makes an ideal thumbnail.
_PREVIEW_PATTERNS = (
    "*_icon11.png",
    "*_icon11_thumb.png",
    "thumbnail.png",
    "thumb.png",
    "preview.png",
    "icon.png",
    "*.png",
    "*.jpg",
)


def parse_acf(path: Path) -> dict[str, str]:
    """Read the ``P acf/_key value`` properties out of an .acf file.

    .acf files are line-oriented text with a large sorted property block. The
    ``acf/`` keys sit together, so reading stops as soon as that block ends
    rather than reading megabytes of airfoil and blade data.
    """
    values: dict[str, str] = {}
    wanted = set(ACF_PROPERTIES)
    in_block = False
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line.startswith("P acf/"):
                    if in_block:
                        break
                    continue
                in_block = True
                parts = line[2:].rstrip("\n").split(" ", 1)
                key = parts[0].removeprefix("acf/")
                if key in wanted:
                    value = parts[1].strip() if len(parts) > 1 else ""
                    if value:
                        values[key] = value
                    if len(values) == len(wanted):
                        break
    except OSError:
        return {}
    return values


def pick_primary_acf(acf_files: list[Path]) -> Path | None:
    """The .acf that best represents the aircraft.

    Add-ons ship variants such as ``a321_XP11_StdDef.acf`` alongside the main
    ``a321.acf``; the plain name is the one whose metadata the user recognises.
    """
    if not acf_files:
        return None

    def rank(path: Path) -> tuple:
        stem = path.stem.lower()
        return (
            "xp11" in stem,
            "stddef" in stem,
            "_lo" in stem or "low" in stem,
            stem.count("_"),
            len(stem),
            stem,
        )

    return sorted(acf_files, key=rank)[0]


#: Suffixes that mark a rendering variant of one airframe rather than a
#: different aircraft: sim version, texture detail level. Stripping them lets
#: "757-RF_xp11" and "757-RF_xp12" be recognised as the same aeroplane.
_ACF_QUALIFIERS = re.compile(r"(_xp1[012]|_stddef|_hidef|_lo)+$", re.I)


def _airframe(stem: str) -> str:
    previous = ""
    while previous != stem:
        previous = stem
        stem = _ACF_QUALIFIERS.sub("", stem)
    return stem.lower()


def _find_preview(root: Path, top_level: list[Path], nested: list[Path],
                  primary_stem: str = "") -> Path | None:
    # One folder can hold several airframes - the FlightFactor 757 ships
    # 757-200, 757-300, 757-RF and 757-c32 - and a livery ships an icon per
    # variant it covers. Taking whichever sorts first shows a 757-200 for the
    # 757-RF, so prefer an icon for the airframe the name was read from.
    # Sim version and detail level are deliberately ignored when matching:
    # they are the same aeroplane, and some packs brand only one of them.
    if primary_stem:
        target = _airframe(primary_stem)
        for suffix in ("_icon11.png", "_icon11_thumb.png"):
            matches = sorted(
                p for p in top_level
                if p.name.lower().endswith(suffix) and _airframe(p.name[: -len(suffix)]) == target
            )
            if matches:
                return matches[0]
    for pattern in _PREVIEW_PATTERNS:
        matches = sorted(p for p in top_level if p.match(pattern))
        if matches:
            return matches[0]
    # Nothing at the top level - fall back to the smallest nested texture so
    # the UI still shows something for packs that only ship objects/.
    candidates = [p for p in nested if p.suffix.lower() in {".png", ".jpg", ".jpeg"}]
    if candidates:
        try:
            return min(candidates, key=lambda p: p.stat().st_size)
        except OSError:
            return candidates[0]
    return None


def scan_livery(path: Path, aircraft: Aircraft, enabled: bool) -> Livery:
    """Measure one livery folder: size, textures, preview, and any problems."""
    size = 0
    files = 0
    textures = 0
    modified = 0.0
    has_objects = False
    notes: list[str] = []
    issues: list[str] = []
    top_level: list[Path] = []
    nested: list[Path] = []
    has_junk = False
    has_archive = False

    stack = [(path, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            issues.append(f"Unreadable folder: {exc.strerror or exc}")
            continue
        for entry in entries:
            name_lower = entry.name.lower()
            if name_lower in JUNK_NAMES:
                has_junk = True
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth == 0 and name_lower == "objects":
                        has_objects = True
                    stack.append((Path(entry.path), depth + 1))
                    continue
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            files += 1
            size += stat.st_size
            modified = max(modified, stat.st_mtime)
            suffix = Path(entry.name).suffix.lower()
            if suffix in TEXTURE_EXTENSIONS:
                textures += 1
            elif suffix in ARCHIVE_EXTENSIONS:
                has_archive = True
            elif suffix in NOTE_EXTENSIONS and depth == 0:
                notes.append(entry.name)
            (top_level if depth == 0 else nested).append(Path(entry.path))

    if files == 0:
        issues.append("Folder is empty")
    elif textures == 0:
        issues.append("No texture files - X-Plane will show the default paint")
    if has_archive:
        issues.append("Contains an archive - the livery may not be unpacked")
    if has_junk:
        issues.append("Contains junk files from unzipping")

    name = path.name
    tags = _TAG_RE.findall(name)
    author_match = _AUTHOR_RE.search(name)

    return Livery(
        id=make_id(str(path)),
        name=name,
        path=path,
        aircraft_id=aircraft.id,
        aircraft_name=aircraft.name,
        enabled=enabled,
        size_bytes=size,
        file_count=files,
        texture_count=textures,
        modified=modified or path.stat().st_mtime if path.exists() else modified,
        has_objects=has_objects,
        preview=_find_preview(path, top_level, nested, aircraft.primary_acf_stem),
        notes=sorted(notes),
        author=author_match.group(1).strip() if author_match else None,
        tags=tags,
        issues=issues,
    )


def scan_aircraft(path: Path, publisher: str, disabled_dir_name: str) -> Aircraft | None:
    """Build one Aircraft from a folder, or None if it holds no .acf file."""
    try:
        entries = list(os.scandir(path))
    except OSError:
        return None

    acf_files = sorted(Path(e.path) for e in entries if e.is_file() and e.name.lower().endswith(".acf"))
    if not acf_files:
        return None

    primary = pick_primary_acf(acf_files)
    props = parse_acf(primary) if primary else {}

    name = props.get("_name") or path.name
    aircraft = Aircraft(
        id=make_id(str(path)),
        folder_name=path.name,
        path=path,
        publisher=publisher,
        name=name,
        manufacturer=identify_manufacturer(
            name, path.name, props.get("_ICAO"), props.get("_descrip") or ""
        ),
        developer=identify_developer(publisher, name, path.name),
        icao=props.get("_ICAO"),
        author=props.get("_author"),
        description=props.get("_descrip"),
        acf_files=[p.name for p in acf_files],
        primary_acf_stem=primary.stem if primary else "",
    )

    liveries_dir = next(
        (Path(e.path) for e in entries if e.is_dir() and e.name.lower() in LIVERY_DIR_NAMES),
        None,
    )
    aircraft.liveries_dir = liveries_dir or path / "liveries"
    disabled_dir = next(
        (Path(e.path) for e in entries if e.is_dir() and e.name == disabled_dir_name),
        None,
    )

    for directory, enabled in ((liveries_dir, True), (disabled_dir, False)):
        if directory is None:
            continue
        try:
            children = sorted(
                (Path(e.path) for e in os.scandir(directory) if e.is_dir(follow_symlinks=False)),
                key=lambda p: p.name.lower(),
            )
        except OSError as exc:
            aircraft.issues.append(f"Cannot read {directory.name}/: {exc.strerror or exc}")
            continue
        for child in children:
            aircraft.liveries.append(scan_livery(child, aircraft, enabled))

    if liveries_dir is None and disabled_dir is None:
        aircraft.issues.append("No liveries folder - this aircraft has no custom paints")

    names: dict[str, int] = {}
    for livery in aircraft.liveries:
        key = livery.name.lower()
        names[key] = names.get(key, 0) + 1
    for livery in aircraft.liveries:
        if names[livery.name.lower()] > 1:
            livery.issues.append("Another livery on this aircraft has the same name")

    return aircraft


def iter_aircraft_dirs(aircraft_root: Path, max_depth: int = 3):
    """Yield (folder, publisher) for every aircraft folder under Aircraft/.

    Aircraft sit either directly under ``Aircraft/`` or one publisher folder
    deep. Once a folder holds an .acf it is an aircraft and is not descended
    into, which keeps the walk away from liveries and plugin trees.
    """
    stack = [(aircraft_root, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        if any(e.is_file() and e.name.lower().endswith(".acf") for e in entries):
            # The publisher is the folder under Aircraft/ that contains this
            # one. Aircraft sitting directly in Aircraft/ have none.
            parts = current.relative_to(aircraft_root).parts
            yield current, parts[0] if len(parts) > 1 else ""
            continue
        if depth >= max_depth:
            continue
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                stack.append((Path(entry.path), depth + 1))


def scan(root: str | Path, disabled_dir_name: str = DEFAULT_DISABLED_DIR) -> Library:
    """Scan an X-Plane installation and return the full library."""
    started = time.time()
    root_path = Path(root).expanduser()
    library = Library(xplane_path=root_path, version=read_version(root_path))

    aircraft_root = root_path / "Aircraft"
    if not aircraft_root.is_dir():
        library.scanned_at = time.time()
        return library

    found: list[Aircraft] = []
    for folder, publisher in iter_aircraft_dirs(aircraft_root):
        aircraft = scan_aircraft(folder, publisher, disabled_dir_name)
        if aircraft is not None:
            found.append(aircraft)

    # Sorted the way the UI groups them: by manufacturer, then by aircraft.
    # Anything we could not identify sorts last, under "Other".
    library.aircraft = sorted(
        found, key=lambda ac: (ac.manufacturer.lower() or "\uffff", ac.name.lower())
    )
    library.scanned_at = time.time()
    library.scan_seconds = round(time.time() - started, 3)
    return library
