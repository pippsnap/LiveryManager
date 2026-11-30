"""Flight operations: the tracker, the logbook, the fleet and SimBrief, together.

This is to the pilot's side of the app what ``LiveryLibrary`` is to the
liveries and ``FlightMap`` to the map - the one object the web UI talks to.
It owns two background loops:

* **The sampler** reads the sim state the map already holds, five times a
  second, and feeds it to the flight tracker. A finished flight is filled in
  from the SimBrief plan and the airframe being flown, written to the
  logbook, and the airframe is parked at the destination.
* **The SimBrief poller** fetches the pilot's latest OFP on a timer. A new
  plan is applied straight away on the ground, but never replaces the plan
  of a flight in progress: it waits, and is applied when that flight is
  logged.

Nothing here writes to the X-Plane folder or to the sim. The logbook, the
fleet and the flight in progress live in the app's own data folder.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

from . import simbrief
from .config import data_dir
from .fleet import Fleet, FleetError, guess_airline, guess_registration
from .flightmap import FlightMap
from .jsonstore import read_json, write_json
from .logbook import Logbook, LogbookError, clean_icao
from .tracker import AIRBORNE, FlightTracker, haversine_nm

LBS_TO_KG = 0.45359237
SAMPLE_SECONDS = 0.2
#: The flight in progress is saved this often, and on every phase change.
SAVE_EVERY_SECONDS = 15.0
#: The first SimBrief check after start, so a plan made before the app was
#: opened is there by the time the dashboard is.
FIRST_CHECK_SECONDS = 3.0
#: However the poller is woken - a settings change, say - SimBrief is not
#: asked twice inside this. Only the user's own Check/Import skips it.
MIN_FETCH_GAP_SECONDS = 60.0


def current_flight_file(folder: Path | None = None) -> Path:
    return (folder or data_dir()) / "current-flight.json"


def mock_dir() -> Path:
    """Where the simulated flight logs to, away from the pilot's records."""
    return data_dir() / "mock"


class FlightOps:
    def __init__(
        self,
        library,
        flightmap: FlightMap,
        fetch: Callable[[str], dict] = simbrief.fetch,
        logbook: Logbook | None = None,
        fleet: Fleet | None = None,
        state_dir: Path | None = None,
    ) -> None:
        """``state_dir`` keeps the logbook and the flight in progress apart
        from the pilot's own, and leaves the fleet where it is parked. The
        simulated flight (``--mock``) uses it: trying the map out must not
        put a flight to Dubai in anyone's logbook."""
        self.library = library
        self.flightmap = flightmap
        self.state_dir = state_dir
        self.logbook = logbook or Logbook(state_dir / "logbook.json" if state_dir else None)
        self.fleet = fleet or Fleet()
        self.flight_file = current_flight_file(state_dir)
        self.tracker = FlightTracker(nearest=self._nearest, on_complete=self._log)
        self._fetch = fetch
        self._lock = threading.RLock()
        #: Applying a plan writes the route and the briefing; it happens from
        #: the sampler, the poller and HTTP threads, so one at a time.
        self._ofp_lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []
        self._pending_ofp: dict | None = None
        self.simbrief_state: dict = {"checked_at": None, "error": None, "pending": None,
                                     "fetching": False, "last_new_at": None}
        self.events: list[dict] = []
        self._last_error = ""
        self._failures = 0
        self._here: tuple[float, float, dict | None] | None = None
        self._restore()
        self._saved_phase = self.tracker.phase
        self._saved_at = 0.0

    @property
    def config(self):
        return self.library.config

    def _restore(self) -> None:
        """Pick up the flight in progress. It is only working state: if the
        file cannot be read or makes no sense, start afresh rather than
        refuse to start."""
        try:
            saved = read_json(self.flight_file, {}, valid=lambda d: isinstance(d, dict))
            self.tracker.restore(saved)
            # Exercise it once, so a damaged flight fails here and not in
            # the sampler every 200 ms.
            json.dumps(self.tracker.status())
            float(self.tracker.flight["block_sec"]) if self.tracker.flight else None
        except Exception as exc:                 # noqa: BLE001 - see docstring
            self.tracker = FlightTracker(nearest=self._nearest, on_complete=self._log)
            self.events.append({"kind": "error",
                                "message": f"The saved flight in progress could not be resumed ({exc})."})

    # --- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        for name, target in (("tracker", self._sample_loop), ("simbrief", self._simbrief_loop)):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            self._persist(force=True)

    def _sample_loop(self) -> None:
        """Runs for the whole session. One bad sample must not end tracking
        for every flight after it, so errors are reported and survived."""
        while not self._stop.is_set():
            delay = SAMPLE_SECONDS
            try:
                if self.config.track_flights:
                    self.sample()
                self._last_error = ""
            except Exception as exc:             # noqa: BLE001 - see docstring
                message = f"Flight tracking hit a problem: {exc}"
                if message != self._last_error:
                    self._event("error", message)
                    self._last_error = message
                # A flight that keeps failing is dropped so the next can be
                # tracked; a passing error (a locked file) leaves it be.
                with self._lock:
                    self._failures += 1
                    if self._failures >= 25:
                        self.tracker.discard("Flight discarded after repeated tracking errors.")
                        self.tracker.last = None
                        self.events.extend(self.tracker.take_events())
                        self._failures = 0
                delay = 2.0
            else:
                self._failures = 0
            self._stop.wait(delay)

    def sample(self, state: dict | None = None, now: float | None = None) -> None:
        """Feed one snapshot to the tracker. The loop calls this; so do tests."""
        state = state if state is not None else self.flightmap.link.snapshot()
        with self._lock:
            try:
                self.tracker.update(state, now)
            finally:
                self.events.extend(self.tracker.take_events())
                self._persist()
        # A plan held back during the flight goes in once it is logged.
        if self._pending_ofp is not None and not self.tracker.in_flight:
            self._apply_pending()

    def _persist(self, force: bool = False) -> None:
        phase = self.tracker.phase
        due = time.time() - self._saved_at >= SAVE_EVERY_SECONDS and self.tracker.in_flight
        if not (force or due or phase != self._saved_phase):
            return
        try:
            write_json(self.flight_file, self.tracker.to_state(), backup=False)
        except OSError:
            return                       # the flight is still tracked in memory
        self._saved_phase = phase
        self._saved_at = time.time()

    def take_events(self) -> list[dict]:
        with self._lock:
            events, self.events = self.events, []
        return events

    # --- the flight in progress ----------------------------------------------

    def _nearest(self, lat: float, lon: float) -> dict | None:
        airport = self.flightmap.airports.nearest(lat, lon)
        return airport.to_dict() if airport else None

    def finish_flight(self) -> dict | None:
        with self._lock:
            stored = self.tracker.finish()
            self.events.extend(self.tracker.take_events())
            self._persist(force=True)
        return stored

    def discard_flight(self) -> None:
        with self._lock:
            self.tracker.discard()
            self.events.extend(self.tracker.take_events())
            self._persist(force=True)
        self._apply_pending()

    def current_airframe(self, tail: str | None = None) -> dict | None:
        """The airframe being flown: chosen by the pilot, else the one the
        SimBrief plan names, else the one whose registration the sim reports."""
        active = self.fleet.get(self.fleet.active_id)
        if active:
            return active
        brief = self.flightmap.brief
        return self.fleet.by_registration(brief.registration if brief else None) \
            or self.fleet.by_registration(tail)

    def _log(self, entry: dict) -> dict:
        """Fill a finished flight in from the plan and the airframe, and keep it.

        Runs under the lock, from the tracker.
        """
        brief = self.flightmap.brief
        planned_from = ((brief.origin or {}).get("icao") if brief else None)
        if brief and planned_from and (entry.get("origin") in (None, planned_from)):
            if not entry.get("origin"):
                # Joined in the air: the plan is the only word on where from.
                entry["origin"] = planned_from
                lat, lon = (brief.origin or {}).get("lat"), (brief.origin or {}).get("lon")
                if lat is not None and lon is not None:
                    entry["origin_pos"] = [lat, lon]
            factor = LBS_TO_KG if brief.units == "lbs" else 1.0
            planned_fuel = (brief.fuel or {}).get("enroute_burn")
            entry.update({
                "flight_number": brief.flight_number, "callsign": brief.callsign,
                "route": brief.route, "ofp_id": brief.ofp_id,
                "planned_destination": (brief.destination or {}).get("icao"),
                "planned_distance_nm": brief.distance_nm, "cruise_ft": brief.cruise_ft,
                "planned_fuel_kg": round(planned_fuel * factor, 1) if planned_fuel else None,
            })
        frame = self.current_airframe(entry.get("tail"))
        if frame:
            entry.update({"airframe_id": frame["id"], "registration": frame.get("registration"),
                          "aircraft_type": frame.get("type") or entry.get("acf_icao"),
                          "airline": frame.get("airline")})
        else:
            entry["registration"] = (brief.registration if brief and planned_from == entry.get("origin")
                                     else None) or entry.get("tail")
            entry["aircraft_type"] = entry.get("acf_icao") or (brief.aircraft_type if brief else None)
        try:
            stored = self.logbook.add(entry, source="tracked")
        except (LogbookError, OSError) as exc:
            self.events.append({"kind": "error", "message": f"Could not log the flight: {exc}"})
            return entry
        if frame and stored.get("destination") and self.state_dir is None:
            try:
                self.fleet.move(frame["id"], stored["destination"])
            except (FleetError, OSError):
                pass
        return stored

    # --- SimBrief ------------------------------------------------------------

    def _interval_seconds(self) -> float:
        try:
            minutes = int(self.config.simbrief_interval_min or 3)
        except (TypeError, ValueError):
            minutes = 3                           # a hand-edited config.json
        return max(1, min(60, minutes)) * 60.0

    def _simbrief_loop(self) -> None:
        delay = FIRST_CHECK_SECONDS
        while not self._stop.is_set():
            self._wake.wait(delay)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                checked = self.simbrief_state.get("checked_at") or 0.0
                recent = time.time() - checked < MIN_FETCH_GAP_SECONDS
                if self.config.simbrief_auto and self.config.simbrief_id and not recent:
                    self.check_simbrief()
            except Exception:                    # noqa: BLE001 - outlive one bad fetch
                pass
            delay = self._interval_seconds()

    def poke_simbrief(self) -> None:
        """Re-arm the poller, after the settings changed."""
        self._wake.set()

    def check_simbrief(self, pilot_id: str | None = None, apply_now: bool = False) -> dict:
        """Fetch the latest OFP and apply it if it is new.

        Mid-flight a new plan is held back unless ``apply_now`` - the user
        pressing Import says they mean it; a timer does not.
        """
        ident = (pilot_id or self.config.simbrief_id or "").strip()
        state = self.simbrief_state
        state["fetching"] = True
        try:
            data = self._fetch(ident)
        except simbrief.SimBriefError as exc:
            state.update(error=str(exc), checked_at=time.time())
            raise
        finally:
            state["fetching"] = False
        state.update(error=None, checked_at=time.time())
        if ident and ident != self.config.simbrief_id:
            self.config.simbrief_id = ident
            self.config.save()

        ofp_id = simbrief._text(data, "params", "ofp_id")
        current = self.flightmap.brief.ofp_id if self.flightmap.brief else None
        if ofp_id and ofp_id == current and not apply_now:
            return {"new": False, "applied": False, "briefing": self.flightmap.briefing()}

        with self._ofp_lock:
            return self._consider(data, ofp_id, apply_now)

    def _consider(self, data: dict, ofp_id: str | None, apply_now: bool) -> dict:
        busy = self.tracker.in_flight and (self.tracker.airborne_once or self.tracker.phase in AIRBORNE)
        if busy and not apply_now:
            self._pending_ofp = data
            brief = simbrief.briefing(data)
            self.simbrief_state["pending"] = {"ofp_id": ofp_id, "origin": (brief.origin or {}).get("icao"),
                                "destination": (brief.destination or {}).get("icao"),
                                "flight_number": brief.flight_number}
            self._event("simbrief", f"New SimBrief plan {_pair(brief)} - it will load after this flight.")
            return {"new": True, "applied": False, "briefing": self.flightmap.briefing()}
        return self._apply(data)

    def _apply(self, data: dict) -> dict:
        with self._ofp_lock:
            return self._apply_locked(data)

    def _apply_locked(self, data: dict) -> dict:
        result = self.flightmap.apply_ofp(data)
        self._pending_ofp = None
        self.simbrief_state.update(pending=None, last_new_at=time.time())
        brief = self.flightmap.brief
        frame = self.fleet.by_registration(brief.registration if brief else None)
        if frame:
            self.fleet.activate(frame["id"])
        self._event("simbrief", f"SimBrief plan loaded: {_pair(brief)}"
                    + (f" in {frame['registration']}." if frame else "."))
        return {"new": True, "applied": True, **result}

    def _apply_pending(self) -> None:
        with self._ofp_lock:
            data = self._pending_ofp
            if data is None or self.tracker.in_flight:
                return
            try:
                self._apply(data)
            except Exception as exc:             # noqa: BLE001 - never retry forever
                # Dropped, not retried: this runs on every sample, and a plan
                # that cannot be filed now will not be filed in 200 ms.
                self._pending_ofp = None
                self.simbrief_state["pending"] = None
                self._event("error", f"The waiting SimBrief plan could not be loaded: {exc}")

    def _event(self, kind: str, message: str) -> None:
        with self._lock:
            self.events.append({"kind": kind, "message": message})

    def simbrief_status(self) -> dict:
        return {
            **self.simbrief_state,
            "pilot_id": self.config.simbrief_id,
            "auto": self.config.simbrief_auto,
            "interval_min": self.config.simbrief_interval_min,
            "briefing": self.flightmap.briefing(),
        }

    def flight_track(self) -> list:
        """The points flown so far, for the live map to draw behind the aircraft."""
        with self._lock:
            flight = self.tracker.flight
            return list(flight.get("track") or []) if flight else []

    # --- what the dashboard reads --------------------------------------------

    def _here_airport(self, snap: dict) -> dict | None:
        """The airport the aircraft is at, while it is on the ground. Looked
        up again only after it moves, since the lookup walks every airport."""
        if snap.get("lat") is None or not snap.get("onGround"):
            return None
        lat, lon = snap["lat"], snap["lon"]
        cached = self._here
        if cached and abs(cached[0] - lat) < 0.005 and abs(cached[1] - lon) < 0.005:
            return cached[2]
        found = self._nearest(lat, lon)
        self._here = (lat, lon, found)
        return found

    def live(self) -> dict:
        snap = self.flightmap.link.snapshot()
        with self._lock:
            tracker = self.tracker.status()
        frame = self.current_airframe(snap.get("tail"))
        return {
            "sim": {k: snap.get(k) for k in (
                "connected", "stale", "source", "note", "lat", "lon", "altFt", "aglFt", "gsKt",
                "iasKt", "vsFpm", "hdgTrue", "track", "oatC", "windKt", "windDir", "paused",
                "onGround", "acf", "model", "tail", "acfIcao", "fuelKg", "parkBrake", "engRunning",
                "engines", "zuluSec")},
            "tracking": self.config.track_flights,
            "tracker": tracker,
            "route": self.flightmap.snapshot().get("route"),
            "here": self._here_airport(snap),
            "airframe": self.airframe_view(frame) if frame else None,
            "simbrief": {k: self.simbrief_state.get(k) for k in ("checked_at", "error", "pending", "fetching")},
            "events": self.take_events(),
        }

    # --- the fleet, with what the library and the logbook know -------------

    def _livery_for(self, frame: dict):
        """The livery an airframe points at, found by name in its aircraft."""
        aircraft_id, name = frame.get("aircraft_id"), frame.get("livery_name")
        if not aircraft_id or not self.library.configured:
            return None, None
        try:
            aircraft = self.library.get().aircraft_by_id(aircraft_id)
        except Exception:
            return None, None
        if aircraft is None:
            return None, None
        livery = next((lv for lv in aircraft.liveries if lv.name == name), None) if name else None
        return aircraft, livery

    def airframe_view(self, frame: dict, flights: list[dict] | None = None) -> dict:
        flights = self.logbook.all() if flights is None else flights
        reg = (frame.get("registration") or "").upper()
        own = [f for f in flights if f.get("airframe_id") == frame["id"]
               or (not f.get("airframe_id") and reg and (f.get("registration") or "").upper() == reg)]
        aircraft, livery = self._livery_for(frame)
        view = dict(frame)
        view.update({
            "stats": Logbook.stats(own),
            "recent": [{k: f.get(k) for k in ("id", "origin", "destination", "out_at", "block_sec",
                                              "flight_number", "landing_fpm")} for f in own[:5]],
            "aircraft_name": aircraft.name if aircraft else None,
            "livery_id": livery.id if livery else None,
            "livery_enabled": livery.enabled if livery else None,
            "has_preview": bool(livery and livery.preview),
            "active": frame["id"] == self.fleet.active_id,
        })
        return view

    def fleet_payload(self) -> dict:
        flights = self.logbook.all()
        return {"airframes": [self.airframe_view(a, flights) for a in self.fleet.all()],
                "active": self.fleet.active_id}

    def suggest_airframe(self, livery_id: str) -> dict:
        """A fleet entry filled in from a livery: what its name says."""
        livery = self.library.livery(livery_id)
        aircraft = self.library.get().aircraft_by_id(livery.aircraft_id)
        reg = guess_registration(livery.name)
        return {
            "registration": reg or "",
            "airline": guess_airline(livery.name, reg),
            "type": (aircraft.icao or "").upper()[:4] if aircraft else "",
            "name": aircraft.name if aircraft else "",
            "aircraft_id": livery.aircraft_id,
            "livery_name": livery.name,
            "location": "",
        }

    # --- the logbook ---------------------------------------------------------

    def logbook_payload(self) -> dict:
        flights = self.logbook.all()
        return {"flights": flights, "stats": Logbook.stats(flights)}

    def add_manual(self, fields: dict) -> dict:
        """A flight typed in by hand. Airport positions come from apt.dat so
        it still draws on the map."""
        fields = dict(fields)
        # Positions come from apt.dat, never from the request.
        fields.pop("origin_pos", None)
        fields.pop("destination_pos", None)
        for key in ("origin", "destination"):
            code = clean_icao(fields.get(key))
            airport = self.flightmap.airport(code) if code else None
            if airport:
                fields[f"{key}_pos"] = [airport.lat, airport.lon]
                fields.setdefault(f"{key}_name", airport.name)
        # Without a distance typed in, the great circle is a fair stand-in -
        # and keeps the logbook's totals from ignoring the flight.
        if fields.get("distance_nm") in (None, "") and "origin_pos" in fields and "destination_pos" in fields:
            fields["distance_nm"] = round(haversine_nm(*fields["origin_pos"], *fields["destination_pos"]), 1)
        return self.logbook.add(fields, source="manual")


def _pair(brief) -> str:
    if brief is None:
        return ""
    origin = (brief.origin or {}).get("icao") or "????"
    dest = (brief.destination or {}).get("icao") or "????"
    number = f"{brief.flight_number} " if brief.flight_number else ""
    return f"{number}{origin}-{dest}"
