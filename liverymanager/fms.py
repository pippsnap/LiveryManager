"""X-Plane and SimBrief flight plans (``.fms``, format 1100).

Header lines are ``KEY value``; waypoint rows are
``<type> <ident> <via> <alt_ft> <lat> <lon>`` where type is 1 airport, 2 NDB,
3 VOR, 11 fix and 28 a plain lat/lon point. Only the idents and coordinates
matter to the map - the altitudes are the plan's intent, not what the
aircraft is actually doing.

Plans are read, never written. Nothing here touches the X-Plane folder beyond
listing and reading files in ``Output/FMS plans``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

FMS_TYPES = {1: "airport", 2: "ndb", 3: "vor", 11: "fix", 28: "latlon"}

#: A leg's "via" is either an airway name or one of these placeholders, which
#: mean "direct" and are not worth showing.
_NOT_AIRWAYS = {"DRCT", "ADEP", "ADES"}


@dataclass
class Leg:
    ident: str
    kind: str
    via: str | None
    alt_ft: float | None
    lat: float
    lon: float

    def to_dict(self) -> dict:
        return {"ident": self.ident, "kind": self.kind, "via": self.via,
                "altFt": self.alt_ft, "lat": self.lat, "lon": self.lon}


@dataclass
class Plan:
    name: str = ""
    adep: str | None = None
    ades: str | None = None
    dep_rwy: str | None = None
    des_rwy: str | None = None
    sid: str | None = None
    star: str | None = None
    cycle: str | None = None
    legs: list[Leg] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        """A plan with fewer than two points cannot draw a route."""
        return len(self.legs) >= 2

    def to_dict(self) -> dict:
        return {
            "name": self.name, "adep": self.adep, "ades": self.ades,
            "depRwy": self.dep_rwy, "desRwy": self.des_rwy,
            "sid": self.sid, "star": self.star, "cycle": self.cycle,
            "legs": [leg.to_dict() for leg in self.legs],
        }

    def summary(self) -> dict:
        return {"name": self.name, "adep": self.adep, "ades": self.ades, "legs": len(self.legs)}


def parse(text: str) -> Plan:
    head: dict[str, str] = {}
    legs: list[Leg] = []
    for line in text.splitlines():
        row = line.strip().split()
        if not row:
            continue
        if row[0].isdigit() and len(row) >= 6:
            try:
                lat, lon = float(row[4]), float(row[5])
            except ValueError:
                continue
            try:
                alt = float(row[3])
            except ValueError:
                alt = 0.0
            legs.append(Leg(
                ident=row[1],
                kind=FMS_TYPES.get(int(row[0]), "fix"),
                via=None if row[2] in _NOT_AIRWAYS else row[2],
                alt_ft=alt or None,
                lat=lat,
                lon=lon,
            ))
        elif len(row) >= 2:
            head[row[0].upper()] = " ".join(row[1:])

    return Plan(
        adep=head.get("ADEP") or (legs[0].ident if legs else None),
        ades=head.get("ADES") or (legs[-1].ident if legs else None),
        dep_rwy=head.get("DEPRWY"),
        des_rwy=head.get("DESRWY"),
        sid=head.get("SID"),
        star=head.get("STAR"),
        cycle=head.get("CYCLE"),
        legs=legs,
    )


def plan_dirs(root: Path | None) -> list[Path]:
    """Where a filed plan can be, in the order they are searched.

    X-Plane's own folder first, because that is where the sim and SimBrief's
    downloader write; then the app's data folder; then a ``plans`` folder
    beside wherever the app was started from, which is the easy place to drop
    one while working on a flight.
    """
    from .config import data_dir

    dirs: list[Path] = []
    if root is not None:
        dirs.append(root / "Output" / "FMS plans")
    dirs.append(data_dir() / "plans")
    dirs.append(Path.cwd() / "plans")
    return dirs


def list_plans(root: Path | None) -> list[Plan]:
    """Every readable plan, first directory wins on a name clash."""
    seen: dict[str, Plan] = {}
    for folder in plan_dirs(root):
        try:
            names = sorted(folder.iterdir())
        except OSError:
            continue
        for path in names:
            if path.suffix.lower() != ".fms" or path.stem in seen:
                continue
            plan = _read(path)
            if plan is not None:
                seen[path.stem] = plan
    return sorted(seen.values(), key=lambda p: p.name.lower())


def read_plan(root: Path | None, name: str) -> Plan | None:
    """One plan by name.

    The name comes from the browser, so it is reduced to a bare stem before it
    is joined to a directory: no separators, no traversal, no extension of the
    caller's choosing.
    """
    stem = Path(str(name)).name
    if stem.lower().endswith(".fms"):
        stem = stem[:-4]
    if not stem or stem in {".", ".."}:
        return None
    for folder in plan_dirs(root):
        plan = _read(folder / f"{stem}.fms")
        if plan is not None:
            return plan
    return None


def _read(path: Path) -> Plan | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    plan = parse(text)
    if not plan.usable:
        return None
    plan.name = path.stem
    return plan
