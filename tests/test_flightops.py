"""The pilot's side of the app: the flight tracker, logbook, fleet and SimBrief.

The tracker is driven by scripted snapshots in the shape ``SimLink.snapshot``
produces, so a whole flight - taxi, takeoff, landing, parking - runs in a few
milliseconds and every number it logs can be checked exactly.
"""

import copy
import json
import threading
import urllib.error
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer

from liverymanager import simbrief
from liverymanager.config import data_dir
from liverymanager.fleet import Fleet, FleetError, guess_airline, guess_registration
from liverymanager.flightmap import FlightMap
from liverymanager.flightops import FlightOps, current_flight_file, mock_dir
from liverymanager.logbook import Logbook, LogbookError
from liverymanager.simlink import _running_engines
from liverymanager.tracker import FlightTracker, haversine_nm, thin
from liverymanager.web.server import Api, Handler

from .support import InstallTestCase
from .test_aptlayout import OFP

ORIGIN = {"icao": "AAAA", "name": "Origin Field", "lat": 47.0, "lon": 8.0}
DEST = {"icao": "BBBB", "name": "Destination Field", "lat": 47.0, "lon": 9.0}


def nearest(lat, lon):
    for field in (ORIGIN, DEST):
        if abs(field["lat"] - lat) < 0.1 and abs(field["lon"] - lon) < 0.1:
            return dict(field)
    return None


class Flight:
    """A scripted aircraft: each call to ``run`` advances sim time a second
    at a time and feeds every sample to the tracker."""

    def __init__(self, tracker, zulu=36000.0):
        self.tracker = tracker
        self.now = 1_000_000.0
        self.s = {
            "connected": True, "stale": False, "paused": False,
            "lat": ORIGIN["lat"], "lon": ORIGIN["lon"], "altFt": 1400.0, "aglFt": 0.0,
            "gsKt": 0.0, "vsFpm": 0.0, "track": 90.0, "onGround": True, "zuluSec": zulu,
            "fuelKg": 10000.0, "parkBrake": 1.0, "engRunning": 2, "gLoad": 1.0,
            "acf": "Airbus A320", "tail": "D-AIBA", "acfIcao": "A320",
        }

    def run(self, seconds, burn=0.0, **changes):
        self.s.update(changes)
        for _ in range(int(seconds)):
            self.now += 1.0
            self.s["zuluSec"] = (self.s["zuluSec"] + 1.0) % 86400
            # Move east at the current ground speed.
            self.s["lon"] += self.s["gsKt"] / 3600.0 / 60.0 / 0.682
            self.s["fuelKg"] -= burn
            self.tracker.update(dict(self.s), self.now)

    def park_at_origin(self):
        self.run(5, gsKt=0.0, parkBrake=1.0)

    def taxi_out(self):
        self.run(120, burn=0.2, gsKt=12.0, parkBrake=0.0)

    def take_off(self):
        self.run(30, burn=1.0, gsKt=140.0)
        self.run(60, burn=1.0, onGround=False, vsFpm=2000.0, altFt=3000.0, aglFt=1600.0, gsKt=200.0)

    def cruise_to_destination(self):
        # Implausibly fast, so the test stays short - but continuous, since a
        # jump is what a reposition in the sim looks like.
        self.s.update(vsFpm=0.0, altFt=30000.0, aglFt=28600.0, gsKt=2400.0)
        while self.s["lon"] < DEST["lon"] - 0.03:
            self.run(1, burn=1.0)
        self.s["gsKt"] = 200.0

    def land(self, fpm=-142.0, g=1.31):
        self.run(20, burn=1.0, vsFpm=-700.0, altFt=1500.0, aglFt=800.0)
        self.run(1, vsFpm=fpm, aglFt=5.0)
        self.run(1, onGround=True, vsFpm=0.0, aglFt=0.0, gLoad=g, gsKt=130.0)
        self.run(20, gLoad=1.0, gsKt=60.0)
        self.run(30, burn=0.2, gsKt=12.0)

    def park(self):
        self.run(30, gsKt=0.0, parkBrake=1.0)


class TrackerTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.logged = []
        self.tracker = FlightTracker(nearest=nearest, on_complete=self._store)
        self.flight = Flight(self.tracker)

    def _store(self, entry):
        self.logged.append(entry)
        return entry

    def fly_whole_flight(self, **landing):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        f.cruise_to_destination()
        f.land(**landing)
        f.park()

    def test_a_gate_to_gate_flight_is_logged_once(self):
        self.fly_whole_flight()
        self.assertEqual(len(self.logged), 1)
        entry = self.logged[0]
        self.assertEqual(entry["origin"], "AAAA")
        self.assertEqual(entry["destination"], "BBBB")
        self.assertEqual(self.tracker.phase, "arrived")
        self.assertFalse(self.tracker.in_flight)

    def test_the_landing_rate_is_the_last_one_seen_in_the_air(self):
        self.fly_whole_flight(fpm=-142.0, g=1.31)
        entry = self.logged[0]
        self.assertEqual(entry["landing_fpm"], -142)
        self.assertEqual(entry["landing_g"], 1.31)
        self.assertEqual(entry["touchdowns"], 1)
        self.assertEqual(entry["bounces"], 0)

    def test_times_fuel_and_distance_are_measured(self):
        self.fly_whole_flight()
        entry = self.logged[0]
        self.assertGreater(entry["block_sec"], entry["air_sec"])
        # Airborne from liftoff to touchdown; this script's sim and wall
        # clocks run together, so the two must agree.
        self.assertAlmostEqual(entry["air_sec"], entry["on_at"] - entry["off_at"], delta=2)
        self.assertGreater(entry["fuel_used_kg"], 100)
        self.assertEqual(entry["fuel_used_kg"], round(entry["fuel_out_kg"] - entry["fuel_in_kg"], 1))
        self.assertGreater(entry["distance_nm"], 0)
        self.assertEqual(entry["max_alt_ft"], 30000)
        self.assertGreaterEqual(len(entry["path"]), 4)
        self.assertLess(entry["out_at"], entry["off_at"])
        self.assertLess(entry["off_at"], entry["on_at"])
        self.assertLess(entry["on_at"], entry["in_at"])

    def test_the_phases_follow_the_flight(self):
        f = self.flight
        f.park_at_origin()
        self.assertEqual(self.tracker.phase, "preflight")
        f.taxi_out()
        self.assertEqual(self.tracker.phase, "taxi_out")
        f.take_off()
        self.assertEqual(self.tracker.phase, "climb")
        f.cruise_to_destination()
        self.assertEqual(self.tracker.phase, "cruise")
        f.run(5, vsFpm=-1500.0, aglFt=12000.0)
        self.assertEqual(self.tracker.phase, "descent")
        f.run(5, vsFpm=-700.0, aglFt=2000.0)
        self.assertEqual(self.tracker.phase, "approach")

    def test_taxiing_out_and_back_is_not_a_flight(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.run(30, gsKt=0.0, parkBrake=1.0)
        self.assertEqual(self.logged, [])
        self.assertFalse(self.tracker.in_flight)
        kinds = [e["kind"] for e in self.tracker.take_events()]
        self.assertIn("discarded", kinds)

    def test_holding_short_does_not_end_the_taxi(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.run(400, gsKt=0.0, parkBrake=0.0, engRunning=2)   # a long wait at the hold
        self.assertEqual(self.tracker.phase, "taxi_out")
        self.assertTrue(self.tracker.in_flight)

    def test_a_stop_on_the_taxiway_after_landing_is_not_an_arrival(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        f.cruise_to_destination()
        f.land()
        f.run(60, gsKt=0.0, parkBrake=0.0, engRunning=2)
        self.assertEqual(self.logged, [])
        f.run(250, gsKt=0.0, parkBrake=0.0, engRunning=2)   # ...but a very long one is
        self.assertEqual(len(self.logged), 1)

    def test_engines_off_counts_as_parked_without_a_brake(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        f.cruise_to_destination()
        f.land()
        f.run(30, gsKt=0.0, parkBrake=None, engRunning=0)
        self.assertEqual(len(self.logged), 1)

    def test_a_bounce_keeps_the_first_touchdown(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        f.cruise_to_destination()
        f.run(10, vsFpm=-700.0, altFt=1500.0, aglFt=800.0)
        f.run(1, vsFpm=-480.0)
        f.run(1, onGround=True, vsFpm=0.0, gsKt=130.0, gLoad=1.9)
        f.run(3, onGround=False, vsFpm=200.0)                # back in the air briefly
        f.run(1, vsFpm=-90.0)
        f.run(1, onGround=True, vsFpm=0.0, gLoad=1.1)
        f.run(20, gsKt=12.0)
        f.park()
        entry = self.logged[0]
        self.assertEqual(entry["landing_fpm"], -480)
        self.assertEqual(entry["bounces"], 1)
        self.assertEqual(entry["touchdowns"], 2)

    def test_a_paused_sim_stops_the_clock(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        before = self.tracker.flight["block_sec"]
        for _ in range(100):                                 # paused: zulu frozen too
            f.now += 1
            self.tracker.update(dict(f.s, paused=True), f.now)
        self.assertEqual(self.tracker.flight["block_sec"], before)

    def test_midnight_does_not_break_the_clock(self):
        tracker = FlightTracker(nearest=nearest, on_complete=self._store)
        f = Flight(tracker, zulu=86400.0 - 30)
        f.park_at_origin()
        f.taxi_out()                                          # crosses 00:00Z
        self.assertAlmostEqual(tracker.flight["block_sec"], 120, delta=2)

    def test_being_moved_in_the_air_discards_the_flight(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        f.s["lat"] += 5.0                                    # 300 nm in one second
        f.run(1)
        self.assertEqual(self.logged, [])
        self.assertFalse(self.tracker.in_flight)

    def test_being_moved_after_landing_still_logs_the_flight(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        f.cruise_to_destination()
        f.land()
        f.s["lat"] -= 5.0
        f.run(1)
        self.assertEqual(len(self.logged), 1)
        self.assertEqual(self.logged[0]["destination"], "BBBB")

    def test_losing_the_sim_keeps_the_flight(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        for _ in range(30):
            self.tracker.update({"connected": False, "lat": None})
        self.assertTrue(self.tracker.in_flight)
        self.assertEqual(self.tracker.phase, "climb")

    def test_the_flight_survives_a_restart(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        saved = json.loads(json.dumps(self.tracker.to_state()))

        tracker = FlightTracker(nearest=nearest, on_complete=self._store)
        tracker.restore(saved)
        self.assertTrue(tracker.in_flight)
        # The app was closed for half an hour and the aircraft flew on:
        # that is continuity, not a reposition.
        f.tracker = tracker
        f.now += 1800
        f.s["lon"] += 1.5
        f.run(1)
        self.assertTrue(tracker.in_flight)
        f.cruise_to_destination()
        f.land()
        f.park()
        self.assertEqual(len(self.logged), 1)

    def test_after_a_restart_a_teleport_is_still_a_reposition(self):
        """Restarting the app must not turn a sim restart into a 2,000 nm leg."""
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        saved = json.loads(json.dumps(self.tracker.to_state()))

        tracker = FlightTracker(nearest=nearest, on_complete=self._store)
        tracker.restore(saved)
        f.tracker = tracker
        f.s["lat"] -= 30.0                       # 1,800 nm away, seconds later
        f.run(1)
        self.assertFalse(tracker.in_flight)
        self.assertEqual(self.logged, [])

    def test_finishing_by_hand_logs_an_airborne_flight(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        self.assertIsNotNone(self.tracker.finish(f.now))
        self.assertEqual(len(self.logged), 1)

    def test_finishing_before_takeoff_discards(self):
        f = self.flight
        f.park_at_origin()
        f.taxi_out()
        self.assertIsNone(self.tracker.finish(f.now))
        self.assertEqual(self.logged, [])

    def test_joining_in_the_air_is_tracked(self):
        f = self.flight
        f.s.update(onGround=False, gsKt=300.0, altFt=20000.0, aglFt=18000.0)
        f.run(3)
        self.assertTrue(self.tracker.in_flight)
        self.assertTrue(self.tracker.flight["joined_airborne"])

    def test_helpers(self):
        self.assertAlmostEqual(haversine_nm(0, 0, 0, 1), 60.0, delta=0.2)
        points = list(range(1000))
        thinned = thin(points, 10)
        self.assertEqual(len(thinned), 10)
        self.assertEqual((thinned[0], thinned[-1]), (0, 999))
        self.assertEqual(_running_engines([1, 1, 0, 1] + [1] * 12, 2), 2)
        self.assertEqual(_running_engines([0] * 16, 2), 0)
        self.assertEqual(_running_engines(1, 2), 1)
        self.assertIsNone(_running_engines(None, 2))


class LogbookTests(InstallTestCase):
    def test_add_update_delete(self):
        book = Logbook()
        flight = book.add({"origin": "lszh", "destination": "omdb", "block_sec": "3600"})
        self.assertEqual(flight["origin"], "LSZH")
        self.assertEqual(flight["block_sec"], 3600.0)
        updated = book.update(flight["id"], {"flight_number": "SWR126", "path": [[0, 0]]})
        self.assertEqual(updated["flight_number"], "SWR126")
        self.assertNotIn("path", updated)                  # the measured path is not editable
        book.delete(flight["id"])
        self.assertEqual(book.all(), [])

    def test_it_survives_a_restart(self):
        Logbook().add({"origin": "LSZH", "destination": "EDDF"})
        self.assertEqual(len(Logbook().all()), 1)
        self.assertTrue((data_dir() / "logbook.json").is_file())

    def test_bad_input_is_refused(self):
        book = Logbook()
        with self.assertRaises(LogbookError):
            book.add({"notes": "no airports"})
        with self.assertRaises(LogbookError):
            book.add({"origin": "LSZH", "block_sec": "an hour"})
        with self.assertRaises(LogbookError):
            book.update("nope", {"notes": "x"})

    def test_stats(self):
        flights = [
            {"block_sec": 3600, "air_sec": 3000, "distance_nm": 300, "fuel_used_kg": 2000,
             "landing_fpm": -100, "origin": "LSZH", "destination": "EDDF"},
            {"block_sec": 1800, "distance_nm": 150, "landing_fpm": -300,
             "origin": "EDDF", "destination": "LSZH"},
        ]
        stats = Logbook.stats(flights)
        self.assertEqual(stats["flights"], 2)
        self.assertEqual(stats["block_sec"], 5400)
        self.assertEqual(stats["distance_nm"], 450)
        self.assertEqual(stats["avg_landing_fpm"], -200)
        self.assertEqual(stats["best_landing_fpm"], -100)
        self.assertEqual(stats["airports"], 2)

    def test_csv_export_defuses_formulas(self):
        book = Logbook()
        book.add({"origin": "LSZH", "destination": "EDDF", "notes": "=HYPERLINK(\"x\")",
                  "block_sec": 5400, "out_at": 1700000000})
        text = book.to_csv()
        self.assertIn("Block time", text.splitlines()[0])
        self.assertIn("1:30", text)
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("2023-11-14", text)

    def test_a_damaged_file_is_set_aside_not_overwritten(self):
        path = data_dir() / "logbook.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        book = Logbook()
        self.assertEqual(book.all(), [])
        book.add({"origin": "LSZH"})
        self.assertTrue(list(path.parent.glob("logbook.corrupt-*.json")))


class FleetTests(InstallTestCase):
    def test_registrations_are_found_in_livery_names(self):
        cases = {
            "Lufthansa D-AIBA": "D-AIBA",
            "[CFM] Swiss HB-JVE (by Painter)": "HB-JVE",
            "Air Malta 9H-SZN": "9H-SZN",
            "Avianca N776AV": "N776AV",
            "Air Canada C-FTJO": "C-FTJO",
            "ANA JA801A": "JA801A",
            "China Eastern B-1234": "B-1234",
            "N737HK (by Painter)": "N737HK",
            "Boeing 737-800 house colours": None,
            "A320-200 Generic": None,
            "Lufthansa": None,
        }
        for name, expected in cases.items():
            self.assertEqual(guess_registration(name), expected, name)

    def test_the_airline_is_what_is_left(self):
        self.assertEqual(guess_airline("[CFM] Lufthansa D-AIBA (by Christoph_T)", "D-AIBA"), "Lufthansa")
        self.assertEqual(guess_airline("Air_Malta 9H-SZN", "9H-SZN"), "Air Malta")

    def test_add_update_activate_delete(self):
        fleet = Fleet()
        frame = fleet.add({"registration": "d-aiba", "type": "a20n", "airline_icao": "dlh"})
        self.assertEqual((frame["registration"], frame["type"], frame["airline_icao"]),
                         ("D-AIBA", "A20N", "DLH"))
        fleet.activate(frame["id"])
        self.assertEqual(Fleet().active_id, frame["id"])
        fleet.update(frame["id"], {"location": "eddf"})
        self.assertEqual(fleet.get(frame["id"])["location"], "EDDF")
        fleet.delete(frame["id"])
        self.assertIsNone(fleet.active_id)

    def test_registrations_are_unique_and_validated(self):
        fleet = Fleet()
        fleet.add({"registration": "HB-JVE"})
        with self.assertRaises(FleetError):
            fleet.add({"registration": "hb-jve"})
        with self.assertRaises(FleetError):
            fleet.add({"registration": "not a reg!"})
        with self.assertRaises(FleetError):
            fleet.add({"registration": "HB-JVF", "type": "TOOLONG"})
        with self.assertRaises(FleetError):
            fleet.add({"registration": "HB-JVG", "aircraft_id": "../../etc"})
        self.assertEqual(fleet.by_registration("HBJVE")["registration"], "HB-JVE")


class FakeLink:
    """The sim link, minus the sim: whatever the test last set."""

    def __init__(self):
        self.state = {"connected": False, "lat": None}

    def snapshot(self):
        return dict(self.state)


class FlightOpsTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.fetches = []
        self.ofp = copy.deepcopy(OFP)
        self.flightmap = FlightMap(root=self.root)
        self.flightmap.airports.load()
        self.flightmap.link = FakeLink()
        self.lib = self.library()
        self.ops = FlightOps(self.lib, self.flightmap, fetch=self._fetch)
        # Fly between two fields the synthetic apt.dat knows.
        self.ops.tracker.nearest = nearest

    def _fetch(self, pilot_id):
        self.fetches.append(pilot_id)
        return copy.deepcopy(self.ofp)

    def fly(self, until=None):
        f = Flight(self.ops.tracker)
        f.tracker = _Through(self.ops)
        steps = [f.park_at_origin, f.taxi_out, f.take_off, f.cruise_to_destination, f.land, f.park]
        for step in steps:
            step()
            if step.__name__ == until:
                break
        return f

    def test_a_logged_flight_carries_the_airframe_and_moves_it(self):
        frame = self.ops.fleet.add({"registration": "D-AIBA", "type": "A20N", "airline": "Lufthansa",
                                    "location": "AAAA"})
        self.ops.fleet.activate(frame["id"])
        self.fly()
        flights = self.ops.logbook.all()
        self.assertEqual(len(flights), 1)
        self.assertEqual(flights[0]["airframe_id"], frame["id"])
        self.assertEqual(flights[0]["registration"], "D-AIBA")
        self.assertEqual(flights[0]["aircraft_type"], "A20N")
        self.assertEqual(self.ops.fleet.get(frame["id"])["location"], "BBBB")
        stats = self.ops.fleet_payload()["airframes"][0]["stats"]
        self.assertEqual(stats["flights"], 1)

    def test_the_simulated_flight_keeps_out_of_the_pilots_records(self):
        frame = self.ops.fleet.add({"registration": "D-AIBA", "location": "AAAA"})
        self.ops.fleet.activate(frame["id"])
        sandbox = FlightOps(self.lib, self.flightmap, fetch=self._fetch, state_dir=mock_dir())
        sandbox.tracker.nearest = nearest
        self.ops = sandbox
        self.fly()
        self.assertEqual(len(sandbox.logbook.all()), 1)
        self.assertEqual(Logbook().all(), [])                       # the real one is untouched
        self.assertEqual(Fleet().get(frame["id"])["location"], "AAAA")
        self.assertFalse(current_flight_file().exists())

    def test_without_a_fleet_the_sim_names_the_aircraft(self):
        self.fly()
        flight = self.ops.logbook.all()[0]
        self.assertEqual(flight["registration"], "D-AIBA")
        self.assertEqual(flight["aircraft_type"], "A320")

    def test_the_flight_in_progress_is_saved(self):
        self.fly(until="take_off")
        saved = json.loads(current_flight_file().read_text(encoding="utf-8"))
        self.assertIsNotNone(saved["flight"])
        again = FlightOps(self.lib, self.flightmap, fetch=self._fetch)
        self.assertTrue(again.tracker.in_flight)

    def test_a_new_plan_on_the_ground_is_applied(self):
        result = self.ops.check_simbrief("123456")
        self.assertTrue(result["applied"])
        self.assertEqual(self.flightmap.route["origin"], "LSZH")
        self.assertEqual(self.lib.config.simbrief_id, "123456")
        # The same plan again is not news.
        self.assertFalse(self.ops.check_simbrief("123456")["new"])

    def test_the_plan_names_the_airframe(self):
        frame = self.ops.fleet.add({"registration": "HB-IJB", "type": "A320"})
        self.ops.check_simbrief("123456")
        self.assertEqual(self.ops.fleet.active_id, frame["id"])

    def test_a_new_plan_waits_for_the_flight_in_progress(self):
        f = self.fly(until="take_off")
        result = self.ops.check_simbrief("123456")
        self.assertFalse(result["applied"])
        self.assertIsNone(self.flightmap.brief)
        self.assertEqual(self.ops.simbrief_state["pending"]["origin"], "LSZH")
        f.cruise_to_destination()
        f.land()
        f.park()
        self.assertEqual(self.flightmap.brief.ofp_id, "abc123")
        self.assertIsNone(self.ops.simbrief_state["pending"])

    def test_importing_by_hand_applies_even_in_flight(self):
        self.fly(until="take_off")
        self.assertTrue(self.ops.check_simbrief("123456", apply_now=True)["applied"])

    def test_the_plan_fills_in_the_logbook(self):
        self.ofp["origin"]["icao_code"] = "AAAA"
        self.ops.check_simbrief("123456")
        self.fly()
        flight = self.ops.logbook.all()[0]
        self.assertEqual(flight["flight_number"], "SWR126")
        self.assertEqual(flight["callsign"], "SWR126")
        self.assertEqual(flight["planned_destination"], "OMDB")
        self.assertEqual(flight["planned_fuel_kg"], 16000.0)

    def test_a_simbrief_failure_is_reported(self):
        def refuse(pilot_id):
            raise simbrief.SimBriefError("No flight plan on file.")
        ops = FlightOps(self.lib, self.flightmap, fetch=refuse)
        with self.assertRaises(simbrief.SimBriefError):
            ops.check_simbrief("123456")
        self.assertEqual(ops.simbrief_status()["error"], "No flight plan on file.")

    def test_a_livery_suggests_an_airframe(self):
        library = self.lib.get()
        livery = next(lv for lv in library.liveries if lv.name == "N737HK (by Painter)")
        suggestion = self.ops.suggest_airframe(livery.id)
        self.assertEqual(suggestion["registration"], "N737HK")
        self.assertEqual(suggestion["type"], "C172")
        frame = self.ops.fleet.add(suggestion)
        view = self.ops.fleet_payload()["airframes"][0]
        self.assertEqual(view["livery_id"], livery.id)
        self.assertEqual(view["id"], frame["id"])

    def test_the_livery_link_survives_disabling_the_livery(self):
        library = self.lib.get()
        livery = next(lv for lv in library.liveries if lv.name == "Blue Stripes")
        self.ops.fleet.add({**self.ops.suggest_airframe(livery.id), "registration": "N12345"})
        self.lib.set_enabled(livery.id, False)
        view = self.ops.fleet_payload()["airframes"][0]
        self.assertIsNotNone(view["livery_id"])
        self.assertNotEqual(view["livery_id"], livery.id)   # the folder moved...
        self.assertFalse(view["livery_enabled"])              # ...and the link followed it

    def test_a_manual_flight_gets_positions_from_apt_dat(self):
        flight = self.ops.add_manual({"origin": "LSZH", "destination": "XHEL", "block_sec": 1800})
        self.assertEqual(flight["source"], "manual")
        self.assertIsNotNone(flight["origin_pos"])
        self.assertIsNotNone(flight["destination_pos"])
        # LSZH's datum to the heliport in the synthetic apt.dat, about 33 nm.
        self.assertAlmostEqual(flight["distance_nm"], 33.3, delta=0.5)


class _Through:
    """Routes the scripted flight through FlightOps.sample, as the loop does."""

    def __init__(self, ops):
        self.ops = ops

    def update(self, state, now):
        self.ops.sample(state, now)


class OpsHttpTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.token = "test-token-value"
        flightmap = FlightMap(root=self.root)
        flightmap.link = FakeLink()
        self.ops = FlightOps(self.library(), flightmap, fetch=lambda pid: copy.deepcopy(OFP))
        api = Api(self.ops.library, threading.Event(), flightmap, self.ops)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, api=api, token=self.token))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, path, body=None, token=True):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data)
        if token:
            request.add_header("X-LM-Token", self.token)
        if data:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                raw = response.read()
                kind = response.headers["Content-Type"]
                return response.status, (json.loads(raw) if "json" in kind else raw.decode("utf-8-sig"))
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read())

    def test_every_new_route_needs_the_token(self):
        for path in ("/api/live", "/api/logbook", "/api/logbook.csv", "/api/fleet",
                     "/api/simbrief", "/api/settings"):
            self.assertEqual(self.call(path, token=False)[0], 403, path)

    def test_the_dashboard_feed(self):
        status, live = self.call("/api/live")
        self.assertEqual(status, 200)
        self.assertEqual(live["tracker"]["phase"], "idle")
        self.assertIn("sim", live)

    def test_fleet_round_trip(self):
        status, payload = self.call("/api/fleet", {"registration": "HB-JVE", "type": "E295"})
        self.assertEqual(status, 200)
        frame_id = payload["airframe"]["id"]
        status, payload = self.call(f"/api/fleet/{frame_id}/activate", {})
        self.assertEqual(payload["active"], frame_id)
        status, payload = self.call(f"/api/fleet/{frame_id}/update", {"type": "nonsense!"})
        self.assertEqual(status, 400)
        status, payload = self.call(f"/api/fleet/{frame_id}/delete", {})
        self.assertEqual(payload["airframes"], [])

    def test_logbook_round_trip_and_export(self):
        status, payload = self.call("/api/logbook", {"origin": "LSZH", "destination": "EDDF",
                                                     "block_sec": 3600})
        self.assertEqual(status, 200)
        self.assertEqual(payload["stats"]["flights"], 1)
        flight_id = payload["flight"]["id"]
        status, payload = self.call(f"/api/logbook/{flight_id}/update", {"flight_number": "LX1070"})
        self.assertEqual(payload["flight"]["flight_number"], "LX1070")
        status, text = self.call("/api/logbook.csv")
        self.assertIn("LX1070", text)
        status, payload = self.call(f"/api/logbook/{flight_id}/delete", {})
        self.assertEqual(payload["stats"]["flights"], 0)

    def test_settings_are_validated_and_saved(self):
        status, payload = self.call("/api/settings", {"simbrief_id": "123456", "simbrief_interval_min": 999,
                                                      "weight_unit": "lbs"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["simbrief_interval_min"], 60)
        self.assertEqual(payload["weight_unit"], "lbs")
        self.assertEqual(self.call("/api/settings", {"weight_unit": "stone"})[0], 400)
        self.assertEqual(self.call("/api/settings", {"simbrief_id": "<script>"})[0], 400)

    def test_simbrief_refresh(self):
        status, payload = self.call("/api/simbrief/refresh", {"pilotId": "123456"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["result"]["applied"])
        self.assertEqual(payload["briefing"]["callsign"], "SWR126")

    def test_finishing_with_no_flight(self):
        status, payload = self.call("/api/flight/finish", {})
        self.assertEqual(status, 200)
        self.assertIsNone(payload["flight"])


class RecordSafetyTests(InstallTestCase):
    """The logbook and fleet are the user's records: a file that cannot be
    read must never pass for an empty one and be saved over."""

    def test_a_locked_logbook_is_not_taken_for_an_empty_one(self):
        from unittest import mock
        book = Logbook()
        book.add({"origin": "LSZH", "destination": "EDDF"})
        fresh = Logbook()
        # What antivirus or a backup tool holding the file looks like on Windows.
        with mock.patch("pathlib.Path.read_bytes", side_effect=PermissionError("in use")):
            with self.assertRaises(OSError):
                fresh.add({"origin": "EDDF", "destination": "LSZH"})
        self.assertEqual(len(Logbook().all()), 1)              # the original is intact
        self.assertEqual(len(fresh.all()), 1)                  # ...and loads once it is released

    def test_a_wrong_shaped_file_is_set_aside(self):
        path = data_dir() / "fleet.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"airframes": "not a list"}', encoding="utf-8")
        Fleet().add({"registration": "HB-JVE"})
        self.assertTrue(list(path.parent.glob("fleet.corrupt-*.json")))

    def test_a_failed_write_changes_nothing(self):
        from unittest import mock
        book = Logbook()
        book.add({"origin": "LSZH"})
        with mock.patch("liverymanager.logbook.write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                book.add({"origin": "EDDF"})
        book.add({"origin": "EGLL"})                            # the failed add must not ride along
        self.assertEqual(sorted(f["origin"] for f in Logbook().all()), ["EGLL", "LSZH"])

    def test_the_previous_version_is_kept(self):
        book = Logbook()
        book.add({"origin": "LSZH"})
        book.add({"origin": "EDDF"})
        backup = json.loads((data_dir() / "logbook.json.bak").read_text(encoding="utf-8"))
        self.assertEqual(len(backup["flights"]), 1)

    def test_the_browser_cannot_choose_the_source_or_store_nan(self):
        flight = Logbook().add({"origin": "LSZH", "source": "tracked" * 1000,
                                "path": [[47, 8, float("nan")], [48, 9, float("inf")]],
                                "bounces": float("inf")}, source="manual")
        self.assertEqual(flight["source"], "manual")
        self.assertEqual(flight["path"], [[47.0, 8.0], [48.0, 9.0]])
        self.assertEqual(flight["bounces"], 0)
        json.dumps(Logbook().all(), allow_nan=False)

    def test_csv_defuses_formula_prefixes(self):
        from liverymanager.logbook import _safe_cell
        for cell in ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1"):
            self.assertEqual(_safe_cell(cell), "'" + cell)
        self.assertEqual(_safe_cell(-150), -150)          # numbers stay numbers

    def test_a_plan_name_never_becomes_a_path(self):
        self.assertEqual(simbrief.plan_name({"icao": "/../../.."}, {"icao": "EDDF"}), "SimBrief XXXX-EDDF")
        self.assertEqual(simbrief.plan_name(None, None), "SimBrief XXXX-XXXX")

    def test_simbrief_redirects_stay_on_simbrief(self):
        handler = simbrief._StayOnSimBrief()
        request = urllib.request.Request(simbrief.OFP_URL)
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", {}, "https://evil.example/x"))
        self.assertIsNotNone(handler.redirect_request(request, None, 302, "Found", {},
                                                      "https://www.simbrief.com/api/xml.fetcher.php"))


class OpsResilienceTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.flightmap = FlightMap(root=self.root)
        self.flightmap.link = FakeLink()
        self.lib = self.library()

    def test_a_damaged_flight_in_progress_starts_afresh(self):
        path = current_flight_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"flight": {"block_sec": "lots"}, "stopped_for": "x"}), encoding="utf-8")
        ops = FlightOps(self.lib, self.flightmap, fetch=lambda pid: OFP)
        self.assertFalse(ops.tracker.in_flight)
        self.assertTrue(any(e["kind"] == "error" for e in ops.take_events()))

    def test_one_bad_sample_does_not_end_tracking(self):
        ops = FlightOps(self.lib, self.flightmap, fetch=lambda pid: OFP)
        calls = []

        def flaky(state=None, now=None):
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("a bad value from the sim")

        ops.sample = flaky
        thread = threading.Thread(target=ops._sample_loop, daemon=True)
        try:
            thread.start()
            for _ in range(60):
                if len(calls) >= 2:
                    break
                threading.Event().wait(0.1)
        finally:
            ops._stop.set()
            thread.join(5)
        self.assertGreaterEqual(len(calls), 2)                   # it kept going
        self.assertTrue(any("bad value" in e["message"] for e in ops.take_events()))

    def test_a_hand_edited_interval_cannot_stop_the_poller(self):
        ops = FlightOps(self.lib, self.flightmap, fetch=lambda pid: OFP)
        self.lib.config.simbrief_interval_min = "soon"
        self.assertEqual(ops._interval_seconds(), 180.0)
        self.lib.config.simbrief_interval_min = 10_000
        self.assertEqual(ops._interval_seconds(), 3600.0)


class LiveSimTests(InstallTestCase):
    """What the app infers from a connected sim."""

    def setUp(self):
        super().setUp()
        self.flightmap = FlightMap(root=self.root)
        self.flightmap.airports.load()
        self.link = FakeLink()
        self.link.connected, self.link.mock = True, False
        self.flightmap.link = self.link

    def test_a_connected_sim_counts_as_running(self):
        """The process check cannot see an X-Plane started from the desktop
        on Windows; the web API answering is proof enough."""
        from liverymanager.actions import ActionError
        api = Api(self.library(), threading.Event(), self.flightmap)
        self.assertTrue(api.state({})["xplane"]["running"])
        with self.assertRaises(ActionError):
            api.launch({})

    def test_parked_the_dashboard_knows_the_field(self):
        ops = FlightOps(self.library(), self.flightmap, fetch=lambda pid: OFP)
        self.link.state = {"connected": True, "lat": 47.46, "lon": 8.55, "onGround": True}
        self.assertEqual(ops.live()["here"]["icao"], "LSZH")
        self.link.state = {"connected": True, "lat": 47.46, "lon": 8.55, "onGround": False}
        self.assertIsNone(ops.live()["here"])


class ModelNameTests(InstallTestCase):
    def test_the_type_code_names_the_model(self):
        from liverymanager.aircraft_types import model_name
        # What the ToLiSs A320neo reports, verified against X-Plane 12.4.4.
        self.assertEqual(model_name("A20N", "ToLiSs A320 Hi Def", "A320 with high fidelity system modelling"),
                         "Airbus A320neo")

    def test_an_unknown_type_falls_back_to_the_add_on_name_without_its_variant(self):
        from liverymanager.aircraft_types import model_name
        self.assertEqual(model_name("ZZZZ", "ToLiSs A319 XP11 Hi Def", "blurb"), "ToLiSs A319")
        self.assertEqual(model_name(None, None, "Cessna Skyhawk"), "Cessna Skyhawk")
        self.assertIsNone(model_name(None, None, None))

    def test_the_snapshot_carries_the_model(self):
        import base64
        from liverymanager.simlink import SimLink
        link = SimLink()
        enc = lambda text: base64.b64encode(text.encode() + b"\0\0").decode()
        link._set({"acf": enc("A320 with high fidelity system modelling"), "acfIcao": enc("A20N"),
                   "acfUiName": enc("ToLiSs A320 Hi Def")})
        self.assertEqual(link.snapshot()["model"], "Airbus A320neo")

    def test_the_mock_reports_the_type_that_goes_with_its_name(self):
        import time
        from liverymanager.simlink import SimLink
        link = SimLink(mock=True, mock_speed=50, mock_acf="Airbus A330-300")
        link.start()
        try:
            for _ in range(50):
                if link.snapshot()["lat"] is not None:
                    break
                time.sleep(0.05)
            state = link.snapshot()
        finally:
            link.stop()
        self.assertEqual(state["acfIcao"], "A333")
        self.assertEqual(state["model"], "Airbus A330-300")


class LiveMapApiTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.flightmap = FlightMap(root=self.root)
        self.flightmap.airports.load()
        self.flightmap.link = FakeLink()
        self.ops = FlightOps(self.library(), self.flightmap, fetch=lambda pid: OFP)
        self.api = Api(self.ops.library, threading.Event(), self.flightmap, self.ops)

    def test_the_airport_under_the_map(self):
        self.assertEqual(self.api.map_near({"lat": ["47.41"], "lon": ["8.51"]})["icao"], "LSZH")
        from liverymanager.actions import ActionError
        for query in ({"lat": ["0"], "lon": ["0"]}, {"lat": ["x"], "lon": ["1"]}, {"lat": ["99"], "lon": ["1"]}):
            with self.assertRaises(ActionError):
                self.api.map_near(query)

    def test_the_track_flown_so_far(self):
        self.assertEqual(self.ops.flight_track(), [])
        f = Flight(_Through(self.ops))
        self.ops.tracker.nearest = nearest
        f.park_at_origin()
        f.taxi_out()
        f.take_off()
        track = self.ops.flight_track()
        self.assertGreaterEqual(len(track), 2)
        self.assertEqual(len(track[0]), 3)           # lat, lon, altitude
