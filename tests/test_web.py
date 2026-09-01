"""The JSON API and the HTTP layer in front of it."""

import json
import threading
import urllib.error
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer

from liverymanager.actions import ActionError
from liverymanager.config import Config
from liverymanager.library import LiveryLibrary
from liverymanager.web.server import Api, Handler

from .support import InstallTestCase


class ApiTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.api = Api(self.library(), threading.Event())

    def livery_id(self, name):
        library = self.api.library.get()
        return next(lv.id for lv in library.liveries if lv.name == name)

    def test_state_reports_a_configured_install(self):
        state = self.api.state({})
        self.assertTrue(state["configured"])
        self.assertEqual(state["xplane_path"], str(self.root))

    def test_state_offers_candidates_when_unconfigured(self):
        api = Api(LiveryLibrary(Config()), threading.Event())
        self.assertIn("detected", api.state({}))

    def test_library_payload_is_json_serialisable(self):
        payload = self.api.library_data({})
        json.dumps(payload)  # would raise on a Path slipping through
        self.assertEqual(payload["library"]["stats"]["liveries"], 6)

    def test_setup_rejects_a_folder_that_is_not_xplane(self):
        with self.assertRaises(ActionError):
            self.api.setup({"path": str(self.root / "Resources")})

    def test_setup_rejects_an_empty_path(self):
        with self.assertRaises(ActionError):
            self.api.setup({"path": "   "})

    def test_validate_returns_the_full_report(self):
        report = self.api.validate({"path": str(self.root)})["validation"]
        self.assertTrue(report["ok"])
        self.assertTrue(report["checks"])

    def test_toggle_round_trip_through_the_api(self):
        livery = self.livery_id("Blue Stripes")
        result = self.api.livery_action(livery, "disable", {})
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(result["library"]["stats"]["disabled"], 1)

        livery = self.livery_id("Blue Stripes")
        result = self.api.livery_action(livery, "enable", {})
        self.assertEqual(result["library"]["stats"]["disabled"], 0)

    def test_unknown_action_is_refused(self):
        with self.assertRaises(ActionError):
            self.api.livery_action(self.livery_id("Blue Stripes"), "destroy", {})

    def test_unknown_livery_is_refused(self):
        with self.assertRaises(ActionError):
            self.api.livery_action("deadbeef1234", "enable", {})


class HttpTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.token = "test-token-value"
        api = Api(self.library(), threading.Event())
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, api=api, token=self.token))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def get(self, path, token=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        if token:
            request.add_header("X-LM-Token", token)
        return urllib.request.urlopen(request, timeout=5)

    def status(self, path, token=None):
        """Status code for a request expected to fail, without leaking the response."""
        try:
            with self.get(path, token) as response:
                return response.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

    def test_serves_the_page_without_a_token(self):
        with self.get("/") as response:
            body = response.read().decode()
        self.assertIn("LiveryManager", body)

    def test_api_requires_the_token(self):
        self.assertEqual(self.status("/api/library"), 403)

    def test_api_accepts_the_token(self):
        with self.get("/api/library", self.token) as response:
            payload = json.loads(response.read())
        self.assertEqual(payload["library"]["stats"]["liveries"], 6)

    def test_wrong_token_is_rejected(self):
        self.assertEqual(self.status("/api/library", "not-the-token"), 403)

    def test_static_files_cannot_escape_the_static_folder(self):
        self.assertEqual(self.status("/static/../../config.py"), 404)

    def test_unknown_routes_are_not_found(self):
        self.assertEqual(self.status("/api/nonsense", self.token), 404)

    def test_thumbnail_route_rejects_a_bogus_id(self):
        self.assertEqual(self.status("/api/thumb/abcdef123456", self.token), 404)
