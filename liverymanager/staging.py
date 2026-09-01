"""The holding area between "downloaded" and "installed".

A pack goes through four steps, and nothing touches the X-Plane folder until
the last one:

    copy  ->  extract  ->  identify + match  ->  install

Everything before the install lives under the cache directory, so a pack that
turns out to be broken, misidentified or unwanted is thrown away by deleting a
folder. That is also what makes the risky part testable offline: the whole
pipeline runs against a local file, which is the only kind there is.

Matching a pack to an aircraft is a guess and is presented as one. X-Plane
aircraft have no stable identifier, so the ranking here is a token overlap
between the archive's name and what the scanner knows about each aircraft, and
the caller is expected to confirm it. See docs/XPLANE_LIVERIES.md.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import archive
from .config import cache_dir
from .models import Aircraft, Library, make_id

#: Staged packs older than this are cleaned up on the next scan of the area.
STAGING_TTL_SECONDS = 7 * 24 * 3600

#: Words that appear in nearly every livery pack and say nothing about which
#: aircraft it is for.
_STOPWORDS = {
    "livery", "liveries", "paint", "texture", "textures", "skin", "skins",
    "for", "the", "and", "xp", "xp11", "xp12", "x", "plane", "xplane",
    "v1", "v2", "v3", "version", "final", "new", "pack", "repaint", "by",
}

#: Aeroplane makers. They appear in almost every pack title and in almost every
#: aircraft name, so on their own they match everything and mean nothing.
_GENERIC_MAKERS = {
    "boeing", "airbus", "mcdonnell", "douglas", "embraer", "bombardier",
    "cessna", "piper", "antonov", "tupolev", "ilyushin", "sukhoi", "atr",
    "dash", "canadair", "lockheed", "beechcraft", "cirrus", "diamond",
    "airlines", "airways", "aviation", "air", "international", "cargo",
}


class StagingError(Exception):
    """A staged pack that cannot be produced or found."""


#: Characters no filesystem this app runs on will take in a name.
_UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(candidate: str, fallback: str = "livery.zip") -> str:
    """Reduce a name supplied from outside to something that cannot be a path.

    Everything before the last separator is thrown away rather than cleaned:
    the name only has to identify a file in a folder we just created.
    """
    name = candidate.replace("\\", "/").rsplit("/", 1)[-1]
    name = urllib.parse.unquote(name)
    name = _UNSAFE_FILENAME.sub("_", name).strip().strip(".")
    if not name or name in {".", ".."}:
        return fallback
    return name[:120]


def intake_dir() -> Path:
    """Where an archive handed to the app waits until it has been unpacked."""
    path = cache_dir() / "intake"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Staged:
    """One unpacked pack waiting for the user to confirm where it goes."""

    id: str
    label: str
    folder: Path
    root: Path
    candidates: list[archive.LiveryCandidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    matches: list[dict] = field(default_factory=list)
    source_url: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "candidates": [c.to_dict() for c in self.candidates],
            "notes": self.notes,
            "matches": self.matches,
            "source_url": self.source_url,
            "created_at": self.created_at,
        }

    def candidate(self, name: str | None = None) -> archive.LiveryCandidate:
        if name is None:
            return self.candidates[0]
        found = next((c for c in self.candidates if c.name == name), None)
        if found is None:
            raise StagingError(f"'{name}' is not in that pack any more.")
        return found


# --- matching a pack to an aircraft you own -----------------------------------


def _tokens(text: str) -> set[str]:
    parts = re.split(r"[^a-z0-9]+", text.lower())
    out: set[str] = set()
    for part in parts:
        if len(part) < 2 or part in _STOPWORDS:
            continue
        out.add(part)
        # "a330"/"b738" also match a bare "330"/"738" in a folder name.
        split = re.fullmatch(r"([a-z]+)(\d+)", part)
        if split:
            out.add(split.group(2))
    return out


#: "A330-900_icon11.png", "a321_StdDef_icon11.png", "A330-900_XP11_icon11_thumb"
#: - X-Plane names a livery's picker icon after the .acf it belongs to, so it
#: names the airframe outright. Only the "_icon" tail is matched here; the
#: variant qualifiers in front of it are removed by normalise_airframe, which
#: keeps one place responsible for knowing what a qualifier looks like.
_ICON_SUFFIX = re.compile(r"_icon\d*(?:_thumb)?$", re.I)

#: Variant qualifiers an add-on appends to its .acf files. Stripping them makes
#: "A330-900_XP11_StdDef" and "A330-900" the same airframe, which they are.
# Lookahead rather than \b: an underscore is a word character, so "\b" never
# fires between "_XP11" and the "_StdDef" that follows it.
_ACF_QUALIFIER = re.compile(r"_(?:xp\d+|(?:std|hi)[\s_-]?def|ai)(?=_|$)", re.I)


def normalise_airframe(stem: str) -> str:
    return _ACF_QUALIFIER.sub("", stem).strip("_- ").lower()


def icon_stems(folder: Path) -> set[str]:
    """Airframe names taken from the icon files inside an unpacked livery.

    A livery folder carries one picker icon per airframe it covers, named after
    the .acf: "A330-900_icon11.png" belongs to "A330-900.acf". That is the only
    hard link between a pack and an aeroplane, and a pack called "ITA (EI-HJN)"
    has nothing else to go on.
    """
    names: set[str] = set()
    try:
        for item in folder.rglob("*icon*"):
            if not item.is_file() or not _ICON_SUFFIX.search(item.stem):
                continue
            airframe = normalise_airframe(_ICON_SUFFIX.sub("", item.stem))
            if airframe:
                names.add(airframe)
    except OSError:
        pass
    return names


def icon_hints(folder: Path) -> str:
    """The same names as text, for the token matcher."""
    return " ".join(sorted(icon_stems(folder)))


def _aircraft_tokens(aircraft: Aircraft) -> set[str]:
    fields = [aircraft.name, aircraft.folder_name, aircraft.developer, aircraft.manufacturer]
    if aircraft.icao:
        fields.append(aircraft.icao)
    # The .acf stems matter as much as the display name: the ToLiss A339 is
    # called "A330-941" on screen but ships "A330-900.acf", and a livery for it
    # is named after the .acf, not the screen name.
    fields += [normalise_airframe(Path(acf).stem) for acf in aircraft.acf_files]
    tokens = set()
    for field_value in fields:
        tokens |= _tokens(field_value or "")
    return tokens


def _has_digit(token: str) -> bool:
    return any(character.isdigit() for character in token)


def _type_numbers(tokens: set[str]) -> set[str]:
    """Tokens long enough to be an airframe designation.

    The length floor matters: "787-10" yields a bare "10", which would
    otherwise match a Van's RV-10 as confidently as "a330" matches an A330.
    """
    return {token for token in tokens if _has_digit(token) and len(token) >= 3}


def _is_strong(token: str, aircraft: Aircraft) -> bool:
    """Whether a shared token is evidence, rather than just a common word.

    A type number ("a330", "737", "q4xp", "md82") identifies an airframe. A
    manufacturer's name does not: without this, "China Airlines Boeing 787-9"
    matches a 737 on the word "Boeing" alone.
    """
    if token in _GENERIC_MAKERS:
        return False
    if _has_digit(token):
        return len(token) >= 3
    # The add-on developer is the other reliable signal: "ToLiss", "Zibo",
    # "FlyJSim" name one aeroplane each in practice.
    return token in _tokens(aircraft.developer or "")


def acf_stems(aircraft: Aircraft) -> set[str]:
    """Every airframe this add-on provides, with variant qualifiers removed."""
    stems = {normalise_airframe(Path(acf).stem) for acf in aircraft.acf_files}
    if aircraft.primary_acf_stem:
        stems.add(normalise_airframe(aircraft.primary_acf_stem))
    return {stem for stem in stems if stem}


def rank_aircraft(
    text: str, library: Library, limit: int = 5, airframes: set[str] | None = None
) -> list[dict]:
    """Rank the aircraft you own by how well they match a pack's name.

    `airframes` are names taken from the pack's icon files. When one of those
    is exactly an aircraft's .acf stem the pack was built for that aeroplane -
    that is not a guess, and it is flagged ``exact`` so the caller can act on
    it without asking.
    """
    wanted = _tokens(text)
    named = {normalise_airframe(a) for a in (airframes or set())}
    scored = []
    for aircraft in library.aircraft:
        exact = bool(named & acf_stems(aircraft))
        owned = _aircraft_tokens(aircraft)
        shared = wanted & owned
        if not shared and not exact:
            continue
        strong = {token for token in shared if _is_strong(token, aircraft)}
        if not strong and not exact:
            continue
        # When both sides name a type and the types differ, the developer
        # matching is not enough: a ToLiss A320neo pack is not for a ToLiss
        # A319, however much of the name they share.
        wanted_types, owned_types = _type_numbers(wanted), _type_numbers(owned)
        if not exact and wanted_types and owned_types and not (wanted_types & owned_types):
            continue
        # Longer shared tokens are stronger evidence than short ones: "q4xp"
        # says far more than "737" appearing inside two different folder names.
        score = sum(len(token) for token in shared) / max(len(wanted), 1)
        score += len(strong)
        if exact:
            score += 10
        scored.append(
            {
                "aircraft_id": aircraft.id,
                "aircraft_name": aircraft.name,
                "developer": aircraft.developer,
                "score": round(score, 3),
                "exact": exact,
                "matched": (sorted(named & acf_stems(aircraft)) if exact
                            else sorted(strong) or sorted(shared)),
            }
        )
    return sorted(scored, key=lambda m: m["score"], reverse=True)[:limit]


# --- the staging area ---------------------------------------------------------


class StagingArea:
    """Owns the cache folder that unpacked packs live in."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (cache_dir() / "staging")

    def _folder(self, staged_id: str) -> Path:
        return self.root / staged_id

    @staticmethod
    def _meta_path(folder: Path) -> Path:
        return folder / "meta.json"

    def remember(self, staged: Staged) -> None:
        """Write down what the folder alone cannot say.

        The unpacked tree carries the livery's own name and nothing else: not
        the archive it came from, not the aircraft it was matched to. A pack
        called "ITA (EI-HJN)" names no aeroplane, so without this a restart
        would leave the user to pick the aircraft again by hand.
        """
        try:
            self._meta_path(staged.folder).write_text(
                json.dumps({
                    "label": staged.label,
                    "source_url": staged.source_url,
                    "matches": staged.matches,
                    "created_at": staged.created_at,
                }, indent=1),
                encoding="utf-8",
            )
        except OSError:
            pass  # staging still works, it just forgets across a restart

    @staticmethod
    def _read_meta(folder: Path) -> dict:
        try:
            data = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def add_from_file(self, path: Path, library: Library | None = None, source_url: str = "") -> Staged:
        """Unpack a local archive into staging and work out what is in it."""
        path = Path(path).expanduser()
        if not path.is_file():
            raise StagingError(f"{path} is not a file.")

        staged_id = make_id(str(path), str(time.time()))
        folder = self._folder(staged_id)
        unpack_dir = folder / "unpacked"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            archive.extract(path, unpack_dir)
            found = archive.find_liveries(unpack_dir, fallback_name=_clean_stem(path))
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

        staged = Staged(
            id=staged_id,
            label=path.name,
            folder=folder,
            root=unpack_dir,
            candidates=found.candidates,
            notes=found.notes,
            source_url=source_url,
        )
        if library is not None:
            stems = icon_stems(unpack_dir)
            hint = f"{path.stem} {' '.join(c.name for c in found.candidates)} {' '.join(stems)}"
            staged.matches = rank_aircraft(hint, library, airframes=stems)
        self.remember(staged)
        return staged

    def restore(self, library: Library | None = None) -> list[Staged]:
        """Re-adopt packs left in staging by an earlier run.

        Without this a restart orphans them: the folders stay on disk holding
        hundreds of megabytes, while the app no longer knows they exist.
        """
        found: list[Staged] = []
        if not self.root.is_dir():
            return found
        for folder in sorted(self.root.iterdir()):
            unpacked = folder / "unpacked"
            if not unpacked.is_dir():
                continue
            try:
                liveries = archive.find_liveries(unpacked, fallback_name=folder.name)
            except (archive.ArchiveError, OSError):
                continue
            meta = self._read_meta(folder)
            fallback = liveries.candidates[0].name if liveries.candidates else folder.name
            staged = Staged(
                id=folder.name,
                label=meta.get("label") or fallback,
                folder=folder,
                root=unpacked,
                candidates=liveries.candidates,
                notes=liveries.notes,
                source_url=meta.get("source_url", ""),
                created_at=meta.get("created_at") or folder.stat().st_mtime,
            )
            staged.matches = meta.get("matches") or []
            if not staged.matches and library is not None:
                stems = icon_stems(unpacked)
                hint = (f"{staged.label} {' '.join(c.name for c in liveries.candidates)} "
                        f"{' '.join(stems)}")
                staged.matches = rank_aircraft(hint, library, airframes=stems)
            found.append(staged)
        return found

    def discard(self, staged: Staged) -> None:
        shutil.rmtree(staged.folder, ignore_errors=True)

    def cleanup(self, ttl: float = STAGING_TTL_SECONDS) -> int:
        """Delete staged packs that were never installed. Returns how many."""
        if not self.root.is_dir():
            return 0
        cutoff = time.time() - ttl
        removed = 0
        for folder in self.root.iterdir():
            try:
                if folder.is_dir() and folder.stat().st_mtime < cutoff:
                    shutil.rmtree(folder, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
        return removed


def _clean_stem(path: Path) -> str:
    """A livery name to fall back on when the archive has no folder of its own."""
    stem = re.sub(r"[._-]+", " ", path.stem).strip()
    return stem or "Livery"


__all__ = [
    "Staged",
    "StagingArea",
    "StagingError",
    "intake_dir",
    "rank_aircraft",
    "safe_filename",
]
