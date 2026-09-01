"""Unpacking a downloaded livery pack, safely.

Nothing in an archive is trusted. Entry names are checked before a single byte
is written, and the extraction happens in a staging folder that is validated
afterwards; only then does ``actions.install_from_dir`` move anything into the
X-Plane folder.

What is refused, and why:

* absolute paths, ``..`` components and Windows drive letters — the classic
  zip-slip, which would let an archive write outside the folder we chose;
* symlinks, hardlinks and device nodes — a link can point anywhere, and a
  livery has no use for one;
* more than ``MAX_ENTRIES`` files or ``MAX_UNPACKED_BYTES`` unpacked — a small
  archive that expands to fill the disk is otherwise a two-line attack.

Zip and tar are handled by the standard library. RAR and 7z are common for
livery packs and stdlib cannot read them, so an external ``unrar``/``7z`` is
used when one is installed and the archive is listed before it is extracted.
Without those tools the app still runs; it just says which tool to install.
"""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .models import TEXTURE_EXTENSIONS

MAX_ENTRIES = 20_000
MAX_UNPACKED_BYTES = 8 * 1024**3
#: Below this an archive is too small for its ratio to mean anything.
_RATIO_FLOOR_BYTES = 4 * 1024**2
_MAX_RATIO = 200

ZIP_SUFFIXES = {".zip"}
TAR_SUFFIXES = {".tar", ".gz", ".tgz", ".bz2", ".xz", ".tbz", ".txz"}
RAR_SUFFIXES = {".rar"}
SEVENZIP_SUFFIXES = {".7z"}

#: Folders X-Plane expects *inside* a livery. They are never a livery of their
#: own, however many textures they hold. See docs/XPLANE_LIVERIES.md.
_LIVERY_SUBFOLDERS = {"objects", "cockpit"}

#: At or below this, loose images beside a livery folder are packaging - a
#: screenshot or two - rather than a livery in their own right.
_WRAPPER_MAX_LOOSE_TEXTURES = 2

#: Junk that archives from Windows and macOS carry around.
_JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini", "__macosx"}


class ArchiveError(Exception):
    """A refused or unreadable archive, with a message meant for the user."""


@dataclass
class LiveryCandidate:
    """A folder inside an unpacked archive that looks like one livery."""

    path: Path
    name: str
    texture_count: int = 0
    file_count: int = 0
    size_bytes: int = 0
    has_objects: bool = False

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "texture_count": self.texture_count,
            "file_count": self.file_count,
            "size_bytes": self.size_bytes,
            "has_objects": self.has_objects,
        }


@dataclass
class Unpacked:
    """The result of extracting an archive into staging."""

    root: Path
    candidates: list[LiveryCandidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "candidates": [c.to_dict() for c in self.candidates],
            "notes": self.notes,
        }


# --- entry name checking ------------------------------------------------------


def _reject_name(name: str) -> str | None:
    """Return why an archive entry name is unsafe, or None if it is fine."""
    cleaned = name.replace("\\", "/")
    if not cleaned or cleaned in {".", "./"}:
        return None
    if cleaned.startswith("/"):
        return f"'{name}' is an absolute path"
    if len(cleaned) > 1 and cleaned[1] == ":":
        return f"'{name}' carries a drive letter"
    parts = PurePosixPath(cleaned).parts
    if any(part == ".." for part in parts):
        return f"'{name}' points outside the archive"
    return None


def _check_plan(names: list[str], total_bytes: int, archive_size: int) -> None:
    """Validate the whole entry list before writing anything."""
    if len(names) > MAX_ENTRIES:
        raise ArchiveError(f"That archive holds {len(names)} files, more than the {MAX_ENTRIES} allowed.")
    for name in names:
        problem = _reject_name(name)
        if problem:
            raise ArchiveError(f"Refusing to unpack: {problem}.")
    if total_bytes > MAX_UNPACKED_BYTES:
        raise ArchiveError(
            f"That archive unpacks to {total_bytes // 1024**3} GB, over the "
            f"{MAX_UNPACKED_BYTES // 1024**3} GB limit."
        )
    if (
        archive_size
        and total_bytes > _RATIO_FLOOR_BYTES
        and total_bytes / archive_size > _MAX_RATIO
    ):
        raise ArchiveError(
            f"That archive expands {total_bytes // max(archive_size, 1)}x, which is not a livery."
        )


# --- per-format extraction ----------------------------------------------------


def _extract_zip(path: Path, dest: Path) -> None:
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        _check_plan([i.filename for i in infos], sum(i.file_size for i in infos), path.stat().st_size)
        for info in infos:
            # The upper 16 bits of external_attr are the Unix mode; 0xA000 is a
            # symlink, which zipfile would happily write as a real one.
            if (info.external_attr >> 16) & 0xF000 == 0xA000:
                raise ArchiveError(f"Refusing to unpack: '{info.filename}' is a symlink.")
        zf.extractall(dest)


def _extract_tar(path: Path, dest: Path) -> None:
    with tarfile.open(path) as tf:
        members = tf.getmembers()
        _check_plan([m.name for m in members], sum(m.size for m in members), path.stat().st_size)
        for member in members:
            if not (member.isfile() or member.isdir()):
                raise ArchiveError(
                    f"Refusing to unpack: '{member.name}' is a link or device, not a file."
                )
        # filter="data" strips absolute paths, links and odd permissions. It
        # arrived in 3.12 and is the default from 3.14, so ask for it explicitly
        # where it exists and rely on the checks above where it does not.
        try:
            tf.extractall(dest, filter="data")
        except TypeError:
            tf.extractall(dest)


def _external_tool(suffix: str) -> tuple[str, list[str], list[str]]:
    """Return (binary, list-args, extract-args) for a format stdlib cannot read."""
    if suffix in SEVENZIP_SUFFIXES:
        for binary in ("7z", "7za", "7zz"):
            if shutil.which(binary):
                return binary, ["l", "-slt", "-ba"], ["x", "-y", "-bd"]
        raise ArchiveError("That is a .7z archive. Install '7z' (p7zip) to unpack it.")
    for binary, list_args, extract_args in (
        ("unrar", ["lb"], ["x", "-y", "-o-"]),
        ("7z", ["l", "-slt", "-ba"], ["x", "-y", "-bd"]),
        ("bsdtar", ["-tf"], ["-xf"]),
    ):
        if shutil.which(binary):
            return binary, list_args, extract_args
    raise ArchiveError("That is a .rar archive. Install 'unrar' or '7z' to unpack it.")


def _run(command: list[str], cwd: Path | None = None) -> str:
    try:
        done = subprocess.run(
            command, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=600
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ArchiveError(f"Could not run {command[0]}: {exc}.") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        raise ArchiveError(f"{command[0]} failed: {detail[-1] if detail else done.returncode}.")
    return done.stdout


def _listed_names(binary: str, output: str) -> list[str]:
    if binary.startswith("7z"):
        return [line[6:].strip() for line in output.splitlines() if line.startswith("Path = ")]
    return [line.strip() for line in output.splitlines() if line.strip()]


def _extract_external(path: Path, dest: Path) -> None:
    binary, list_args, extract_args = _external_tool(path.suffix.lower())
    names = _listed_names(binary, _run([binary, *list_args, str(path)]))
    # Sizes are not worth parsing out of three different listing formats; the
    # names are the security-relevant part and the disk usage is checked after.
    _check_plan(names, 0, path.stat().st_size)
    if binary == "bsdtar":
        _run([binary, *extract_args, str(path), "-C", str(dest)])
    else:
        _run([binary, *extract_args, str(path)], cwd=dest)


def _verify_extracted(dest: Path) -> int:
    """Confirm after the fact that nothing escaped, and total what landed."""
    root = dest.resolve()
    total = 0
    for item in dest.rglob("*"):
        if item.is_symlink():
            item.unlink()
            continue
        resolved = item.resolve()
        if root not in resolved.parents:
            raise ArchiveError(f"Refusing to continue: '{item.name}' was written outside the staging folder.")
        if item.is_file():
            total += item.stat().st_size
            if total > MAX_UNPACKED_BYTES:
                raise ArchiveError("That archive unpacked to more than the size limit.")
    return total


def extract(path: Path, dest: Path) -> Path:
    """Unpack `path` into `dest`, refusing anything unsafe. Returns `dest`."""
    if not path.is_file():
        raise ArchiveError(f"'{path.name}' is not a file.")
    dest.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()

    if suffix in ZIP_SUFFIXES or zipfile.is_zipfile(path):
        _extract_zip(path, dest)
    elif suffix in TAR_SUFFIXES and tarfile.is_tarfile(path):
        _extract_tar(path, dest)
    elif suffix in RAR_SUFFIXES or suffix in SEVENZIP_SUFFIXES:
        _extract_external(path, dest)
    else:
        raise ArchiveError(f"'{path.name}' is not an archive LiveryManager can read.")

    _verify_extracted(dest)
    return dest


# --- finding the livery inside what we unpacked -------------------------------


def _is_junk(name: str) -> bool:
    return name.lower() in _JUNK_NAMES or name.startswith("._")


def _count_textures(folder: Path) -> int:
    """Texture files sitting directly in `folder`, not in its subfolders."""
    return sum(
        1
        for child in folder.iterdir()
        if child.is_file() and child.suffix.lower() in TEXTURE_EXTENSIONS and not _is_junk(child.name)
    )


def _directly_holds_textures(folder: Path) -> bool:
    return any(
        child.is_file() and child.suffix.lower() in TEXTURE_EXTENSIONS and not _is_junk(child.name)
        for child in folder.iterdir()
    )


def _measure(folder: Path) -> LiveryCandidate:
    textures = files = size = 0
    has_objects = False
    for item in folder.rglob("*"):
        if _is_junk(item.name):
            continue
        if item.is_dir():
            has_objects = has_objects or item.name.lower() == "objects"
            continue
        if item.is_file():
            files += 1
            size += item.stat().st_size
            suffix = item.suffix.lower()
            if suffix in TEXTURE_EXTENSIONS:
                textures += 1
            elif suffix == ".obj":
                has_objects = True
    return LiveryCandidate(
        path=folder,
        name=folder.name,
        texture_count=textures,
        file_count=files,
        size_bytes=size,
        has_objects=has_objects,
    )


def find_liveries(root: Path, fallback_name: str = "livery") -> Unpacked:
    """Work out which folders in an unpacked archive are liveries.

    Handles the three shapes a livery pack arrives in: the textures sit at the
    top of the archive, they sit one folder down (the case that silently breaks
    a paint when someone copies the wrapper folder instead of its contents), or
    the archive holds several liveries side by side.
    """
    holders: list[Path] = []
    for folder in [root, *(p for p in root.rglob("*") if p.is_dir())]:
        if _is_junk(folder.name):
            continue
        try:
            if _directly_holds_textures(folder):
                holders.append(folder)
        except OSError:
            continue

    # Keep only the shallowest: textures in <livery>/objects/ belong to <livery>.
    roots = [f for f in holders if not any(other in f.parents for other in holders)]

    # ...except when the shallow one is only a wrapper. Packs routinely ship a
    # screenshot beside the livery folder ("ITA_a.jpg" next to "ITA (EI-HJN)/"),
    # and counting that as a texture would swallow the whole archive into one
    # nameless livery. A handful of loose files next to a folder full of them
    # is packaging, not a paint job.
    unwrapped: list[Path] = []
    for folder in roots:
        inside = [
            h for h in holders
            if folder in h.parents
            and not _LIVERY_SUBFOLDERS & {part.lower() for part in h.relative_to(folder).parts}
        ]
        promotable = [h for h in inside if not any(o in h.parents for o in inside)]
        if promotable and _count_textures(folder) <= _WRAPPER_MAX_LOOSE_TEXTURES:
            unwrapped.extend(promotable)
        else:
            unwrapped.append(folder)
    roots = unwrapped

    notes: list[str] = []
    if not roots:
        raise ArchiveError(
            "No textures found in that archive, so there is no livery in it to install."
        )

    candidates = [_measure(folder) for folder in roots]
    for candidate in candidates:
        if candidate.path == root:
            candidate.name = fallback_name
            notes.append("The archive had no folder of its own; using the file name.")
    if len(candidates) > 1:
        notes.append(f"The archive holds {len(candidates)} liveries.")
    return Unpacked(root=root, candidates=sorted(candidates, key=lambda c: c.name.lower()), notes=notes)


__all__ = [
    "ArchiveError",
    "LiveryCandidate",
    "MAX_ENTRIES",
    "MAX_UNPACKED_BYTES",
    "Unpacked",
    "extract",
    "find_liveries",
]
