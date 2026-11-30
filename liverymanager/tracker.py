"""Following one flight from gate to gate, from what the sim reports.

This is the logbook's source: it watches the same state the moving map draws
and turns it into a flight - when the aircraft left the stand, took off,
landed and parked, what it burned, how far it went and how hard it touched
down. It is a pure state machine fed one snapshot at a time, so it can be
driven by the live sim, by the mock, or by a test with a list of dicts.

Three decisions shape it:

* **Durations are sim time.** They are measured from the sim's zulu clock,
  so a paused sim stops the clock and time acceleration speeds it up, just as
  it does for the aircraft. Wall-clock time only stamps when things happened.
* **A flight needs a takeoff to be logged.** Taxiing to the runway and back
  is not a flight, and neither is a session the sim drops mid-air.
* **Arrival is parked, not landed.** The flight ends at the stand: stopped,
  with the parking brake set or the engines off. A stop on the taxiway is
  not an arrival; a long stop anywhere eventually is, for aircraft that
  report neither.
"""

from __future__ import annotations

import math
import time
from typing import Callable

#: Phases in the order a normal flight passes through them.
PHASES = (
    "idle", "preflight", "taxi_out", "takeoff", "climb", "cruise",
    "descent", "approach", "landed", "taxi_in", "arrived",
)
AIRBORNE = ("takeoff", "climb", "cruise", "descent", "approach")

#: Moving faster than this on the ground is taxiing - pushback included.
TAXI_START_KT = 3.0
#: Slower than this counts as stopped.
STOPPED_KT = 1.0
#: Stopped and shut down (brake set or engines off) this long is parked.
PARK_DWELL_SEC = 20.0
#: Stopped this long after landing is parked whatever the aircraft reports,
#: for aircraft that expose neither a parking brake nor engine state.
PARK_FALLBACK_SEC = 300.0
#: Off the ground and back on within this long is a bounce, not a new landing.
BOUNCE_SEC = 8.0
#: Below this height above ground after liftoff the phase stays "takeoff".
TAKEOFF_AGL_FT = 1500.0
#: A zulu step bigger than this is the sim's clock being changed, not time
#: passing, and is not counted.
MAX_STEP_SEC = 900.0

#: A track point at least this often, and on any turn sharper than this.
TRACK_EVERY_SEC = 60.0
TRACK_TURN_DEG = 12.0
#: The working track is thinned past this many points; the logbook keeps
#: at most LOG_PATH_POINTS of it.
MAX_TRACK_POINTS = 2000
LOG_PATH_POINTS = 300


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(a))) / 1852.0


def thin(points: list, limit: int) -> list:
    """At most ``limit`` points, evenly spread, always keeping both ends."""
    if len(points) <= limit or limit < 2:
        return list(points)
    step = (len(points) - 1) / (limit - 1)
    return [points[round(i * step)] for i in range(limit)]


def _num(state: dict, key: str, default: float | None = 0.0) -> float | None:
    value = state.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


class FlightTracker:
    """One flight at a time, advanced by :meth:`update`.

    ``nearest(lat, lon)`` names the airport at either end and returns a dict
    with at least ``icao``; ``on_complete(entry)`` receives the finished
    flight and returns what was stored. Both are optional.
    """

    def __init__(
        self,
        nearest: Callable[[float, float], dict | None] | None = None,
        on_complete: Callable[[dict], dict | None] | None = None,
    ) -> None:
        self.nearest = nearest or (lambda lat, lon: None)
        self.on_complete = on_complete or (lambda entry: entry)
        self.phase = "idle"
        self.flight: dict | None = None
        #: The previous usable sample: position, clocks, speeds.
        self.last: dict | None = None
        #: The flight logged most recently, for the dashboard.
        self.last_flight: dict | None = None
        #: Things the user should hear about, handed out once by take_events.
        self.events: list[dict] = []
        self._stopped_for = 0.0
        self._airborne_samples = 0
        #: Set after a restore: the aircraft may have flown on while the app
        #: was closed, so the first jump is continuity, not a reposition.
        self._resumed = False

    # --- the public surface --------------------------------------------------

    @property
    def in_flight(self) -> bool:
        return self.flight is not None

    @property
    def airborne_once(self) -> bool:
        return bool(self.flight and self.flight.get("off_at"))

    def take_events(self) -> list[dict]:
        events, self.events = self.events, []
        return events

    def status(self) -> dict:
        """What the dashboard shows: the phase and the flight so far."""
        flight = self.flight
        out = {"phase": self.phase, "flight": None, "last_flight": self.last_flight}
        if flight:
            out["flight"] = {k: v for k, v in flight.items() if k != "track"}
            out["flight"]["track_points"] = len(flight.get("track") or [])
            fuel_now = flight.get("fuel_now_kg")
            if flight.get("fuel_out_kg") is not None and fuel_now is not None:
                out["flight"]["fuel_used_kg"] = max(0.0, flight["fuel_out_kg"] - fuel_now)
        return out

    def finish(self, now: float | None = None) -> dict | None:
        """End the flight here and log it, if it ever left the ground."""
        if not self.flight:
            return None
        if not self.airborne_once:
            self.discard("Flight discarded: it never took off.")
            return None
        return self._complete(self.last or {}, now or time.time())

    def discard(self, message: str = "Flight discarded.") -> None:
        if self.flight:
            self.events.append({"kind": "discarded", "message": message})
        self.flight = None
        self.phase = "preflight" if self.last else "idle"
        self._stopped_for = 0.0

    def to_state(self) -> dict:
        """Everything needed to pick the flight up again after a restart."""
        return {"phase": self.phase, "flight": self.flight, "last": self.last,
                "last_flight": self.last_flight, "stopped_for": self._stopped_for}

    def restore(self, saved: dict) -> None:
        if not isinstance(saved, dict):
            return
        flight = saved.get("flight")
        self.flight = flight if isinstance(flight, dict) else None
        self.last = saved.get("last") if isinstance(saved.get("last"), dict) else None
        if isinstance(saved.get("last_flight"), dict):
            self.last_flight = saved["last_flight"]
        phase = saved.get("phase")
        self.phase = phase if phase in PHASES else "idle"
        self._stopped_for = float(saved.get("stopped_for") or 0.0)
        self._resumed = self.flight is not None

    # --- advancing -----------------------------------------------------------

    def update(self, s: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if not s.get("connected") or s.get("stale") or s.get("lat") is None:
            if not self.flight:
                self.phase = "idle"
            return                       # a flight survives the sim going quiet
        if s.get("paused"):
            return

        lat, lon = float(s["lat"]), float(s["lon"])
        gs = _num(s, "gsKt")
        on_ground = bool(s.get("onGround"))
        dt = self._step(s, now)
        moved = haversine_nm(self.last["lat"], self.last["lon"], lat, lon) if self.last else 0.0

        if self.last and self._jumped(moved, dt, gs, now):
            self._on_reposition(s, now)
        else:
            if self.flight:
                self._accumulate(s, dt, moved, gs, on_ground)
            self._advance(s, now, dt, gs, on_ground)
        self._resumed = False
        # Snapshot keys, so a flight can be completed from the last sample.
        self.last = {"lat": lat, "lon": lon, "zulu": s.get("zuluSec"), "t": now, "gsKt": gs,
                     "altFt": _num(s, "altFt"), "fuelKg": _num(s, "fuelKg", None),
                     "onGround": on_ground}

    def _step(self, s: dict, now: float) -> float:
        """Sim seconds since the previous sample."""
        if not self.last:
            return 0.0
        zulu, before = s.get("zuluSec"), self.last.get("zulu")
        if isinstance(zulu, (int, float)) and isinstance(before, (int, float)):
            step = (zulu - before) % 86400.0
            if step <= MAX_STEP_SEC:
                return step
        # No sim clock, or it jumped: fall back to a capped wall-clock step.
        return max(0.0, min(now - float(self.last.get("t") or now), 5.0))

    def _jumped(self, moved: float, dt: float, gs: float, now: float) -> bool:
        """Further than the aircraft could have flown: moved in the sim."""
        if moved <= 5.0:
            return False
        if self._resumed:
            # The app was closed for a while and the aircraft may have flown
            # on - but no faster than an airliner, over the time it was gone.
            gone = max(0.0, now - float(self.last.get("t") or now)) / 3600.0
            return moved > 600.0 * gone * 1.2 + 5.0
        reach = max(gs, 600.0 if gs > 40 else gs) * dt / 3600.0 * 2.0 + 3.0
        return moved > reach

    def _on_reposition(self, s: dict, now: float) -> None:
        flight = self.flight
        if flight and flight.get("on_at"):
            # Landed and then moved before parking: the flight still happened.
            self._complete(self.last or s, now)
        elif flight:
            self.discard("Flight discarded: the aircraft was moved in the sim.")
        self.flight = None
        self._stopped_for = 0.0
        self.phase = "preflight" if s.get("onGround") else "idle"

    def _accumulate(self, s: dict, dt: float, moved: float, gs: float, on_ground: bool) -> None:
        flight = self.flight
        flight["block_sec"] = flight.get("block_sec", 0.0) + dt
        if not on_ground:
            flight["air_sec"] = flight.get("air_sec", 0.0) + dt
            flight["max_alt_ft"] = max(flight.get("max_alt_ft") or 0.0, _num(s, "altFt"))
        if gs >= STOPPED_KT or not on_ground:
            flight["distance_nm"] = flight.get("distance_nm", 0.0) + moved
        fuel = _num(s, "fuelKg", None)
        if fuel is not None:
            flight["fuel_now_kg"] = fuel
            if flight.get("fuel_out_kg") is None:
                flight["fuel_out_kg"] = fuel
        self._track(s, dt)

    def _track(self, s: dict, dt: float, force: bool = False) -> None:
        flight = self.flight
        track = flight.setdefault("track", [])
        flight["_since_point"] = flight.get("_since_point", 0.0) + dt
        heading = _num(s, "track")
        turned = abs(((heading - flight.get("_point_track", heading)) + 540) % 360 - 180)
        if not (force or not track or flight["_since_point"] >= TRACK_EVERY_SEC
                or (turned >= TRACK_TURN_DEG and flight["_since_point"] >= 5)):
            return
        track.append([round(float(s["lat"]), 5), round(float(s["lon"]), 5), round(_num(s, "altFt"))])
        flight["_since_point"] = 0.0
        flight["_point_track"] = heading
        if len(track) > MAX_TRACK_POINTS:
            flight["track"] = track[::2] if len(track) % 2 else track[::2] + [track[-1]]

    def _advance(self, s: dict, now: float, dt: float, gs: float, on_ground: bool) -> None:
        self._airborne_samples = 0 if on_ground else self._airborne_samples + 1
        airborne = self._airborne_samples >= 2
        flight = self.flight

        if flight is None:
            if on_ground and gs >= TAXI_START_KT:
                self._begin(s, now, airborne=False)
            elif not on_ground and airborne:
                self._begin(s, now, airborne=True)
            elif on_ground:
                self.phase = "arrived" if self.phase == "arrived" else "preflight"
            return

        phase = self.phase
        if phase == "taxi_out":
            if airborne:
                self._lift_off(s, now)
            elif self._parked(s, dt, gs):
                self.discard("Flight discarded: back on stand without taking off.")
            return

        if phase in AIRBORNE:
            if on_ground:
                self._touch_down(s, now)
                return
            flight["_air_since_touch"] = flight.get("_air_since_touch", 0.0) + dt
            flight["_last_air_vs"] = _num(s, "vsFpm")
            self.phase = self._classify(s, phase)
            return

        if phase in ("landed", "taxi_in"):
            if not on_ground:
                # A bounce or a touch-and-go. Which one is settled by how long
                # it stays up, at the next touchdown.
                flight["_air_since_touch"] = dt
                flight["_last_air_vs"] = _num(s, "vsFpm")
                self.phase = "takeoff"
                return
            g = _num(s, "gLoad", None)
            if phase == "landed":
                if g is not None and flight.get("landing"):
                    landing = flight["landing"]
                    landing["g"] = round(max(landing.get("g") or 0.0, g), 2)
                if gs < 40:
                    self.phase = "taxi_in"
                return
            if self._parked(s, dt, gs):
                self._complete(s, now)

    def _begin(self, s: dict, now: float, airborne: bool) -> None:
        origin = self.nearest(float(s["lat"]), float(s["lon"])) if not airborne else None
        fuel = _num(s, "fuelKg", None)
        self.flight = {
            "out_at": now, "off_at": now if airborne else None, "on_at": None, "in_at": None,
            "origin": origin, "joined_airborne": airborne,
            "acf": s.get("model") or s.get("acf"), "tail": s.get("tail"), "acf_icao": s.get("acfIcao"),
            "block_sec": 0.0, "air_sec": 0.0, "distance_nm": 0.0, "max_alt_ft": 0.0,
            "fuel_out_kg": fuel, "fuel_off_kg": fuel if airborne else None,
            "fuel_now_kg": fuel, "fuel_on_kg": None,
            "landing": None, "touchdowns": 0, "bounces": 0, "track": [],
        }
        self._stopped_for = 0.0
        self._track(s, 0.0, force=True)
        self.phase = self._classify(s, "climb") if airborne else "taxi_out"
        self.events.append({"kind": "started", "message": (
            "Joined a flight already in the air." if airborne else
            f"Flight started{' at ' + origin['icao'] if origin else ''}: taxiing out.")})

    def _lift_off(self, s: dict, now: float) -> None:
        flight = self.flight
        flight["off_at"] = now
        flight["fuel_off_kg"] = _num(s, "fuelKg", None)
        flight["_air_since_touch"] = 0.0
        self._track(s, 0.0, force=True)
        self.phase = "takeoff"
        self.events.append({"kind": "takeoff", "message": "Airborne."})

    def _touch_down(self, s: dict, now: float) -> None:
        flight = self.flight
        flight["touchdowns"] = flight.get("touchdowns", 0) + 1
        vs = flight.get("_last_air_vs")
        if vs is None:
            vs = _num(s, "vsFpm")
        bounced = flight.get("landing") is not None and flight.get("_air_since_touch", 0.0) < BOUNCE_SEC
        if bounced:
            flight["bounces"] = flight.get("bounces", 0) + 1
        else:
            # The rate is the last one seen in the air: by the first sample on
            # the ground the gear has already absorbed it.
            flight["landing"] = {"fpm": round(vs), "g": round(_num(s, "gLoad", 1.0) or 1.0, 2),
                                 "gs_kt": round(_num(s, "gsKt")), "at": now}
            flight["on_at"] = now
            flight["fuel_on_kg"] = _num(s, "fuelKg", None)
            flight["bounces"] = 0
            self.events.append({"kind": "landed", "message": f"Landed at {round(vs)} fpm."})
        self._track(s, 0.0, force=True)
        self.phase = "landed"

    def _parked(self, s: dict, dt: float, gs: float) -> bool:
        if gs >= STOPPED_KT:
            self._stopped_for = 0.0
            return False
        self._stopped_for += dt
        brake = _num(s, "parkBrake", None)
        running = s.get("engRunning")
        shut_down = (brake is not None and brake >= 0.5) or running == 0
        limit = PARK_DWELL_SEC if shut_down else PARK_FALLBACK_SEC
        # Before takeoff only a real shutdown counts: holding short is a stop.
        if self.phase == "taxi_out" and not shut_down:
            return False
        return self._stopped_for >= limit

    @staticmethod
    def _classify(s: dict, phase: str) -> str:
        vs, agl = _num(s, "vsFpm"), _num(s, "aglFt")
        if phase == "takeoff" and agl < TAKEOFF_AGL_FT and vs > -300:
            return "takeoff"
        if vs > 400:
            return "climb"
        if vs < -400:
            return "approach" if agl < 3000 else "descent"
        if phase in ("descent", "approach") and agl < 3000:
            return "approach"
        return "cruise"

    # --- the end of a flight -------------------------------------------------

    def _complete(self, s: dict, now: float) -> dict | None:
        flight = self.flight
        if flight is None:
            return None
        lat, lon = s.get("lat"), s.get("lon")
        destination = self.nearest(float(lat), float(lon)) if lat is not None else None
        fuel_in = _num(s, "fuelKg", None)
        if fuel_in is None:
            fuel_in = flight.get("fuel_now_kg")
        track = list(flight.get("track") or [])
        if lat is not None:
            track.append([round(float(lat), 5), round(float(lon), 5), round(_num(s, "altFt", 0.0) or 0.0)])
        landing = flight.get("landing") or {}
        fuel_out = flight.get("fuel_out_kg")
        origin = flight.get("origin") or {}
        entry = {
            "source": "tracked",
            "origin": origin.get("icao"),
            "origin_name": origin.get("name"),
            "origin_pos": [origin["lat"], origin["lon"]] if "lat" in origin else (track[0][:2] if track else None),
            "destination": (destination or {}).get("icao"),
            "destination_name": (destination or {}).get("name"),
            "destination_pos": ([destination["lat"], destination["lon"]] if destination and "lat" in destination
                                else ([float(lat), float(lon)] if lat is not None else None)),
            "out_at": flight.get("out_at"), "off_at": flight.get("off_at"),
            "on_at": flight.get("on_at"), "in_at": now,
            "block_sec": round(flight.get("block_sec", 0.0)),
            "air_sec": round(flight.get("air_sec", 0.0)),
            "distance_nm": round(flight.get("distance_nm", 0.0), 1),
            "fuel_out_kg": _round(fuel_out), "fuel_in_kg": _round(fuel_in),
            "fuel_used_kg": _round(fuel_out - fuel_in) if fuel_out is not None and fuel_in is not None else None,
            "landing_fpm": landing.get("fpm"), "landing_g": landing.get("g"),
            "bounces": flight.get("bounces", 0), "touchdowns": flight.get("touchdowns", 0),
            "max_alt_ft": round(flight.get("max_alt_ft") or 0.0),
            "acf": flight.get("acf"), "tail": flight.get("tail"), "acf_icao": flight.get("acf_icao"),
            "joined_airborne": bool(flight.get("joined_airborne")),
            "path": thin(track, LOG_PATH_POINTS),
        }
        stored = self.on_complete(entry) or entry
        self.last_flight = {k: v for k, v in stored.items() if k != "path"}
        self.flight = None
        self._stopped_for = 0.0
        self.phase = "arrived"
        where = entry["destination"] or "destination"
        self.events.append({"kind": "logged", "message": f"Arrived at {where}. Flight logged."})
        return stored


def _round(value):
    return None if value is None else round(float(value), 1)
