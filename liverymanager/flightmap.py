"""The moving map's own facade: sim link, airports, plans and the route.

This is to the map what ``LiveryLibrary`` is to the liveries - the one object
a front end talks to, holding the state the map needs and serialising the
handful of mutations it has. It reads the X-Plane folder (apt.dat, filed
flight plans) and reads the running sim, and writes nothing to either. What
it persists goes in the app's own data folder and nowhere else: the route the
user picked, and any flight plan imported from SimBrief.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable

from .airports import Airport, AirportIndex
from . import fms, simbrief
from .config import data_dir
from .simlink import SimLink


def route_file() -> Path:
    return data_dir() / "route.json"


class FlightMap:
    def __init__(
        self,
        root: Callable[[], Path | None] | Path | None = None,
        mock: bool = False,
        mock_speed: float = 60.0,
        mock_acf: str = "Boeing 737-800",
        mock_engines: int = 2,
        host: str = "127.0.0.1",
        port: int = 8086,
    ) -> None:
        if callable(root):
            self._root = root
        else:
            self._root = lambda: root
        self.link = SimLink(
            host=host, port=port, mock=mock, mock_speed=mock_speed,
            mock_acf=mock_acf, mock_engines=mock_engines,
        )
        self.airports = AirportIndex(self.root)
        self.route: dict[str, str | None] = {"origin": None, "dest": None, "plan": None}
        #: The last SimBrief import, kept so the briefing survives a restart.
        self.brief: simbrief.Briefing | None = simbrief.load()
        self._lock = threading.Lock()
        self._load_route()

    @property
    def root(self) -> Path | None:
        return self._root()

    # --- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        """Connect to the sim and build the airport index in the background.

        Neither is allowed to hold up the UI: apt.dat takes a few seconds to
        read and X-Plane may not even be running yet.
        """
        self.link.start()
        self.airports.root = self.root
        threading.Thread(target=self.airports.load, name="airports", daemon=True).start()

    def stop(self) -> None:
        self.link.stop()

    def status(self) -> dict:
        return {
            "source": "mock" if self.link.mock else "x-plane",
            "connected": self.link.connected,
            "note": self.link.note,
            "airports": self.airports.count,
            "airports_source": self.airports.source,
            "airports_ready": self.airports.loaded,
            # The page says where to put a plan when it cannot find any.
            "plan_folders": [str(folder) for folder in fms.plan_dirs(self.root)],
            "briefing": self.brief.plan_name if self.brief else None,
        }

    # --- what the page draws -------------------------------------------------

    def snapshot(self) -> dict:
        state = self.link.snapshot()
        with self._lock:
            state["route"] = dict(self.route)
        # apt.dat takes seconds to parse, and the page connects immediately.
        # Until this turns true, airport lookups answer from the built-in
        # list and there are no layouts to draw - so the page has to know
        # when to ask again rather than treating the first miss as final.
        state["airportsReady"] = self.airports.loaded
        return state

    def airport(self, icao: str) -> Airport | None:
        return self.airports.get(icao)

    def nearest(self) -> Airport | None:
        state = self.link.snapshot()
        if state["lat"] is None:
            return None
        return self.airports.nearest(state["lat"], state["lon"])

    def layout(self, icao: str) -> dict | None:
        """One airport's runways, pavement, markings and stands.

        Only airports that came out of the sim's apt.dat have one, and only
        once the index has finished loading - before that the map is working
        off the built-in position list, which has no layout to give.
        """
        found = self.airports.layout(icao)
        return found.to_dict() if found else None

    # --- SimBrief ------------------------------------------------------------

    def briefing(self) -> dict | None:
        return self.brief.to_dict() if self.brief else None

    def import_simbrief(self, pilot_id: str) -> dict:
        """Fetch the pilot's latest OFP, file it, and fly it.

        The plan lands in the app's data folder as an ``.fms``, which puts it
        in the same list as anything filed from the sim; setting the route
        from it is then the ordinary path.
        """
        return self.apply_ofp(simbrief.fetch(pilot_id))

    def apply_ofp(self, data: dict) -> dict:
        """File an OFP already fetched, and make its route the one flown."""
        brief = simbrief.briefing(data)
        simbrief.save(brief)
        with self._lock:
            self.brief = brief
        route = self.set_plan(brief.plan_name or "") or self.set_route(
            (brief.origin or {}).get("icao"), (brief.destination or {}).get("icao")
        )
        return {"briefing": brief.to_dict(), "route": route}

    def plans(self) -> list[dict]:
        return [plan.summary() for plan in fms.list_plans(self.root)]

    def plan(self, name: str) -> dict | None:
        plan = fms.read_plan(self.root, name)
        return plan.to_dict() if plan else None

    # --- the route -----------------------------------------------------------

    def set_route(self, origin: str | None, dest: str | None) -> dict:
        route = {"origin": _icao(origin), "dest": _icao(dest), "plan": None}
        return self._store(route)

    def set_plan(self, name: str) -> dict | None:
        """Selecting a filed plan sets the whole route: it carries its own ends."""
        plan = fms.read_plan(self.root, name)
        if plan is None:
            return None
        return self._store({"origin": _icao(plan.adep), "dest": _icao(plan.ades), "plan": plan.name})

    def _store(self, route: dict) -> dict:
        with self._lock:
            self.route = route
            saved = dict(route)
        path = route_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(saved), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass  # A route we cannot save is still a route for this session.
        return saved

    def _load_route(self) -> None:
        try:
            saved = json.loads(route_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(saved, dict):
            self.route = {
                "origin": _icao(saved.get("origin")),
                "dest": _icao(saved.get("dest")),
                "plan": saved.get("plan") or None,
            }


def _icao(value) -> str | None:
    """Four letters, upper case, or nothing. The browser supplies these."""
    if not value:
        return None
    code = "".join(c for c in str(value) if c.isalnum())[:4].upper()
    return code or None
