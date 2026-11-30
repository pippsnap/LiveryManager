"""A local-only HTTP server for the LiveryManager UI.

Built on the standard library so the app runs with a bare Python install and
no packages to fetch. It binds to localhost by default and requires a token
that is generated per run and handed to the page through the URL it opens, so
another process on the machine cannot drive the API or read the library.
"""

from __future__ import annotations

import gzip
import json
import mimetypes
import time
import shutil
import tempfile
import re
import secrets
import socket
import sys
import threading
import webbrowser
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .. import __version__
from ..actions import ActionError
from ..simbrief import SimBriefError
from ..flightmap import FlightMap
from ..flightops import FlightOps, mock_dir
from ..fleet import FleetError
from ..logbook import LogbookError
from ..archive import ArchiveError
from ..staging import StagingError
from ..library import LiveryLibrary
from ..preview import HAVE_PILLOW, thumbnail

STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY_BYTES = 64 * 1024
#: Uploads bypass the JSON body limit; they are archives, not requests.
MAX_UPLOAD_BYTES = 2 * 1024**3
#: How often the moving map is pushed to the browser. The page interpolates
#: between packets, so 10 Hz looks like 60 fps and costs almost nothing.
MAP_STREAM_INTERVAL = 0.1


class Api:
    """Request handlers, kept free of HTTP details so they stay testable."""

    def __init__(
        self,
        library: LiveryLibrary,
        shutdown: threading.Event,
        flightmap: FlightMap | None = None,
        ops: FlightOps | None = None,
    ) -> None:
        self.library = library
        self.shutdown = shutdown
        self.flightmap = flightmap
        self.flightops = ops

    def state(self, query: dict) -> dict:
        config = self.library.config
        data = {
            "version": __version__,
            "configured": self.library.configured,
            "xplane_path": config.xplane_path,
            "recent_paths": config.recent_paths,
            "disabled_dir_name": config.disabled_dir_name,
            "thumbnails": HAVE_PILLOW,
            "xplane": self._xplane_status(),
        }
        if not self.library.configured:
            data["detected"] = [v.to_dict() for v in self.library.detect()]
        return data

    def _sim_connected(self) -> bool:
        link = self.flightmap.link if self.flightmap is not None else None
        return bool(link and link.connected and not link.mock)

    def _xplane_status(self) -> dict:
        """The process check only sees an X-Plane started from this app (or,
        on Linux, from this install). A live web-API connection is better
        evidence than either, so it counts too."""
        status = self.library.xplane_status()
        if self._sim_connected():
            status["running"] = True
        return status

    def detect(self, query: dict) -> dict:
        return {"detected": [v.to_dict() for v in self.library.detect()]}

    def validate(self, body: dict) -> dict:
        path = (body.get("path") or "").strip()
        if not path:
            raise ActionError("Enter the path to your X-Plane 12 folder.")
        return {"validation": self.library.validate(path).to_dict()}

    def setup(self, body: dict) -> dict:
        path = (body.get("path") or "").strip()
        if not path:
            raise ActionError("Enter the path to your X-Plane 12 folder.")
        validation = self.library.set_xplane_path(path)
        return {"validation": validation.to_dict(), "library": self.library.get().to_dict()}

    def library_data(self, query: dict) -> dict:
        refresh = query.get("refresh", ["0"])[0] not in {"0", "", "false"}
        return {"library": self.library.get(refresh=refresh).to_dict()}

    def trash(self, query: dict) -> dict:
        return {"trash": self.library.trash()}

    def livery_action(self, livery_id: str, action: str, body: dict) -> dict:
        if action == "enable":
            result = self.library.set_enabled(livery_id, True)
        elif action == "disable":
            result = self.library.set_enabled(livery_id, False)
        elif action == "rename":
            result = self.library.rename(livery_id, body.get("name", ""))
        elif action == "delete":
            result = self.library.delete(livery_id)
        elif action == "reveal":
            result = self.library.reveal(livery_id)
        else:
            raise ActionError(f"Unknown action '{action}'.")
        return {"result": result.to_dict(), "library": self.library.get().to_dict()}

    # --- installing what lands in the downloads folder ------------------------

    def staged(self, query: dict) -> dict:
        """Everything waiting to be installed, plus anything the watcher found.

        The UI polls this, so the events are handed over once and cleared:
        each download is announced exactly one time.
        """
        folder = self.library.downloads_dir()
        return {
            "staged": [s.to_dict() for s in self.library.list_staged()],
            "events": self.library.take_watch_events(),
            "watching": {
                "enabled": self.library.config.watch_downloads,
                "auto_install": self.library.config.auto_install,
                "folder": str(folder) if folder else "",
                "active": self.library.watching,
            },
        }

    def launch(self, body: dict) -> dict:
        if self._sim_connected():
            raise ActionError("X-Plane is already running.")
        result = self.library.launch_xplane()
        return {"result": result.to_dict(), "xplane": self._xplane_status()}

    def watch_settings(self, body: dict) -> dict:
        """Turn watching or auto-install on and off, and remember the choice."""
        config = self.library.config
        if "enabled" in body:
            config.watch_downloads = bool(body["enabled"])
        if "auto_install" in body:
            config.auto_install = bool(body["auto_install"])
        if body.get("folder"):
            folder = Path(str(body["folder"])).expanduser()
            if not folder.is_dir():
                raise ActionError(f"{folder} is not a folder.")
            config.downloads_dir = str(folder)
            self.library.stop_watching()
        config.save()
        if config.watch_downloads:
            self.library.start_watching()
        else:
            self.library.stop_watching()
        return self.staged({})

    def scan_downloads(self, body: dict) -> dict:
        """Sweep the downloads folder for archives that were already there."""
        found = self.library.scan_downloads()
        payload = self.staged({})
        payload["scanned"] = len(found)
        return payload

    def upload(self, filename: str, read_into) -> dict:
        """Stage an archive the browser handed us.

        The bytes are streamed straight to a scratch file rather than held in
        memory, and the name the browser supplied is reduced to a bare
        basename before it is used - it is no more trustworthy than a name
        from a web server.
        """
        from ..staging import intake_dir, safe_filename

        folder = Path(tempfile.mkdtemp(prefix="upload-", dir=intake_dir()))
        path = folder / safe_filename(filename)
        try:
            read_into(path)
            staged = self.library.stage_file(path)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        staged.label = safe_filename(filename)
        return {"staged": staged.to_dict()}

    def open_archive(self, body: dict) -> dict:
        """Stage an archive the user already has on disk."""
        path = (body.get("path") or "").strip()
        if not path:
            raise ActionError("Choose an archive first.")
        staged = self.library.stage_file(path)
        return {"staged": staged.to_dict()}

    def staged_action(self, staged_id: str, action: str, body: dict) -> dict:
        if action == "install":
            aircraft_id = (body.get("aircraft_id") or "").strip()
            if not aircraft_id:
                raise ActionError("Pick which aircraft this livery is for.")
            result = self.library.install_staged(
                staged_id,
                aircraft_id,
                candidate_name=body.get("candidate") or None,
                name=(body.get("name") or "").strip() or None,
                enabled=body.get("enabled", True),
            )
            return {
                "result": result.to_dict(),
                "staged": [s.to_dict() for s in self.library.list_staged()],
                "library": self.library.get().to_dict(),
            }
        if action == "discard":
            self.library.discard_staged(staged_id)
            return {
                "result": {"ok": True, "message": "Discarded."},
                "staged": [s.to_dict() for s in self.library.list_staged()],
            }
        raise ActionError(f"Unknown action '{action}'.")

    # --- the moving map -------------------------------------------------------

    @property
    def map(self) -> FlightMap:
        if self.flightmap is None:
            raise ActionError("The moving map is not running.")
        return self.flightmap

    def map_state(self, query: dict) -> dict:
        return {"map": self.map.status(), "state": self.map.snapshot()}

    def map_airport(self, query: dict) -> dict:
        icao = (query.get("icao") or [""])[0]
        airport = self.map.airport(icao)
        if airport is None:
            raise ActionError(f"Unknown airport {icao.upper()[:4]}.")
        return airport.to_dict()

    def map_nearest(self, query: dict) -> dict:
        airport = self.map.nearest()
        if airport is None:
            raise ActionError("No airport near the aircraft.")
        return airport.to_dict()

    def map_near(self, query: dict) -> dict:
        """The airport at a point on the live map, for drawing its chart.
        Tight on purpose: this is asked as the user scrolls, close in."""
        try:
            lat = float((query.get("lat") or [""])[0])
            lon = float((query.get("lon") or [""])[0])
        except ValueError:
            raise ActionError("Give a latitude and longitude.") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ActionError("That position is not on Earth.")
        airport = self.map.airports.nearest(lat, lon, within_deg=0.15)
        if airport is None:
            raise ActionError("No airport here.")
        return airport.to_dict()

    def map_layout(self, query: dict) -> dict:
        icao = (query.get("icao") or [""])[0]
        layout = self.map.layout(icao)
        if layout is None:
            raise ActionError(f"No airport layout for {icao.upper()[:4]}.")
        return layout

    def map_briefing(self, query: dict) -> dict:
        """The last SimBrief import, and the pilot ID to offer for the next."""
        return {
            "briefing": self.map.briefing(),
            "pilotId": self.library.config.simbrief_id,
        }

    def map_simbrief(self, body: dict) -> dict:
        """Import an OFP. A successful ID is remembered so it is typed once."""
        pilot_id = str(body.get("pilotId") or self.library.config.simbrief_id or "").strip()
        if self.flightops is not None:
            # Through the poller's front door, so it knows this plan is seen.
            result = self.flightops.check_simbrief(pilot_id, apply_now=True)
            result["pilotId"] = pilot_id
            return result
        result = self.map.import_simbrief(pilot_id)
        if pilot_id != self.library.config.simbrief_id:
            self.library.config.simbrief_id = pilot_id
            self.library.config.save()
        result["pilotId"] = pilot_id
        return result

    def map_plans(self, query: dict) -> list:
        return self.map.plans()

    def map_plan(self, query: dict) -> dict:
        plan = self.map.plan((query.get("name") or [""])[0])
        if plan is None:
            raise ActionError("Unknown flight plan.")
        return plan

    def map_route(self, body: dict) -> dict:
        """Set the route, either from a filed plan or from two ICAO codes."""
        if body.get("plan"):
            route = self.map.set_plan(str(body["plan"]))
            if route is None:
                raise ActionError(f"No flight plan named {body['plan']}.")
            return route
        return self.map.set_route(body.get("origin"), body.get("dest"))

    # --- flight operations: tracker, logbook, fleet, SimBrief ----------------

    @property
    def ops(self) -> FlightOps:
        if self.flightops is None:
            raise ActionError("Flight tracking is not running.")
        return self.flightops

    def live(self, query: dict) -> dict:
        return self.ops.live()

    def flight_action(self, action: str, body: dict) -> dict:
        if action == "finish":
            stored = self.ops.finish_flight()
            message = "Flight logged." if stored else "Nothing to log: the flight never took off."
            return {"result": {"ok": True, "message": message}, "flight": stored}
        if action == "discard":
            self.ops.discard_flight()
            return {"result": {"ok": True, "message": "Flight discarded."}}
        raise ActionError(f"Unknown action '{action}'.")

    def logbook(self, query: dict) -> dict:
        return self.ops.logbook_payload()

    def logbook_add(self, body: dict) -> dict:
        return {"flight": self.ops.add_manual(body), **self.ops.logbook_payload()}

    def logbook_action(self, flight_id: str, action: str, body: dict) -> dict:
        if action == "update":
            flight = self.ops.logbook.update(flight_id, body)
        elif action == "delete":
            flight = self.ops.logbook.delete(flight_id)
        else:
            raise ActionError(f"Unknown action '{action}'.")
        return {"flight": flight, **self.ops.logbook_payload()}

    def fleet(self, query: dict) -> dict:
        return self.ops.fleet_payload()

    def fleet_suggest(self, query: dict) -> dict:
        livery_id = (query.get("livery") or [""])[0]
        if not re.fullmatch(r"[0-9a-f]{6,32}", livery_id):
            raise ActionError("Unknown livery.")
        return {"airframe": self.ops.suggest_airframe(livery_id)}

    def fleet_add(self, body: dict) -> dict:
        frame = self.ops.fleet.add(body)
        if body.get("activate"):
            self.ops.fleet.activate(frame["id"])
        return {"airframe": frame, **self.ops.fleet_payload()}

    def fleet_action(self, airframe_id: str, action: str, body: dict) -> dict:
        fleet = self.ops.fleet
        if action == "update":
            frame = fleet.update(airframe_id, body)
        elif action == "delete":
            frame = fleet.delete(airframe_id)
        elif action == "activate":
            frame = fleet.activate(airframe_id)
        elif action == "deactivate":
            fleet.activate(None)
            frame = fleet.get(airframe_id)
        else:
            raise ActionError(f"Unknown action '{action}'.")
        return {"airframe": frame, **self.ops.fleet_payload()}

    def simbrief_status(self, query: dict) -> dict:
        return self.ops.simbrief_status()

    def simbrief_refresh(self, body: dict) -> dict:
        pilot_id = str(body.get("pilotId") or "").strip() or None
        result = self.ops.check_simbrief(pilot_id, apply_now=bool(body.get("apply", True)))
        return {"result": result, **self.ops.simbrief_status()}

    def settings(self, query: dict) -> dict:
        config = self.library.config
        folder = self.library.downloads_dir()
        return {
            "xplane_path": config.xplane_path,
            "simbrief_id": config.simbrief_id,
            "simbrief_auto": config.simbrief_auto,
            "simbrief_interval_min": config.simbrief_interval_min,
            "track_flights": config.track_flights,
            "weight_unit": config.weight_unit,
            "watch_downloads": config.watch_downloads,
            "auto_install": config.auto_install,
            "downloads_dir": str(folder) if folder else "",
            "version": __version__,
        }

    def save_settings(self, body: dict) -> dict:
        config = self.library.config
        if "simbrief_id" in body:
            ident = str(body["simbrief_id"] or "").strip()
            if ident and not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", ident):
                raise ActionError("A SimBrief pilot ID is a number, or your SimBrief username.")
            config.simbrief_id = ident
        if "simbrief_auto" in body:
            config.simbrief_auto = bool(body["simbrief_auto"])
        if "simbrief_interval_min" in body:
            try:
                minutes = int(body["simbrief_interval_min"])
            except (TypeError, ValueError):
                raise ActionError("The SimBrief interval is a number of minutes.") from None
            config.simbrief_interval_min = max(1, min(60, minutes))
        if "track_flights" in body:
            config.track_flights = bool(body["track_flights"])
        if "weight_unit" in body:
            if body["weight_unit"] not in ("kg", "lbs"):
                raise ActionError("Weights are shown in kg or lbs.")
            config.weight_unit = body["weight_unit"]
        config.save()
        if self.flightops is not None:
            self.flightops.poke_simbrief()
        return self.settings({})

    def trash_action(self, action: str, body: dict) -> dict:
        if action == "restore":
            result = self.library.restore(body.get("id", ""))
        elif action == "purge":
            result = self.library.purge(body.get("id") or None)
        else:
            raise ActionError(f"Unknown action '{action}'.")
        return {"result": result.to_dict(), "trash": self.library.trash()}


class Handler(BaseHTTPRequestHandler):
    server_version = f"LiveryManager/{__version__}"
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, api: Api, token: str, **kwargs) -> None:
        self.api = api
        self.token = token
        super().__init__(*args, **kwargs)

    # --- plumbing ------------------------------------------------------------

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - stdlib hook
        pass  # The console is for the user, not a request log.

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data: dict, status: int = 200) -> None:
        payload = json.dumps(data).encode("utf-8")
        extra = None
        # A big airport is the better part of a megabyte of coordinates.
        # Everything else here is small enough that compressing it would cost
        # more than it saves.
        if len(payload) > 64 * 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            payload = gzip.compress(payload, 6)
            extra = {"Content-Encoding": "gzip"}
        self._send(status, payload, "application/json; charset=utf-8", extra)

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"ok": False, "error": message}, status)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise ActionError("Request too large.")
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")) or {}
        except ValueError as exc:
            raise ActionError(f"Malformed request: {exc}") from exc

    def _stream_body(self, destination: Path) -> int:
        """Copy the request body to a file, refusing anything over the cap."""
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ActionError("That upload was empty.")
        if length > MAX_UPLOAD_BYTES:
            raise ActionError(
                f"That file is over the {MAX_UPLOAD_BYTES // 1024 // 1024} MB limit."
            )
        written = 0
        with destination.open("wb") as handle:
            while written < length:
                chunk = self.rfile.read(min(256 * 1024, length - written))
                if not chunk:
                    break
                written += len(chunk)
                handle.write(chunk)
        if written != length:
            raise ActionError("The upload was cut short.")
        return written

    def _authorised(self, query: dict) -> bool:
        supplied = self.headers.get("X-LM-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(supplied, self.token)

    # --- routing -------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 - stdlib hook
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if path in {"/", "/index.html"}:
            return self._serve_static("index.html")
        if path.startswith("/static/"):
            return self._serve_static(path[len("/static/") :])
        if not path.startswith("/api/"):
            return self._error("Not found", HTTPStatus.NOT_FOUND)
        if not self._authorised(query):
            return self._error("Invalid or missing session token.", HTTPStatus.FORBIDDEN)

        try:
            if path == "/api/state":
                return self._json(self.api.state(query))
            if path == "/api/detect":
                return self._json(self.api.detect(query))
            if path == "/api/library":
                return self._json(self.api.library_data(query))
            if path == "/api/trash":
                return self._json(self.api.trash(query))
            if path == "/api/staged":
                return self._json(self.api.staged(query))
            if path == "/api/map/stream":
                return self._stream_map()
            if path == "/api/map/state":
                return self._json(self.api.map_state(query))
            if path == "/api/map/airport":
                return self._json(self.api.map_airport(query))
            if path == "/api/map/nearest":
                return self._json(self.api.map_nearest(query))
            if path == "/api/map/plans":
                return self._json({"plans": self.api.map_plans(query)})
            if path == "/api/map/plan":
                return self._json(self.api.map_plan(query))
            if path == "/api/map/near":
                return self._json(self.api.map_near(query))
            if path == "/api/map/layout":
                return self._json(self.api.map_layout(query))
            if path == "/api/map/briefing":
                return self._json(self.api.map_briefing(query))
            if path == "/api/live":
                return self._json(self.api.live(query))
            if path == "/api/flight/track":
                return self._json({"track": self.api.ops.flight_track()})
            if path == "/api/logbook":
                return self._json(self.api.logbook(query))
            if path == "/api/logbook.csv":
                body = self.api.ops.logbook.to_csv().encode("utf-8-sig")
                return self._send(HTTPStatus.OK, body, "text/csv; charset=utf-8", {
                    "Content-Disposition": 'attachment; filename="logbook.csv"',
                    "Cache-Control": "no-store"})
            if path == "/api/fleet":
                return self._json(self.api.fleet(query))
            if path == "/api/fleet/suggest":
                return self._json(self.api.fleet_suggest(query))
            if path == "/api/simbrief":
                return self._json(self.api.simbrief_status(query))
            if path == "/api/settings":
                return self._json(self.api.settings(query))
            match = re.fullmatch(r"/api/thumb/([0-9a-f]{6,32})", path)
            if match:
                return self._serve_thumb(match.group(1))
        except (ActionError, ArchiveError, StagingError, SimBriefError, LogbookError, FleetError) as exc:
            return self._error(str(exc))
        except Exception as exc:  # pragma: no cover - last-resort guard
            return self._error(f"Unexpected error: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)
        return self._error("Not found", HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802 - stdlib hook
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if not path.startswith("/api/"):
            return self._error("Not found", HTTPStatus.NOT_FOUND)
        if not self._authorised(query):
            return self._error("Invalid or missing session token.", HTTPStatus.FORBIDDEN)

        try:
            # An upload carries an archive, not JSON: it must be streamed to
            # disk rather than read into memory and parsed.
            if path == "/api/upload":
                return self._json(self.api.upload(
                    self.headers.get("X-LM-Filename") or "upload.zip", self._stream_body
                ))
            body = self._read_body()
            if path == "/api/setup":
                return self._json(self.api.setup(body))
            if path == "/api/validate":
                return self._json(self.api.validate(body))
            if path == "/api/launch":
                return self._json(self.api.launch(body))
            if path == "/api/watch":
                return self._json(self.api.watch_settings(body))
            if path == "/api/scan-downloads":
                return self._json(self.api.scan_downloads(body))
            if path == "/api/open-archive":
                return self._json(self.api.open_archive(body))
            if path == "/api/map/route":
                return self._json(self.api.map_route(body))
            if path == "/api/map/simbrief":
                return self._json(self.api.map_simbrief(body))
            if path == "/api/settings":
                return self._json(self.api.save_settings(body))
            if path == "/api/simbrief/refresh":
                return self._json(self.api.simbrief_refresh(body))
            if path == "/api/logbook":
                return self._json(self.api.logbook_add(body))
            if path == "/api/fleet":
                return self._json(self.api.fleet_add(body))
            match = re.fullmatch(r"/api/flight/(\w+)", path)
            if match:
                return self._json(self.api.flight_action(match.group(1), body))
            match = re.fullmatch(r"/api/logbook/([0-9a-f]{6,32})/(\w+)", path)
            if match:
                return self._json(self.api.logbook_action(match.group(1), match.group(2), body))
            match = re.fullmatch(r"/api/fleet/([0-9a-f]{6,32})/(\w+)", path)
            if match:
                return self._json(self.api.fleet_action(match.group(1), match.group(2), body))
            if path == "/api/quit":
                self.api.shutdown.set()
                return self._json({"ok": True})
            match = re.fullmatch(r"/api/livery/([0-9a-f]{6,32})/(\w+)", path)
            if match:
                return self._json(self.api.livery_action(match.group(1), match.group(2), body))
            match = re.fullmatch(r"/api/staged/([0-9a-f]{6,32})/(\w+)", path)
            if match:
                return self._json(self.api.staged_action(match.group(1), match.group(2), body))
            match = re.fullmatch(r"/api/trash/(\w+)", path)
            if match:
                return self._json(self.api.trash_action(match.group(1), body))
        except (ActionError, ArchiveError, StagingError, SimBriefError, LogbookError, FleetError) as exc:
            return self._error(str(exc))
        except Exception as exc:  # pragma: no cover - last-resort guard
            return self._error(f"Unexpected error: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)
        return self._error("Not found", HTTPStatus.NOT_FOUND)

    # --- content -------------------------------------------------------------

    def _stream_map(self) -> None:
        """Push the aircraft state to one browser until it goes away.

        This is the one long-lived response in the app, so it opts out of
        keep-alive and has no Content-Length: the socket is the stream, and
        the write that fails is how a closed tab is noticed.
        """
        if self.api.flightmap is None:
            return self._error("The moving map is not running.", HTTPStatus.SERVICE_UNAVAILABLE)
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not self.api.shutdown.is_set():
                payload = json.dumps(self.api.flightmap.snapshot())
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
                time.sleep(MAP_STREAM_INTERVAL)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # The tab closed, or switched away from the map.

    def _serve_static(self, relative: str) -> None:
        target = (STATIC_DIR / relative).resolve()
        if not target.is_file() or STATIC_DIR.resolve() not in target.parents:
            return self._error("Not found", HTTPStatus.NOT_FOUND)
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type == "application/javascript":
            content_type += "; charset=utf-8"
        self._send(HTTPStatus.OK, target.read_bytes(), content_type, {"Cache-Control": "no-cache"})

    def _serve_thumb(self, livery_id: str) -> None:
        try:
            livery = self.library_ref.livery(livery_id)
        except (ActionError, ArchiveError, StagingError) as exc:
            return self._error(str(exc), HTTPStatus.NOT_FOUND)
        image = thumbnail(livery)
        if image is None:
            return self._error("No preview available.", HTTPStatus.NOT_FOUND)
        data, content_type = image
        self._send(HTTPStatus.OK, data, content_type, {"Cache-Control": "private, max-age=300"})

    @property
    def library_ref(self) -> LiveryLibrary:
        return self.api.library


def _pick_port(host: str, preferred: int, attempts: int = 25) -> int:
    """First free port at or after the preferred one."""
    for offset in range(attempts):
        candidate = preferred + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((host, candidate))
                return candidate
            except OSError:
                continue
    raise ActionError(f"No free port found between {preferred} and {preferred + attempts}.")


def serve(
    library: LiveryLibrary,
    port: int | None = None,
    host: str = "127.0.0.1",
    open_browser: bool = True,
    mock: bool = False,
    mock_speed: float = 60.0,
    mock_acf: str = "Boeing 737-800",
    mock_engines: int = 2,
    xp_host: str = "127.0.0.1",
    xp_port: int = 8086,
) -> int:
    """Run the UI until Ctrl+C or the Quit button."""
    chosen_port = _pick_port(host, port or library.config.port)
    token = secrets.token_urlsafe(24)
    shutdown = threading.Event()
    # The map reads the same install the library manages, and follows it if
    # the user points the app somewhere else during setup.
    flightmap = FlightMap(
        root=lambda: library.config.root,
        mock=mock, mock_speed=mock_speed, mock_acf=mock_acf, mock_engines=mock_engines,
        host=xp_host, port=xp_port,
    )
    ops = FlightOps(library, flightmap, state_dir=mock_dir() if mock else None)
    api = Api(library, shutdown, flightmap, ops)
    handler = partial(Handler, api=api, token=token)
    httpd = ThreadingHTTPServer((host, chosen_port), handler)
    library.adopt_staged()
    library.start_watching()
    flightmap.start()
    ops.start()
    httpd.daemon_threads = True

    url = f"http://{host}:{chosen_port}/?t={token}"
    lines = [f"LiveryManager {__version__}", f"  Open: {url}"]
    if not library.configured:
        lines.append("  First run - the page will help you find your X-Plane folder.")
    else:
        lines.append(f"  X-Plane: {library.config.xplane_path}")
    if mock:
        lines.append("  Map: simulated flight (--mock), X-Plane not required.")
        lines.append(f"  Flights it logs go to a separate logbook in {mock_dir()}.")
    lines.append("  Press Ctrl+C to stop.\n")
    # Flushed explicitly so the URL shows up even when output is piped.
    print("\n".join(lines), flush=True)

    if open_browser:
        threading.Thread(target=partial(webbrowser.open, url), daemon=True).start()

    server_thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    server_thread.start()
    try:
        while not shutdown.wait(0.2):
            pass
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        shutdown.set()      # ends any open map stream before the socket goes
        ops.stop()          # saves the flight in progress
        flightmap.stop()
        httpd.shutdown()
        httpd.server_close()
    return 0
