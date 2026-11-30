"""SimBrief flight plans, fetched by pilot ID.

SimBrief hands out the last OFP a pilot generated as JSON from one public
endpoint - no key, no login, just the numeric pilot ID printed on the SimBrief
account page. That is the whole integration: fetch it, keep the briefing
figures for the strip, and write the route out as an ``.fms`` so the rest of
the map treats it exactly like a plan filed from the sim.

The file is written into the app's own data folder, never into the X-Plane
folder - the map reads the sim and does not write to it (see CLAUDE.md). A
plan there is picked up by ``fms.list_plans`` like any other.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .config import data_dir

#: The public OFP endpoint. Both a numeric pilot ID and a SimBrief username
#: work; the ID is what the account page shows, so it is what we ask for.
OFP_URL = "https://www.simbrief.com/api/xml.fetcher.php"

#: SimBrief hosts, for the same reason a browser checks one: the URL is built
#: here, but a redirect is not, and an OFP is not worth following anywhere.
_HOSTS = ("www.simbrief.com", "simbrief.com")

_TIMEOUT = 20.0

#: SimBrief's waypoint types, in the vocabulary ``fms`` already uses.
_KINDS = {"apt": "airport", "vor": "vor", "ndb": "ndb", "wpt": "fix", "ltlg": "latlon"}

#: ...and back out to the numeric type an ``.fms`` row starts with.
_FMS_CODES = {"airport": 1, "ndb": 2, "vor": 3, "fix": 11, "latlon": 28}

#: Written into every plan this module produces, so a re-import overwrites the
#: file it wrote last time and never someone else's plan of the same name.
MARKER = "SIMBRIEF"


class SimBriefError(Exception):
    """Something the user can act on: a bad ID, no plan on file, no network."""


def briefing_file() -> Path:
    return data_dir() / "simbrief.json"


def plans_dir() -> Path:
    return data_dir() / "plans"


# --- fetching ---------------------------------------------------------------

class _StayOnSimBrief(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only within SimBrief. The poller fetches on a timer,
    so a response that points elsewhere is refused, not chased."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = urllib.parse.urlparse(newurl).hostname or ""
        if host not in _HOSTS:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_StayOnSimBrief)


def fetch(pilot_id: str, timeout: float = _TIMEOUT) -> dict:
    """The pilot's latest OFP as SimBrief's own JSON.

    ``pilot_id`` is the numeric ID from the SimBrief account page; anything
    else is sent as a username, which SimBrief also accepts.
    """
    ident = (pilot_id or "").strip()
    if not ident:
        raise SimBriefError("Enter your SimBrief pilot ID.")
    key = "userid" if ident.isdigit() else "username"
    url = f"{OFP_URL}?{urllib.parse.urlencode({key: ident, 'json': '1'})}"

    request = urllib.request.Request(url, headers={"User-Agent": "LiveryManager"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read(20_000_000)
    except urllib.error.HTTPError as exc:
        # SimBrief answers 400 with the reason in the body, which is more
        # useful than the status line.
        with exc:
            try:
                raw = exc.read(1_000_000)
            except OSError:
                raise SimBriefError(f"SimBrief refused the request ({exc.code}).") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise SimBriefError("Could not reach SimBrief. Check the network.") from exc

    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise SimBriefError("SimBrief sent something that is not a flight plan.") from exc
    if not isinstance(data, dict):
        raise SimBriefError("SimBrief sent something that is not a flight plan.")

    status = str(_get(data, "fetch", "status") or "")
    if status.lower().startswith("error"):
        message = status.split(":", 1)[-1].strip()
        if "no flight plan" in message.lower():
            raise SimBriefError("No flight plan on file. Generate one on simbrief.com first.")
        raise SimBriefError(message or "SimBrief could not find that pilot ID.")
    if not _fixes(data):
        raise SimBriefError("That OFP has no navlog to draw.")
    return data


# --- reading the OFP --------------------------------------------------------

def _get(data, *path):
    """Walk a path of keys, treating SimBrief's empty ``{}`` as missing.

    The API returns an empty object rather than null for a field it has no
    value for, so every read has to allow for it.
    """
    node = data
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    if isinstance(node, dict) and not node:
        return None
    if isinstance(node, str) and not node.strip():
        return None
    return node


def _num(data, *path) -> float | None:
    value = _get(data, *path)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _text(data, *path) -> str | None:
    value = _get(data, *path)
    if value is None or isinstance(value, (dict, list)):
        return None
    return str(value).strip() or None


def _fixes(data: dict) -> list[dict]:
    """The navlog, which SimBrief collapses to a bare object for a one-leg plan."""
    fix = _get(data, "navlog", "fix")
    if isinstance(fix, dict):
        return [fix]
    if isinstance(fix, list):
        return [f for f in fix if isinstance(f, dict)]
    return []


def _airport(data: dict, key: str) -> dict | None:
    node = _get(data, key)
    if isinstance(node, list):                 # SimBrief lists multiple alternates
        node = node[0] if node else None
    if not isinstance(node, dict):
        return None
    icao = _text(node, "icao_code")
    if not icao:
        return None
    return {
        "icao": icao,
        "iata": _text(node, "iata_code"),
        "name": _text(node, "name"),
        "rwy": _text(node, "plan_rwy"),
        "elevFt": _num(node, "elevation"),
        "lat": _num(node, "pos_lat"),
        "lon": _num(node, "pos_long"),
        "metar": _text(node, "metar"),
    }


@dataclass
class Briefing:
    """The OFP reduced to what the map shows, plus the legs it draws."""

    ofp_id: str | None = None
    generated: float | None = None
    airac: str | None = None
    units: str = "kgs"
    callsign: str | None = None
    flight_number: str | None = None
    aircraft: str | None = None
    aircraft_type: str | None = None
    registration: str | None = None
    origin: dict | None = None
    destination: dict | None = None
    alternate: dict | None = None
    route: str | None = None
    cruise_ft: float | None = None
    cost_index: str | None = None
    distance_nm: float | None = None
    ete_sec: float | None = None
    fuel: dict = field(default_factory=dict)
    weights: dict = field(default_factory=dict)
    times: dict = field(default_factory=dict)
    plan_name: str | None = None
    legs: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ofpId": self.ofp_id, "generated": self.generated, "airac": self.airac,
            "units": self.units, "callsign": self.callsign, "flightNumber": self.flight_number,
            "aircraft": self.aircraft, "aircraftType": self.aircraft_type,
            "registration": self.registration, "origin": self.origin,
            "destination": self.destination, "alternate": self.alternate,
            "route": self.route, "cruiseFt": self.cruise_ft, "costIndex": self.cost_index,
            "distanceNm": self.distance_nm, "eteSec": self.ete_sec,
            "fuel": self.fuel, "weights": self.weights, "times": self.times,
            "planName": self.plan_name, "legs": self.legs,
        }


def briefing(data: dict) -> Briefing:
    """Pull the numbers off an OFP. Anything missing simply stays None."""
    airline = _text(data, "general", "icao_airline") or ""
    number = _text(data, "general", "flight_number") or ""
    origin = _airport(data, "origin")
    dest = _airport(data, "destination")

    legs: list[dict] = []
    for fix in _fixes(data):
        lat, lon = _num(fix, "pos_lat"), _num(fix, "pos_long")
        ident = _text(fix, "ident")
        if lat is None or lon is None or not ident:
            continue
        via = _text(fix, "via_airway")
        legs.append({
            "ident": ident,
            "kind": _KINDS.get((_text(fix, "type") or "").lower(), "fix"),
            "via": None if via in (None, "DCT", "DIRECT") else via,
            "altFt": _num(fix, "altitude_feet"),
            "lat": lat, "lon": lon,
            "name": _text(fix, "name"),
            "stage": _text(fix, "stage"),
            "isProc": str(_get(fix, "is_sid_star") or "0") == "1",
            "windDir": _num(fix, "wind_dir"), "windSpd": _num(fix, "wind_spd"),
            "oat": _num(fix, "oat"), "mach": _num(fix, "mach"),
            "timeTotalSec": _num(fix, "time_total"),
            "fuelRemaining": _num(fix, "fuel_plan_onboard"),
        })

    units = (_text(data, "params", "units") or "kgs").lower()
    fuel_keys = ("taxi", "enroute_burn", "contingency", "alternate_burn", "reserve",
                 "etops", "extra", "min_takeoff", "plan_takeoff", "plan_ramp",
                 "plan_landing", "avg_fuel_flow")
    weight_keys = ("oew", "pax_count", "bag_weight", "cargo", "payload", "est_zfw",
                   "est_tow", "est_ldw", "max_zfw", "max_tow", "max_ldw")
    time_keys = ("sched_out", "sched_off", "sched_on", "sched_in", "est_out", "est_off",
                 "est_on", "est_in", "taxi_out", "taxi_in", "endurance", "sched_block")

    return Briefing(
        ofp_id=_text(data, "params", "ofp_id"),
        generated=_num(data, "params", "time_generated"),
        airac=_text(data, "params", "airac"),
        units="lbs" if units.startswith("lb") else "kgs",
        callsign=_text(data, "atc", "callsign") or ((airline + number) or None),
        flight_number=(f"{airline}{number}" if number else None),
        aircraft=_text(data, "aircraft", "name"),
        aircraft_type=_text(data, "aircraft", "icaocode"),
        registration=_text(data, "aircraft", "reg"),
        origin=origin, destination=dest, alternate=_airport(data, "alternate"),
        route=_text(data, "general", "route"),
        cruise_ft=_num(data, "general", "initial_altitude"),
        cost_index=_text(data, "general", "costindex"),
        distance_nm=_num(data, "general", "route_distance"),
        ete_sec=_num(data, "times", "est_time_enroute"),
        fuel={key: _num(data, "fuel", key) for key in fuel_keys},
        weights={key: _num(data, "weights", key) for key in weight_keys},
        times={key: _num(data, "times", key) for key in time_keys},
        plan_name=plan_name(origin, dest),
        legs=legs,
    )


def _code(airport: dict | None) -> str:
    """An airport code fit for a file name. It comes off the network, so
    anything but 3-4 letters and digits is replaced, never used in a path."""
    code = str((airport or {}).get("icao") or "").upper()
    return code if re.fullmatch(r"[A-Z0-9]{3,4}", code) else "XXXX"


def plan_name(origin: dict | None, dest: dict | None) -> str:
    return f"SimBrief {_code(origin)}-{_code(dest)}"


# --- writing the plan out ---------------------------------------------------

def to_fms(brief: Briefing) -> str:
    """The briefing's route as an X-Plane flight plan, format 1100.

    Same layout the sim writes, so ``fms.parse`` reads it back unchanged and
    the file is usable in X-Plane if the user copies it across themselves.
    """
    adep = (brief.origin or {}).get("icao") or (brief.legs[0]["ident"] if brief.legs else "")
    ades = (brief.destination or {}).get("icao") or (brief.legs[-1]["ident"] if brief.legs else "")
    rows = ["I", "1100 Version", f"{MARKER} {brief.ofp_id or ''}".rstrip(),
            f"CYCLE {brief.airac or ''}".rstrip(), f"ADEP {adep}", f"ADES {ades}"]
    dep_rwy = (brief.origin or {}).get("rwy")
    des_rwy = (brief.destination or {}).get("rwy")
    if dep_rwy:
        rows.append(f"DEPRWY RW{dep_rwy}")
    if des_rwy:
        rows.append(f"DESRWY RW{des_rwy}")
    rows.append(f"NUMENR {len(brief.legs)}")
    for leg in brief.legs:
        code = _FMS_CODES.get(leg["kind"], 11)
        via = leg["via"] or "DRCT"
        alt = leg["altFt"] or 0.0
        rows.append(f"{code} {leg['ident']} {via} {alt:.6f} {leg['lat']:.6f} {leg['lon']:.6f}")
    return "\n".join(rows) + "\n"


def _target(name: str) -> Path:
    """Where to write ``name``, stepping aside from a plan we did not write.

    Re-importing the same city pair should replace the file the last import
    left, and never a plan the user filed themselves - so a name already
    taken by someone else's plan is stepped over rather than overwritten.
    """
    folder = plans_dir()
    for attempt in range(1, 100):
        candidate = folder / (f"{name}.fms" if attempt == 1 else f"{name} {attempt}.fms")
        if candidate.is_dir():
            continue
        try:
            if MARKER in candidate.read_text(encoding="utf-8", errors="replace")[:400]:
                return candidate          # ours from a previous import; replace it
        except OSError:
            return candidate              # missing, or unreadable and about to be replaced
    return folder / f"{name} {id(name)}.fms"


def save(brief: Briefing) -> Path:
    """Write the plan and the briefing into the app's data folder."""
    from .jsonstore import write_text

    plans_dir().mkdir(parents=True, exist_ok=True)
    path = _target(brief.plan_name or "SimBrief")
    write_text(path, to_fms(brief))
    brief.plan_name = path.stem
    write_text(briefing_file(), json.dumps(brief.to_dict()))
    return path


def load() -> Briefing | None:
    """The briefing from the last import, so it survives a restart."""
    try:
        raw = json.loads(briefing_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    brief = Briefing()
    mapping = {
        "ofpId": "ofp_id", "generated": "generated", "airac": "airac", "units": "units",
        "callsign": "callsign", "flightNumber": "flight_number", "aircraft": "aircraft",
        "aircraftType": "aircraft_type", "registration": "registration", "origin": "origin",
        "destination": "destination", "alternate": "alternate", "route": "route",
        "cruiseFt": "cruise_ft", "costIndex": "cost_index", "distanceNm": "distance_nm",
        "eteSec": "ete_sec", "fuel": "fuel", "weights": "weights", "times": "times",
        "planName": "plan_name", "legs": "legs",
    }
    for key, attr in mapping.items():
        if key in raw:
            setattr(brief, attr, raw[key])
    return brief
