"""Airport layouts read out of apt.dat, and SimBrief flight plans.

The layout tests run against the synthetic apt.dat in ``support`` - one field
with a runway, a pavement ring with a bezier in it, a painted line, a stand
and its metadata. The SimBrief tests never touch the real service: ``fetch``
is pointed at a stub server on localhost.
"""

import json
import threading
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from liverymanager import aptlayout, simbrief
from liverymanager.actions import ActionError
from liverymanager.airports import AirportIndex, apt_dat_for
from liverymanager.flightmap import FlightMap
from liverymanager.web.server import Api

from .support import InstallTestCase


class LayoutParseTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.index = AirportIndex(self.root)
        self.index.load()
        self.layout = self.index.layout("LSZH")

    def test_the_index_records_where_each_airport_sits_in_the_file(self):
        airport = self.index.get("LSZH")
        text = apt_dat_for(self.root).read_bytes()[airport.off:airport.off + airport.size]
        self.assertTrue(text.startswith(b"1    1416"))
        self.assertIn(b"Gate A1", text)
        self.assertNotIn(b"XHEL", text)          # the block stops at the next airport

    def test_a_layout_comes_back_for_an_airport_in_the_file(self):
        self.assertEqual(self.layout.icao, "LSZH")
        self.assertEqual(self.layout.name, "Zurich")
        self.assertEqual(self.layout.elev_ft, 1416.0)

    def test_the_built_in_list_has_no_layout(self):
        """Without an install there are positions but nothing to draw."""
        self.assertIsNone(AirportIndex(None).layout("LSZH"))

    def test_an_unknown_code_has_no_layout(self):
        self.assertIsNone(self.index.layout("ZZZZ"))

    def test_runway_ends_length_and_bearing(self):
        runway = self.layout.runways[0]
        self.assertEqual([end["name"] for end in runway["ends"]], ["16", "34"])
        self.assertEqual(runway["widthM"], 45.0)
        self.assertAlmostEqual(runway["lengthM"], 1342, delta=5)
        # Geometry, not the designator: the fixture's thresholds lie northeast
        # of each other whatever the ends happen to be called.
        self.assertAlmostEqual(runway["bearing"], 34.1, delta=0.5)

    def test_a_runway_gets_four_corners_the_width_apart(self):
        poly = self.layout.runways[0]["poly"]
        self.assertEqual(len(poly), 8)           # four lon/lat pairs
        # The two corners at one threshold straddle it by half the width.
        lon1, lat1, lon2, lat2 = poly[0:4]
        metres = aptlayout._distance(lat1, lon1, lat2, lon2)
        self.assertAlmostEqual(metres, 45.0, delta=1.0)

    def test_a_pavement_ring_closes_and_its_bezier_is_flattened(self):
        ring = self.layout.pavements[0]["rings"][0]
        self.assertEqual(self.layout.pavements[0]["surface"], 1)
        # Four nodes, one of them a curve, so the ring has more points than
        # nodes - and it comes back as flat lon/lat pairs.
        self.assertEqual(len(ring) % 2, 0)
        self.assertGreater(len(ring) // 2, 4)

    def test_markings_are_split_out_by_line_type(self):
        painted = [line for line in self.layout.lines if line["t"] == 1]
        self.assertTrue(painted)
        self.assertTrue(all(len(line["c"]) >= 4 for line in painted))

    def test_a_stand_carries_its_metadata_row(self):
        stand = self.layout.starts[0]
        self.assertEqual(stand["name"], "Gate A1")
        self.assertEqual(stand["kind"], "gate")
        self.assertEqual(stand["size"], "C")
        self.assertEqual(stand["ops"], "airline")
        self.assertIn("SWR", stand["airlines"])

    def test_frequencies_come_back_in_megahertz(self):
        by_kind = {f["kind"]: f["mhz"] for f in self.layout.freqs}
        self.assertEqual(by_kind["TWR"], 118.1)
        self.assertEqual(by_kind["ATIS"], 125.73)

    def test_tower_and_windsocks(self):
        self.assertAlmostEqual(self.layout.tower["lat"], 47.4625, places=4)
        self.assertEqual(len(self.layout.windsocks), 2)      # one sock, lon and lat

    def test_a_helipad_field_gets_its_pad(self):
        pad = self.index.layout("XHEL").helipads[0]
        self.assertEqual(pad["name"], "H1")
        self.assertEqual(len(pad["poly"]), 8)

    def test_the_layout_is_json_serialisable(self):
        json.dumps(self.layout.to_dict())

    def test_layouts_are_reused_rather_than_reparsed(self):
        self.assertIs(self.index.layout("LSZH"), self.index.layout("LSZH"))


class LayoutApiTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.flightmap = FlightMap(root=self.root)
        self.flightmap.airports.load()
        self.api = Api(self.library(), threading.Event(), self.flightmap)

    def test_layout_over_the_api(self):
        layout = self.api.map_layout({"icao": ["lszh"]})
        self.assertEqual(layout["icao"], "LSZH")
        self.assertTrue(layout["runways"])

    def test_an_airport_without_a_layout_is_an_error(self):
        with self.assertRaises(ActionError):
            self.api.map_layout({"icao": ["ZZZZ"]})

    def test_the_state_says_whether_the_airport_index_is_ready(self):
        """apt.dat takes seconds; the page connects at once.

        Without this the page cannot tell "no layout for this field" from
        "not parsed yet", caches the first miss, and never draws the airport.
        """
        fresh = FlightMap(root=self.root)
        self.assertFalse(fresh.snapshot()["airportsReady"])
        self.assertIsNone(fresh.layout("LSZH"))
        fresh.airports.load()
        self.assertTrue(fresh.snapshot()["airportsReady"])
        self.assertIsNotNone(fresh.layout("LSZH"))


#: A cut-down OFP in the shape SimBrief's JSON actually arrives in, empty
#: objects and all - it sends ``{}`` where a value is missing.
OFP = {
    "fetch": {"status": "Success"},
    "params": {"units": "kgs", "ofp_id": "abc123", "airac": "2507", "time_generated": "1700000000"},
    "general": {"icao_airline": "SWR", "flight_number": "126", "route": "KLO2S KLO UN871 DVL",
                "initial_altitude": "36000", "costindex": "35", "route_distance": "1234"},
    "aircraft": {"icaocode": "A320", "name": "Airbus A320", "reg": "HB-IJB"},
    "origin": {"icao_code": "LSZH", "name": "Zurich", "plan_rwy": "16",
               "pos_lat": "47.4647", "pos_long": "8.5492", "elevation": "1416"},
    "destination": {"icao_code": "OMDB", "name": "Dubai", "plan_rwy": "12L",
                    "pos_lat": "25.2528", "pos_long": "55.3644"},
    "alternate": {"icao_code": "OMSJ", "name": "Sharjah"},
    "atc": {"callsign": "SWR126"},
    "times": {"est_time_enroute": "21600", "sched_out": "1700000000"},
    "fuel": {"plan_ramp": "18000", "enroute_burn": "16000", "reserve": {}},
    "weights": {"est_zfw": "58000", "est_tow": "76000", "pax_count": "150"},
    "navlog": {"fix": [
        {"ident": "LSZH", "type": "apt", "pos_lat": "47.4647", "pos_long": "8.5492",
         "via_airway": "DCT", "altitude_feet": "1416", "stage": "GND"},
        {"ident": "KLO", "type": "vor", "pos_lat": "47.4570", "pos_long": "8.5450",
         "via_airway": "UN871", "altitude_feet": "25000", "is_sid_star": "1"},
        {"ident": "OMDB", "type": "apt", "pos_lat": "25.2528", "pos_long": "55.3644",
         "via_airway": "DCT", "altitude_feet": "62"},
    ]},
}


class _Stub(BaseHTTPRequestHandler):
    """Stands in for simbrief.com so no test needs the network."""

    payload = json.dumps(OFP).encode()

    def do_GET(self):  # noqa: N802 - stdlib hook
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *args):
        pass


class SimBriefParseTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.brief = simbrief.briefing(OFP)

    def test_the_headline_figures(self):
        self.assertEqual(self.brief.callsign, "SWR126")
        self.assertEqual(self.brief.aircraft_type, "A320")
        self.assertEqual(self.brief.registration, "HB-IJB")
        self.assertEqual(self.brief.units, "kgs")
        self.assertEqual(self.brief.cruise_ft, 36000)
        self.assertEqual(self.brief.ete_sec, 21600)

    def test_the_route_ends(self):
        self.assertEqual(self.brief.origin["icao"], "LSZH")
        self.assertEqual(self.brief.origin["rwy"], "16")
        self.assertEqual(self.brief.destination["icao"], "OMDB")
        self.assertEqual(self.brief.alternate["icao"], "OMSJ")

    def test_an_empty_object_reads_as_missing_not_as_zero(self):
        """SimBrief sends ``{}`` for a value it has none of."""
        self.assertIsNone(self.brief.fuel["reserve"])
        self.assertEqual(self.brief.fuel["plan_ramp"], 18000)

    def test_the_navlog_becomes_legs(self):
        self.assertEqual([leg["ident"] for leg in self.brief.legs], ["LSZH", "KLO", "OMDB"])
        self.assertEqual(self.brief.legs[0]["kind"], "airport")
        self.assertEqual(self.brief.legs[1]["kind"], "vor")
        self.assertIsNone(self.brief.legs[0]["via"])       # DCT is not an airway
        self.assertEqual(self.brief.legs[1]["via"], "UN871")

    def test_the_plan_round_trips_through_the_fms_format(self):
        from liverymanager import fms

        plan = fms.parse(simbrief.to_fms(self.brief))
        self.assertEqual(plan.adep, "LSZH")
        self.assertEqual(plan.ades, "OMDB")
        self.assertEqual(plan.dep_rwy, "RW16")
        self.assertEqual(plan.des_rwy, "RW12L")
        self.assertEqual(len(plan.legs), 3)
        self.assertAlmostEqual(plan.legs[1].lat, 47.457, places=4)

    def test_saving_files_the_plan_where_the_map_looks_for_plans(self):
        from liverymanager import fms

        path = simbrief.save(self.brief)
        self.assertEqual(path.parent, simbrief.plans_dir())
        self.assertIn(path.parent, fms.plan_dirs(self.root))
        self.assertEqual(fms.read_plan(self.root, path.stem).ades, "OMDB")

    def test_a_second_import_replaces_the_plan_it_wrote_before(self):
        first = simbrief.save(self.brief)
        second = simbrief.save(simbrief.briefing(OFP))
        self.assertEqual(first, second)

    def test_it_steps_aside_from_a_plan_it_did_not_write(self):
        simbrief.plans_dir().mkdir(parents=True, exist_ok=True)
        mine = simbrief.plans_dir() / f"{simbrief.plan_name(self.brief.origin, self.brief.destination)}.fms"
        mine.write_text("I\n1100 Version\nADEP EGLL\n", encoding="utf-8")
        written = simbrief.save(self.brief)
        self.assertNotEqual(written, mine)
        self.assertIn("EGLL", mine.read_text(encoding="utf-8"))

    def test_the_briefing_survives_a_restart(self):
        simbrief.save(self.brief)
        self.assertEqual(simbrief.load().callsign, "SWR126")

    def test_no_briefing_saved_is_not_an_error(self):
        self.assertIsNone(simbrief.load())


class SimBriefFetchTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = simbrief.OFP_URL
        simbrief.OFP_URL = f"http://127.0.0.1:{self.httpd.server_address[1]}/api"

    def tearDown(self):
        simbrief.OFP_URL = self.url
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def test_an_empty_pilot_id_never_leaves_the_machine(self):
        with self.assertRaises(simbrief.SimBriefError):
            simbrief.fetch("")

    def test_a_fetched_ofp_becomes_a_route(self):
        flightmap = FlightMap(root=self.root)
        flightmap.airports.load()
        result = flightmap.import_simbrief("123456")
        self.assertEqual(result["route"]["origin"], "LSZH")
        self.assertEqual(result["route"]["dest"], "OMDB")
        self.assertEqual(result["briefing"]["callsign"], "SWR126")
        self.assertEqual(flightmap.status()["briefing"], result["route"]["plan"])

    def test_the_pilot_id_is_remembered_after_a_successful_import(self):
        flightmap = FlightMap(root=self.root)
        flightmap.airports.load()
        api = Api(self.library(), threading.Event(), flightmap)
        api.map_simbrief({"pilotId": "123456"})
        self.assertEqual(api.library.config.simbrief_id, "123456")
        # ...and is then the default, so it is typed once.
        self.assertEqual(api.map_briefing({})["pilotId"], "123456")


class SimBriefErrorTests(InstallTestCase):
    """SimBrief reports its refusals in the body, with a 400 on the wire."""

    def _serve(self, status, body):
        payload = json.dumps(body).encode()

        class Refuse(BaseHTTPRequestHandler):
            def do_GET(inner):  # noqa: N805 - stdlib hook
                inner.send_response(status)
                inner.send_header("Content-Type", "application/json")
                inner.send_header("Content-Length", str(len(payload)))
                inner.end_headers()
                inner.wfile.write(payload)

            def log_message(inner, *args):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        original = simbrief.OFP_URL
        simbrief.OFP_URL = f"http://127.0.0.1:{httpd.server_address[1]}/api"
        self.addCleanup(lambda: setattr(simbrief, "OFP_URL", original))

    def test_an_unknown_pilot_id_is_reported_as_simbrief_put_it(self):
        self._serve(400, {"fetch": {"status": "Error: Unknown UserID"}})
        with self.assertRaises(simbrief.SimBriefError) as caught:
            simbrief.fetch("999999999")
        self.assertIn("Unknown UserID", str(caught.exception))

    def test_no_plan_on_file_says_what_to_do_about_it(self):
        self._serve(400, {"fetch": {"status": "Error: No flight plan on file"}})
        with self.assertRaises(simbrief.SimBriefError) as caught:
            simbrief.fetch("123456")
        self.assertIn("simbrief.com", str(caught.exception))

    def test_an_ofp_without_a_navlog_is_refused(self):
        self._serve(200, {"fetch": {"status": "Success"}, "general": {}})
        with self.assertRaises(simbrief.SimBriefError):
            simbrief.fetch("123456")

    def test_an_unreachable_service_is_a_message_not_a_traceback(self):
        simbrief_url = simbrief.OFP_URL
        simbrief.OFP_URL = "http://127.0.0.1:1/api"        # nothing listens there
        self.addCleanup(lambda: setattr(simbrief, "OFP_URL", simbrief_url))
        with self.assertRaises(simbrief.SimBriefError):
            simbrief.fetch("123456", timeout=2)
