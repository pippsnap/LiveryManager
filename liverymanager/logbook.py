"""The pilot's logbook: every flight, tracked from the sim or entered by hand.

One JSON file in the app's data folder, newest flights first. The tracker
writes finished flights here; the user can correct any field afterwards,
add flights flown before the app existed, and export the lot as CSV.
Everything is stored in the units the sim reports (kg, nm, ft, seconds) and
converted only for display.
"""

from __future__ import annotations

import csv
import io
import math
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import data_dir
from .jsonstore import read_json, write_json


class LogbookError(Exception):
    """A request the logbook cannot carry out, worded for the user."""


def logbook_file() -> Path:
    return data_dir() / "logbook.json"


#: Free-text fields and their length limits.
_TEXT = {"flight_number": 12, "callsign": 12, "airline": 60, "registration": 12,
         "aircraft_type": 6, "acf": 120, "route": 2000, "notes": 2000,
         "origin_name": 120, "destination_name": 120, "airframe_id": 32, "ofp_id": 40}
_ICAO = ("origin", "destination", "planned_destination")
_NUMBERS = ("out_at", "off_at", "on_at", "in_at", "block_sec", "air_sec", "distance_nm",
            "planned_distance_nm", "fuel_used_kg", "fuel_out_kg", "fuel_in_kg",
            "planned_fuel_kg", "landing_fpm", "landing_g", "max_alt_ft", "cruise_ft")
_INTS = ("bounces", "touchdowns")
#: What a user may change on a flight already in the book. The measured
#: path is not among them: it is the record of what happened.
EDITABLE = set(_TEXT) | set(_ICAO) | set(_NUMBERS) | {"bounces"}


def clean_icao(value) -> str | None:
    if value in (None, ""):
        return None
    code = re.sub(r"[^A-Za-z0-9]", "", str(value)).upper()[:8]
    return code or None


def _clean(fields: dict) -> dict:
    out: dict = {}
    for key, limit in _TEXT.items():
        if key in fields:
            value = fields[key]
            out[key] = None if value in (None, "") else str(value).strip()[:limit] or None
    for key in _ICAO:
        if key in fields:
            out[key] = clean_icao(fields[key])
    for key in _NUMBERS:
        if key in fields:
            value = fields[key]
            if value in (None, ""):
                out[key] = None
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise LogbookError(f"'{key.replace('_', ' ')}' must be a number.") from None
            if number != number or abs(number) > 1e12:
                raise LogbookError(f"'{key.replace('_', ' ')}' is out of range.")
            out[key] = number
    for key in _INTS:
        if key in fields:
            try:
                out[key] = max(0, min(10_000, int(fields[key] or 0)))
            except (TypeError, ValueError, OverflowError):
                out[key] = 0
    for key in ("origin_pos", "destination_pos"):
        if key in fields:
            out[key] = _point(fields[key])
    if "path" in fields:
        path = fields["path"] if isinstance(fields["path"], list) else []
        out["path"] = [p for p in (_point(q, keep_alt=True) for q in path[:5000]) if p]
    if "joined_airborne" in fields:
        out["joined_airborne"] = bool(fields["joined_airborne"])
    if "acf_icao" in fields:
        out["acf_icao"] = clean_icao(fields["acf_icao"])
    if "tail" in fields:
        out["tail"] = None if not fields["tail"] else str(fields["tail"])[:12]
    return out


def _point(value, keep_alt: bool = False):
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        lat, lon = float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    # NaN and Infinity parse from a request body but cannot be served back
    # as JSON, which would leave the logbook page unable to load.
    if keep_alt and len(value) > 2 and isinstance(value[2], (int, float)) and math.isfinite(value[2]):
        return [lat, lon, value[2]]
    return [lat, lon]


class Logbook:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or logbook_file()
        self._lock = threading.RLock()
        self._flights: list[dict] | None = None

    # --- reading -------------------------------------------------------------

    def _load(self) -> list[dict]:
        """The flights on disk. A file that cannot be read raises: it is
        never taken for an empty logbook, which the next save would write
        over the real one."""
        if self._flights is None:
            raw = read_json(self.path, {}, valid=lambda d: isinstance(d, dict)
                            and isinstance(d.get("flights", []), list))
            flights = raw.get("flights") or []
            self._flights = [f for f in flights if isinstance(f, dict) and f.get("id")]
        return self._flights

    def _commit(self, flights: list[dict]) -> None:
        """Write first, then adopt: a failed write changes nothing."""
        write_json(self.path, {"version": 1, "flights": flights})
        self._flights = flights

    def all(self) -> list[dict]:
        with self._lock:
            flights = [dict(f) for f in self._load()]
        return sorted(flights, key=lambda f: f.get("out_at") or f.get("created_at") or 0, reverse=True)

    def get(self, flight_id: str) -> dict | None:
        with self._lock:
            found = next((f for f in self._load() if f["id"] == flight_id), None)
            return dict(found) if found else None

    # --- writing -------------------------------------------------------------

    def add(self, entry: dict, source: str = "manual") -> dict:
        fields = _clean(entry)
        if not fields.get("origin") and not fields.get("destination"):
            raise LogbookError("A flight needs at least a departure or an arrival airport.")
        flight = {"id": secrets.token_hex(6), "created_at": time.time(),
                  "source": source if source in ("manual", "tracked") else "manual", **fields}
        if flight.get("block_sec") is None and flight.get("out_at") and flight.get("in_at"):
            flight["block_sec"] = max(0.0, flight["in_at"] - flight["out_at"])
        if flight.get("out_at") is None:
            flight["out_at"] = flight["created_at"]
        with self._lock:
            self._commit(self._load() + [flight])
        return dict(flight)

    def update(self, flight_id: str, changes: dict) -> dict:
        fields = _clean({k: v for k, v in changes.items() if k in EDITABLE})
        with self._lock:
            flights = self._load()
            index = next((i for i, f in enumerate(flights) if f["id"] == flight_id), None)
            if index is None:
                raise LogbookError("That flight is not in the logbook.")
            changed = {**flights[index], **fields, "edited_at": time.time()}
            self._commit(flights[:index] + [changed] + flights[index + 1:])
            return dict(changed)

    def delete(self, flight_id: str) -> dict:
        with self._lock:
            flights = self._load()
            found = next((f for f in flights if f["id"] == flight_id), None)
            if found is None:
                raise LogbookError("That flight is not in the logbook.")
            self._commit([f for f in flights if f is not found])
            return found

    # --- summaries -----------------------------------------------------------

    @staticmethod
    def stats(flights: list[dict]) -> dict:
        landings = [f["landing_fpm"] for f in flights if isinstance(f.get("landing_fpm"), (int, float))]
        airports = {f.get(k) for f in flights for k in ("origin", "destination") if f.get(k)}
        last = max((f.get("in_at") or f.get("out_at") or 0 for f in flights), default=0) or None
        return {
            "flights": len(flights),
            "block_sec": sum(f.get("block_sec") or 0 for f in flights),
            "air_sec": sum(f.get("air_sec") or 0 for f in flights),
            "distance_nm": round(sum(f.get("distance_nm") or 0 for f in flights), 1),
            "fuel_used_kg": round(sum(f.get("fuel_used_kg") or 0 for f in flights), 1),
            "avg_landing_fpm": round(sum(landings) / len(landings)) if landings else None,
            "best_landing_fpm": max(landings) if landings else None,
            "airports": len(airports),
            "last_flown": last,
        }

    def to_csv(self) -> str:
        columns = [
            ("Date (UTC)", lambda f: _when(f.get("out_at"), "%Y-%m-%d")),
            ("Flight", lambda f: f.get("flight_number")),
            ("Callsign", lambda f: f.get("callsign")),
            ("From", lambda f: f.get("origin")),
            ("To", lambda f: f.get("destination")),
            ("Type", lambda f: f.get("aircraft_type") or f.get("acf_icao")),
            ("Registration", lambda f: f.get("registration") or f.get("tail")),
            ("Airline", lambda f: f.get("airline")),
            ("Aircraft", lambda f: f.get("acf")),
            ("Block off", lambda f: _when(f.get("out_at"))),
            ("Takeoff", lambda f: _when(f.get("off_at"))),
            ("Landing", lambda f: _when(f.get("on_at"))),
            ("Block on", lambda f: _when(f.get("in_at"))),
            ("Block time", lambda f: _hhmm(f.get("block_sec"))),
            ("Air time", lambda f: _hhmm(f.get("air_sec"))),
            ("Distance (nm)", lambda f: f.get("distance_nm")),
            ("Fuel used (kg)", lambda f: f.get("fuel_used_kg")),
            ("Landing rate (fpm)", lambda f: f.get("landing_fpm")),
            ("Landing G", lambda f: f.get("landing_g")),
            ("Max altitude (ft)", lambda f: f.get("max_alt_ft")),
            ("Source", lambda f: f.get("source")),
            ("Notes", lambda f: f.get("notes")),
        ]
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow([name for name, _ in columns])
        for flight in self.all():
            writer.writerow(["" if (v := get(flight)) is None else _safe_cell(v) for _, get in columns])
        return buffer.getvalue()


def _safe_cell(value):
    """Keep a spreadsheet from running a cell as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _when(ts, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(fmt)


def _hhmm(seconds) -> str:
    if not isinstance(seconds, (int, float)):
        return ""
    minutes = int(round(seconds / 60))
    return f"{minutes // 60}:{minutes % 60:02d}"
