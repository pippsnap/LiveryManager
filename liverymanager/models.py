"""Data model for the livery library.

Everything the UI shows is derived from these three objects. They are plain
dataclasses with ``to_dict`` so the same structures serve the CLI, the JSON
API and the on-disk cache without a second representation.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

#: Texture formats X-Plane loads from a livery folder.
TEXTURE_EXTENSIONS = {".png", ".dds", ".jpg", ".jpeg", ".bmp"}

#: Files that are documentation rather than part of the paint job.
NOTE_EXTENSIONS = {".txt", ".md", ".pdf", ".rtf", ".html"}


def make_id(*parts: str) -> str:
    """Stable short id for a path, used as a handle in the API and UI.

    Paths never travel to the browser as an identifier, which keeps a crafted
    request from reaching a folder outside the library.
    """
    digest = hashlib.sha1("\x00".join(parts).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()[:12]


def human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            precision = 0 if unit == "B" or size >= 100 else 1
            return f"{size:.{precision}f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


@dataclass
class Livery:
    id: str
    name: str
    path: Path
    aircraft_id: str
    aircraft_name: str
    enabled: bool
    size_bytes: int = 0
    file_count: int = 0
    texture_count: int = 0
    modified: float = 0.0
    has_objects: bool = False
    preview: Path | None = None
    notes: list[str] = field(default_factory=list)
    author: str | None = None
    tags: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "path": str(self.path),
            "aircraft_id": self.aircraft_id,
            "aircraft_name": self.aircraft_name,
            "enabled": self.enabled,
            "size_bytes": self.size_bytes,
            "size_human": human_size(self.size_bytes),
            "file_count": self.file_count,
            "texture_count": self.texture_count,
            "modified": self.modified,
            "has_objects": self.has_objects,
            "has_preview": self.preview is not None,
            "notes": self.notes,
            "author": self.author,
            "tags": self.tags,
            "issues": self.issues,
        }


@dataclass
class Aircraft:
    id: str
    folder_name: str
    path: Path
    publisher: str
    name: str
    # Derived, best-effort: who built the aeroplane and who made the add-on.
    # Either can be "" when nothing on disk says. See brands.py.
    manufacturer: str = ""
    developer: str = ""
    icao: str | None = None
    author: str | None = None
    description: str | None = None
    acf_files: list[str] = field(default_factory=list)
    #: Stem of the .acf the metadata came from, used to pick the matching icon.
    primary_acf_stem: str = ""
    liveries: list[Livery] = field(default_factory=list)
    liveries_dir: Path | None = None
    issues: list[str] = field(default_factory=list)

    @property
    def enabled_count(self) -> int:
        return sum(1 for lv in self.liveries if lv.enabled)

    @property
    def disabled_count(self) -> int:
        return sum(1 for lv in self.liveries if not lv.enabled)

    @property
    def size_bytes(self) -> int:
        return sum(lv.size_bytes for lv in self.liveries)

    def to_dict(self, include_liveries: bool = True) -> dict:
        data = {
            "id": self.id,
            "folder_name": self.folder_name,
            "path": str(self.path),
            "publisher": self.publisher,
            "manufacturer": self.manufacturer,
            "developer": self.developer,
            "name": self.name,
            "icao": self.icao,
            "author": self.author,
            "description": self.description,
            "acf_files": self.acf_files,
            "livery_count": len(self.liveries),
            "enabled_count": self.enabled_count,
            "disabled_count": self.disabled_count,
            "size_bytes": self.size_bytes,
            "size_human": human_size(self.size_bytes),
            "issues": self.issues,
        }
        if include_liveries:
            data["liveries"] = [lv.to_dict() for lv in self.liveries]
        return data


@dataclass
class Library:
    xplane_path: Path
    aircraft: list[Aircraft] = field(default_factory=list)
    scanned_at: float = 0.0
    scan_seconds: float = 0.0
    version: str | None = None

    @property
    def liveries(self) -> list[Livery]:
        return [lv for ac in self.aircraft for lv in ac.liveries]

    def livery_by_id(self, livery_id: str) -> Livery | None:
        return next((lv for lv in self.liveries if lv.id == livery_id), None)

    def aircraft_by_id(self, aircraft_id: str) -> Aircraft | None:
        return next((ac for ac in self.aircraft if ac.id == aircraft_id), None)

    def stats(self) -> dict:
        liveries = self.liveries
        return {
            "aircraft": len(self.aircraft),
            "aircraft_with_liveries": sum(1 for ac in self.aircraft if ac.liveries),
            "liveries": len(liveries),
            "enabled": sum(1 for lv in liveries if lv.enabled),
            "disabled": sum(1 for lv in liveries if not lv.enabled),
            "issues": sum(len(lv.issues) for lv in liveries),
            "size_bytes": sum(lv.size_bytes for lv in liveries),
            "size_human": human_size(sum(lv.size_bytes for lv in liveries)),
        }

    def to_dict(self) -> dict:
        return {
            "xplane_path": str(self.xplane_path),
            "version": self.version,
            "scanned_at": self.scanned_at,
            "scan_seconds": self.scan_seconds,
            "stats": self.stats(),
            "aircraft": [ac.to_dict() for ac in self.aircraft],
        }
