"""The JSON API and the HTTP layer in front of it."""

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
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


class InstallApiTests(InstallTestCase):
    """The routes behind the install panel."""

    def setUp(self):
        super().setUp()
        self.api = Api(self.library(), threading.Event())

    def _pack(self, name="ToLiss A321 Swiss.zip", entries=None):
        import zipfile

        png = b"\x89PNG\r\n\x1a\n" + b"0" * 400
        path = Path(self._tmp.name) / name
        with zipfile.ZipFile(path, "w") as zf:
            for entry, data in (entries or {"Swiss HB-IJA/paint.png": png}).items():
                zf.writestr(entry, data)
        return path

    def test_open_archive_needs_a_path(self):
        with self.assertRaises(ActionError):
            self.api.open_archive({"path": "   "})

    def test_scanning_the_downloads_folder_stages_what_is_in_it(self):
        """The panel button: install liveries downloaded before the app ran."""
        import os

        folder = Path(self._tmp.name) / "Downloads"
        folder.mkdir()
        pack = self._pack("ToLiss A321 Swiss.zip")
        pack.rename(folder / pack.name)
        past = time.time() - 3600
        os.utime(folder / pack.name, (past, past))

        self.api.library.config.downloads_dir = str(folder)
        self.api.library.config.auto_install = False
        payload = self.api.scan_downloads({})
        self.assertEqual(payload["scanned"], 1)
        self.assertEqual(len(payload["staged"]), 1)
        json.dumps(payload)  # the panel has to be able to render this

    def test_scanning_a_folder_that_is_not_there_is_refused(self):
        self.api.library.config.downloads_dir = str(Path(self._tmp.name) / "gone")
        with self.assertRaises(ActionError):
            self.api.scan_downloads({})

    def test_open_archive_stages_without_installing(self):
        payload = self.api.open_archive({"path": str(self._pack())})
        staged = payload["staged"]
        self.assertEqual([c["name"] for c in staged["candidates"]], ["Swiss HB-IJA"])
        self.assertTrue(staged["matches"], "should suggest the A321")
        json.dumps(payload)  # the panel has to be able to render this
        # Nothing reached the aircraft yet.
        self.assertNotIn("Swiss HB-IJA", [lv.name for lv in self.api.library.get().liveries])

    def test_install_needs_an_aircraft(self):
        staged = self.api.open_archive({"path": str(self._pack())})["staged"]
        with self.assertRaises(ActionError):
            self.api.staged_action(staged["id"], "install", {})

    def test_install_puts_the_livery_in_the_library(self):
        staged = self.api.open_archive({"path": str(self._pack())})["staged"]
        payload = self.api.staged_action(
            staged["id"], "install", {"aircraft_id": staged["matches"][0]["aircraft_id"]}
        )
        self.assertTrue(payload["result"]["ok"])
        names = [lv["name"] for ac in payload["library"]["aircraft"] for lv in ac["liveries"]]
        self.assertIn("Swiss HB-IJA", names)
        self.assertEqual(payload["staged"], [])

    def test_discard_clears_the_staged_pack(self):
        staged = self.api.open_archive({"path": str(self._pack())})["staged"]
        payload = self.api.staged_action(staged["id"], "discard", {})
        self.assertEqual(payload["staged"], [])

    def test_unknown_staged_action_is_refused(self):
        staged = self.api.open_archive({"path": str(self._pack())})["staged"]
        with self.assertRaises(ActionError):
            self.api.staged_action(staged["id"], "explode", {})


class UploadTests(InstallTestCase):
    """The drop-a-zip-on-the-panel route."""

    def setUp(self):
        super().setUp()
        self.api = Api(self.library(), threading.Event())

    def _reader(self, payload: bytes):
        def read_into(path):
            path.write_bytes(payload)
            return len(payload)
        return read_into

    def _zip_bytes(self):
        import io, zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("Swiss HB-IJA/paint.png", b"\x89PNG\r\n\x1a\n" + b"0" * 400)
        return buffer.getvalue()

    def test_an_uploaded_archive_is_staged_and_matched(self):
        payload = self.api.upload("ToLiss A321 Swiss.zip", self._reader(self._zip_bytes()))
        staged = payload["staged"]
        self.assertEqual([c["name"] for c in staged["candidates"]], ["Swiss HB-IJA"])
        self.assertIn("A321", staged["matches"][0]["aircraft_name"])
        self.assertEqual(staged["label"], "ToLiss A321 Swiss.zip")

    def test_a_browser_supplied_name_cannot_be_a_path(self):
        payload = self.api.upload("../../../evil.zip", self._reader(self._zip_bytes()))
        self.assertEqual(payload["staged"]["label"], "evil.zip")

    def test_a_hostile_archive_is_refused_and_leaves_nothing(self):
        import io, zipfile
        from liverymanager.archive import ArchiveError

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("../escaped.png", b"x")
        with self.assertRaises(ArchiveError):
            self.api.upload("evil.zip", self._reader(buffer.getvalue()))
        self.assertEqual(self.api.library.list_staged(), [])
