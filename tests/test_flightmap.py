"""The moving map: apt.dat, flight plans, the sim link and its web routes."""

import json
import struct
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from liverymanager import fms
from liverymanager.actions import ActionError
from liverymanager.airports import AirportIndex, apt_dat_for, cache_file, parse_apt_dat
from liverymanager.flightmap import FlightMap, route_file
from liverymanager.simlink import SimLink, _decode_string
from liverymanager.web.server import Api, Handler
from liverymanager.wsclient import OP_CLOSE, OP_PING, OP_TEXT, WebSocket, WebSocketError

from .support import InstallTestCase


class AirportTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.apt = apt_dat_for(self.root)

    def test_finds_the_global_airport_file(self):
        self.assertIsNotNone(self.apt)
        self.assertEqual(self.apt.name, "apt.dat")

    def test_no_install_has_no_airport_file(self):
        self.assertIsNone(apt_dat_for(None))

    def test_runway_thresholds_are_averaged(self):
        zurich = parse_apt_dat(self.apt)["LSZH"]
        self.assertAlmostEqual(zurich.lat, 47.465, places=5)
        self.assertAlmostEqual(zurich.lon, 8.555, places=5)
        self.assertEqual(zurich.name, "Zurich")
        self.assertEqual(zurich.elev, 1416)

    def test_a_heliport_is_positioned_by_its_pad(self):
        pad = parse_apt_dat(self.apt)["XHEL"]
        self.assertAlmostEqual(pad.lat, 47.0)
        self.assertAlmostEqual(pad.lon, 9.0)

    def test_an_airport_with_no_surface_falls_back_to_its_datum(self):
        field = parse_apt_dat(self.apt)["XNOP"]
        self.assertAlmostEqual(field.lat, 10.5)
        self.assertAlmostEqual(field.lon, -20.25)

    def test_a_runway_outranks_the_declared_datum(self):
        # LSZH declares 47.4/8.5 and has a runway at 47.465/8.555.
        self.assertAlmostEqual(parse_apt_dat(self.apt)["LSZH"].lat, 47.465, places=5)

    def test_index_starts_on_the_built_in_list(self):
        index = AirportIndex(self.root)
        self.assertEqual(index.source, "built-in")
        self.assertIsNotNone(index.get("KJFK"))

    def test_index_loads_and_then_caches(self):
        index = AirportIndex(self.root)
        index.load()
        self.assertTrue(index.loaded)
        self.assertEqual(index.count, 3)
        self.assertTrue(cache_file().is_file())

        again = AirportIndex(self.root)
        again.load()
        self.assertEqual(again.source, "cache")
        self.assertAlmostEqual(again.get("LSZH").lat, 47.465, places=5)

    def test_a_stale_cache_is_re_read_not_trusted(self):
        index = AirportIndex(self.root)
        index.load()
        cache_file().write_text(json.dumps({"stamp": "nonsense", "data": {}}), encoding="utf-8")
        fresh = AirportIndex(self.root)
        fresh.load()
        self.assertEqual(fresh.count, 3)

    def test_lookup_is_case_insensitive_and_forgiving(self):
        index = AirportIndex(self.root)
        index.load()
        self.assertIsNotNone(index.get(" lszh "))

    def test_nearest_only_answers_when_something_is_near(self):
        index = AirportIndex(self.root)
        index.load()
        self.assertEqual(index.nearest(47.47, 8.56).icao, "LSZH")
        self.assertIsNone(index.nearest(-40.0, 120.0))

    def test_a_missing_apt_dat_leaves_the_built_in_list(self):
        index = AirportIndex(self.root / "nowhere")
        index.load()
        self.assertEqual(index.source, "built-in")
        self.assertTrue(index.loaded)


class PlanTests(InstallTestCase):
    def test_lists_plans_from_the_sim_folder(self):
        names = [p.name for p in fms.list_plans(self.root)]
        self.assertIn("TESTPLAN", names)

    def test_reads_a_plan_by_name(self):
        plan = fms.read_plan(self.root, "TESTPLAN")
        self.assertEqual((plan.adep, plan.ades), ("LSZH", "OMDB"))
        self.assertEqual(plan.cycle, "2507")
        self.assertEqual([leg.ident for leg in plan.legs], ["LSZH", "KLO", "OMDB"])

    def test_airway_is_kept_but_placeholders_are_not(self):
        legs = fms.read_plan(self.root, "TESTPLAN").legs
        self.assertIsNone(legs[0].via)      # ADEP
        self.assertEqual(legs[1].via, "UN871")

    def test_the_extension_is_optional(self):
        self.assertIsNotNone(fms.read_plan(self.root, "TESTPLAN.fms"))

    def test_a_plan_beside_the_working_directory_is_found(self):
        folder = self.cwd / "plans"
        folder.mkdir()
        (folder / "DROPPED.fms").write_text(
            "I\n1100 Version\nADEP EGLL\nADES EHAM\n"
            "1 EGLL ADEP 80.0 51.4 -0.4\n1 EHAM ADES 0.0 52.3 4.7\n", encoding="utf-8")
        self.assertIn("DROPPED", [p.name for p in fms.list_plans(self.root)])
        self.assertEqual(fms.read_plan(self.root, "DROPPED").ades, "EHAM")

    def test_the_sim_folder_wins_a_name_clash(self):
        folder = self.cwd / "plans"
        folder.mkdir()
        (folder / "TESTPLAN.fms").write_text(
            "I\n1100 Version\nADEP KJFK\nADES KLAX\n"
            "1 KJFK ADEP 13.0 40.6 -73.7\n1 KLAX ADES 125.0 33.9 -118.4\n", encoding="utf-8")
        self.assertEqual(fms.read_plan(self.root, "TESTPLAN").ades, "OMDB")

    def test_a_name_cannot_escape_the_plan_folders(self):
        (self.root / "secret.fms").write_text("1100 Version\n", encoding="utf-8")
        self.assertIsNone(fms.read_plan(self.root, "../secret"))
        self.assertIsNone(fms.read_plan(self.root, "/etc/passwd"))
        self.assertIsNone(fms.read_plan(self.root, ".."))

    def test_a_plan_with_one_point_is_not_a_route(self):
        folder = self.root / "Output" / "FMS plans"
        (folder / "STUB.fms").write_text(
            "I\n1100 Version\n1 LSZH ADEP 1416.0 47.4 8.5\n", encoding="utf-8")
        self.assertIsNone(fms.read_plan(self.root, "STUB"))
        self.assertNotIn("STUB", [p.name for p in fms.list_plans(self.root)])

    def test_endpoints_fall_back_to_the_first_and_last_leg(self):
        plan = fms.parse("I\n1100 Version\n1 EGLL ADEP 80.0 51.4 -0.4\n1 EHAM ADES 0.0 52.3 4.7\n")
        self.assertEqual((plan.adep, plan.ades), ("EGLL", "EHAM"))

    def test_garbled_rows_are_skipped_not_fatal(self):
        plan = fms.parse("I\n1100 Version\n11 FIX DRCT high up\n1 EGLL ADEP 80.0 51.4 -0.4\n"
                         "1 EHAM ADES 0.0 52.3 4.7\n")
        self.assertEqual(len(plan.legs), 2)


class SimLinkTests(InstallTestCase):
    def test_a_snapshot_without_the_sim_says_so(self):
        state = SimLink().snapshot()
        self.assertFalse(state["connected"])
        self.assertIsNone(state["lat"])
        self.assertTrue(state["stale"])

    def test_string_datarefs_are_base64_and_nul_padded(self):
        self.assertEqual(_decode_string("Qm9laW5nIDczNy04MDAA\x00"), "Boeing 737-800")
        self.assertIsNone(_decode_string(None))

    def test_updates_merge_rather_than_replace(self):
        link = SimLink()
        link._set({"lat": 47.0, "lon": 8.0})
        link._set({"lat": 47.5})
        state = link.snapshot()
        self.assertEqual((state["lat"], state["lon"]), (47.5, 8.0))

    def test_units_are_converted_for_the_page(self):
        link = SimLink()
        link._set({"lat": 1.0, "gsMs": 100.0, "elevM": 3048.0, "aglM": 100.0})
        state = link.snapshot()
        self.assertAlmostEqual(state["gsKt"], 194.3844, places=3)
        self.assertAlmostEqual(state["altFt"], 10000.0, places=0)
        self.assertAlmostEqual(state["aglFt"], 328.08, places=1)

    def test_elapsed_flight_time_is_forwarded_to_the_page(self):
        link = SimLink()
        link._set({"flightTimeSec": 5_430})
        self.assertEqual(link.snapshot()["flightTimeSec"], 5_430)

    def test_track_falls_back_to_heading(self):
        link = SimLink()
        link._set({"lat": 1.0, "hdgTrue": 275.0})
        self.assertEqual(link.snapshot()["track"], 275.0)

    def test_a_parked_aircraft_tracks_its_nose(self):
        """hpath is the direction of a velocity vector, so it is noise at rest -
        measured swinging across the whole compass while parked at MMMY."""
        link = SimLink()
        link._set({"lat": 1.0, "hdgTrue": 31.35, "track": 290.05, "gsMs": 0.0})
        self.assertAlmostEqual(link.snapshot()["track"], 31.35)
        link._set({"track": 128.58})
        self.assertAlmostEqual(link.snapshot()["track"], 31.35)

    def test_a_moving_aircraft_tracks_its_path(self):
        link = SimLink()
        link._set({"lat": 1.0, "hdgTrue": 31.35, "track": 40.0, "gsMs": 100.0})
        self.assertAlmostEqual(link.snapshot()["track"], 40.0)

    def test_the_nose_holds_until_the_aircraft_is_really_rolling(self):
        link = SimLink()
        link._set({"lat": 1.0, "hdgTrue": 90.0, "track": 270.0, "gsMs": 1.0})  # ~2 kt
        self.assertAlmostEqual(link.snapshot()["track"], 90.0)
        link._set({"gsMs": 5.0})                                                # ~10 kt
        self.assertAlmostEqual(link.snapshot()["track"], 270.0)

    def test_the_mock_flies_without_a_simulator(self):
        link = SimLink(mock=True, mock_speed=2000, mock_acf="Airbus A330-300", mock_engines=2)
        link.start()
        try:
            for _ in range(50):
                if link.snapshot()["lat"] is not None:
                    break
                time.sleep(0.05)
            state = link.snapshot()
        finally:
            link.stop()
        self.assertTrue(state["connected"])
        self.assertEqual(state["source"], "mock")
        self.assertEqual(state["acf"], "Airbus A330-300")
        self.assertFalse(state["stale"])
        self.assertGreater(state["gsKt"], 0)

    def test_datarefs_are_resolved_against_the_sim(self):
        """The ids the sim hands out are per session, so they are looked up
        every time; anything the aircraft does not expose is dropped."""
        known = [
            {"id": 101, "name": "sim/flightmodel/position/latitude"},
            {"id": 102, "name": "sim/flightmodel/position/longitude"},
            {"id": 103, "name": "sim/weather/temperature_ambient_c"},  # the third oatC candidate
        ]

        class Fake(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"data": known}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            link = SimLink(port=httpd.server_address[1])
            mapping = link.resolve_datarefs()
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertEqual(mapping, {"101": "lat", "102": "lon", "103": "oatC"})
        self.assertIn("altFt", link.missing)


class FrameSocket:
    """A socket stand-in that replays bytes and records what was written."""

    def __init__(self, incoming=b""):
        self.incoming = incoming
        self.sent = b""

    def recv(self, count):
        chunk, self.incoming = self.incoming[:count], self.incoming[count:]
        if not chunk:
            raise OSError("empty")
        return chunk

    def sendall(self, data):
        self.sent += data

    def close(self):
        pass

    def setsockopt(self, *args):
        pass


def server_frame(opcode, payload=b"", fin=True):
    """One unmasked frame, the way a server sends it."""
    head = bytes([(0x80 if fin else 0) | opcode])
    if len(payload) < 126:
        return head + bytes([len(payload)]) + payload
    return head + bytes([126]) + struct.pack("!H", len(payload)) + payload


class WebSocketFrameTests(InstallTestCase):
    """The frame codec, exercised without a network."""

    def socket(self, incoming=b""):
        ws = WebSocket.__new__(WebSocket)
        ws.sock = FrameSocket(incoming)
        ws._buffer = b""
        ws.closed = False
        return ws

    def test_outgoing_frames_are_masked(self):
        ws = self.socket()
        ws.send("hello")
        sent = ws.sock.sent
        self.assertEqual(sent[0], 0x80 | OP_TEXT)
        self.assertTrue(sent[1] & 0x80, "client frames must set the mask bit")
        mask, body = sent[2:6], sent[6:]
        self.assertEqual(bytes(b ^ mask[i % 4] for i, b in enumerate(body)), b"hello")

    def test_a_long_message_uses_the_extended_length(self):
        ws = self.socket()
        ws.send("x" * 400)
        self.assertEqual(ws.sock.sent[1] & 0x7F, 126)
        self.assertEqual(struct.unpack("!H", ws.sock.sent[2:4])[0], 400)

    def test_fragments_are_reassembled(self):
        ws = self.socket(server_frame(OP_TEXT, b'{"a":', fin=False) + server_frame(0x0, b'1}'))
        self.assertEqual(ws.receive(), '{"a":1}')

    def test_a_ping_is_answered_and_hidden(self):
        ws = self.socket(server_frame(OP_PING, b"beat") + server_frame(OP_TEXT, b"data"))
        self.assertEqual(ws.receive(), "data")
        self.assertEqual(ws.sock.sent[0] & 0x0F, 0xA)

    def test_a_close_ends_the_stream(self):
        ws = self.socket(server_frame(OP_CLOSE, struct.pack("!H", 1000)))
        self.assertIsNone(ws.receive())
        self.assertTrue(ws.closed)

    def test_an_absurd_frame_is_refused(self):
        ws = self.socket(bytes([0x81, 127]) + struct.pack("!Q", 1 << 40))
        with self.assertRaises(WebSocketError):
            ws.receive()

    def test_only_ws_urls_are_accepted(self):
        with self.assertRaises(WebSocketError):
            WebSocket("https://example.com/api/v3")


class FlightMapTests(InstallTestCase):
    def map(self, **kwargs):
        return FlightMap(root=self.root, **kwargs)

    def test_route_round_trips_and_is_remembered(self):
        first = self.map()
        first.set_route("lszh", "omdb")
        self.assertTrue(route_file().is_file())
        self.assertEqual(self.map().route, {"origin": "LSZH", "dest": "OMDB", "plan": None})

    def test_codes_from_the_browser_are_cut_down_to_an_icao(self):
        route = self.map().set_route("  lszh ", "not-a-real-code")
        self.assertEqual(route["origin"], "LSZH")
        self.assertEqual(route["dest"], "NOTA")

    def test_an_empty_code_clears_that_end(self):
        self.assertIsNone(self.map().set_route("", None)["origin"])

    def test_a_plan_sets_both_ends_of_the_route(self):
        route = self.map().set_plan("TESTPLAN")
        self.assertEqual(route, {"origin": "LSZH", "dest": "OMDB", "plan": "TESTPLAN"})

    def test_an_unknown_plan_sets_nothing(self):
        flightmap = self.map()
        self.assertIsNone(flightmap.set_plan("NOSUCH"))
        self.assertIsNone(flightmap.route["origin"])

    def test_the_route_is_part_of_every_snapshot(self):
        flightmap = self.map()
        flightmap.set_route("EGLL", "EHAM")
        self.assertEqual(flightmap.snapshot()["route"]["dest"], "EHAM")

    def test_status_before_the_index_is_built(self):
        status = self.map().status()
        self.assertFalse(status["airports_ready"])
        self.assertEqual(status["airports_source"], "built-in")

    def test_nearest_needs_a_position(self):
        self.assertIsNone(self.map().nearest())

    def test_nearest_uses_the_aircraft_position(self):
        flightmap = self.map()
        flightmap.airports.load()
        flightmap.link._set({"lat": 47.47, "lon": 8.56})
        self.assertEqual(flightmap.nearest().icao, "LSZH")

    def test_it_follows_the_install_the_user_picks(self):
        chosen = {"root": None}
        flightmap = FlightMap(root=lambda: chosen["root"])
        self.assertEqual(flightmap.plans(), [])
        chosen["root"] = self.root
        self.assertEqual([p["name"] for p in flightmap.plans()], ["TESTPLAN"])


class MapApiTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.flightmap = FlightMap(root=self.root)
        self.flightmap.airports.load()
        self.api = Api(self.library(), threading.Event(), self.flightmap)

    def test_state_is_json_serialisable(self):
        json.dumps(self.api.map_state({}))

    def test_airport_lookup(self):
        self.assertAlmostEqual(self.api.map_airport({"icao": ["lszh"]})["lat"], 47.465, places=5)

    def test_unknown_airport_is_an_error_not_an_empty_answer(self):
        with self.assertRaises(ActionError):
            self.api.map_airport({"icao": ["ZZZZ"]})

    def test_nearest_without_a_position_is_an_error(self):
        with self.assertRaises(ActionError):
            self.api.map_nearest({})

    def test_plans_and_one_plan(self):
        self.assertEqual(self.api.map_plans({})[0]["name"], "TESTPLAN")
        self.assertEqual(len(self.api.map_plan({"name": ["TESTPLAN"]})["legs"]), 3)

    def test_unknown_plan_is_refused(self):
        with self.assertRaises(ActionError):
            self.api.map_plan({"name": ["../../etc/passwd"]})

    def test_route_from_codes_and_from_a_plan(self):
        self.assertEqual(self.api.map_route({"origin": "egll", "dest": "eham"})["origin"], "EGLL")
        self.assertEqual(self.api.map_route({"plan": "TESTPLAN"})["plan"], "TESTPLAN")

    def test_route_from_an_unknown_plan_is_refused(self):
        with self.assertRaises(ActionError):
            self.api.map_route({"plan": "NOSUCH"})

    def test_the_map_routes_refuse_to_answer_without_a_map(self):
        api = Api(self.library(), threading.Event())
        with self.assertRaises(ActionError):
            api.map_state({})


class MapHttpTests(InstallTestCase):
    """The map over HTTP, including the one long-lived response in the app."""

    def setUp(self):
        super().setUp()
        self.token = "test-token-value"
        self.flightmap = FlightMap(root=self.root, mock=True, mock_speed=2000)
        self.flightmap.airports.load()
        self.flightmap.link.start()
        api = Api(self.library(), threading.Event(), self.flightmap)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, api=api, token=self.token))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.flightmap.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def open(self, path, token=None, data=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data)
        if token:
            request.add_header("X-LM-Token", token)
        return urllib.request.urlopen(request, timeout=5)

    def status(self, path, token=None):
        try:
            with self.open(path, token) as response:
                return response.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

    def test_every_map_route_needs_the_token(self):
        for path in ("/api/map/state", "/api/map/stream", "/api/map/plans",
                     "/api/map/airport?icao=LSZH", "/api/map/nearest"):
            self.assertEqual(self.status(path), 403, path)

    def test_state_over_http(self):
        with self.open("/api/map/state", self.token) as response:
            payload = json.loads(response.read())
        self.assertEqual(payload["map"]["source"], "mock")

    def test_the_map_page_is_served_like_the_rest_of_the_ui(self):
        with self.open("/static/map.html") as response:
            body = response.read().decode()
        self.assertIn("/static/map.js", body)

    def test_the_stream_pushes_the_aircraft_state(self):
        with self.open("/api/map/stream", self.token) as response:
            self.assertTrue(response.headers["Content-Type"].startswith("text/event-stream"))
            for _ in range(20):
                line = response.readline().decode()
                if line.startswith("data:"):
                    break
            else:
                self.fail("no data frame arrived")
        state = json.loads(line[5:])
        self.assertEqual(state["source"], "mock")
        self.assertIn("route", state)

class FakeXPlane(BaseHTTPRequestHandler):
    """Enough of X-Plane 12's web API to drive the real client code.

    The sim answers the dataref lookup over HTTP and then upgrades the same
    port to a WebSocket, so both live in one handler. It replies to a
    subscription with one update, then a second update carrying only the value
    that changed - which is what the sim does, and what the merge in SimLink
    exists for.
    """

    datarefs = [
        {"id": 11, "name": "sim/flightmodel/position/latitude"},
        {"id": 12, "name": "sim/flightmodel/position/longitude"},
        {"id": 13, "name": "sim/aircraft/view/acf_descrip"},
    ]

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self.upgrade()
        body = json.dumps({"data": self.datarefs}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def upgrade(self):
        import base64, hashlib
        from liverymanager.wsclient import GUID

        key = self.headers["Sec-WebSocket-Key"]
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        self.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept.encode() + b"\r\n\r\n")
        self.wfile.flush()

        request = json.loads(self.read_client_frame())
        assert request["type"] == "dataref_subscribe_values"
        self.send_text(json.dumps({"type": "result", "req_id": request["req_id"], "success": True}))
        self.send_text(json.dumps({"type": "dataref_update_values", "data": {
            "11": 47.0, "12": 8.0, "13": base64.b64encode(b"ToLiss A321\x00\x00").decode()}}))
        time.sleep(0.2)
        self.send_text(json.dumps({"type": "dataref_update_values", "data": {"11": 47.5}}))
        time.sleep(1.0)
        self.close_connection = True

    def read_client_frame(self):
        head = self.rfile.read(2)
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self.rfile.read(2))[0]
        mask = self.rfile.read(4)
        body = self.rfile.read(length)
        return bytes(b ^ mask[i % 4] for i, b in enumerate(body)).decode()

    def send_text(self, text):
        # A test that stops the link mid-flight closes the socket under us,
        # which is the sim's own case of "the client went away".
        try:
            self.wfile.write(server_frame(OP_TEXT, text.encode()))
            self.wfile.flush()
        except OSError:
            self.close_connection = True


class SimLoopTests(InstallTestCase):
    """The whole link, against a stand-in for the simulator."""

    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeXPlane)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.link = SimLink(port=self.httpd.server_address[1], reconnect_seconds=0.2)

    def tearDown(self):
        self.link.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def wait_for(self, predicate, seconds=5.0):
        deadline = time.time() + seconds
        while time.time() < deadline:
            state = self.link.snapshot()
            if predicate(state):
                return state
            time.sleep(0.05)
        self.fail(f"condition never held; last state was {self.link.snapshot()}")

    def test_it_resolves_subscribes_and_reports_the_aircraft(self):
        self.link.start()
        state = self.wait_for(lambda s: s["lat"] is not None)
        self.assertTrue(state["connected"])
        self.assertEqual(state["source"], "x-plane")
        self.assertEqual(state["acf"], "ToLiss A321")
        self.assertEqual((state["lat"], state["lon"]), (47.0, 8.0))

    def test_a_partial_update_only_moves_what_changed(self):
        self.link.start()
        self.wait_for(lambda s: s["lat"] == 47.5)
        self.assertEqual(self.link.snapshot()["lon"], 8.0)

    def test_it_reconnects_after_the_sim_drops_the_socket(self):
        """Dataref ids are per session, so a reconnect must resolve them again."""
        self.link.start()
        self.wait_for(lambda s: s["lat"] is not None)
        self.wait_for(lambda s: not s["connected"], seconds=6)      # the fake hangs up
        self.wait_for(lambda s: s["connected"] and s["lat"] is not None, seconds=10)

    def test_an_absent_sim_is_reported_not_raised(self):
        link = SimLink(port=1, reconnect_seconds=0.2)   # nothing listens there
        link.start()
        try:
            deadline = time.time() + 5
            while time.time() < deadline and "waiting for X-Plane" not in link.note:
                time.sleep(0.05)
            self.assertIn("waiting for X-Plane", link.note)
            self.assertFalse(link.snapshot()["connected"])
        finally:
            link.stop()
