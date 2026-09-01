"""A local-only HTTP server for the LiveryManager UI.

Built on the standard library so the app runs with a bare Python install and
no packages to fetch. It binds to localhost by default and requires a token
that is generated per run and handed to the page through the URL it opens, so
another process on the machine cannot drive the API or read the library.
"""

from __future__ import annotations

import json
import mimetypes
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
from ..library import LiveryLibrary
from ..preview import HAVE_PILLOW, thumbnail

STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY_BYTES = 64 * 1024


class Api:
    """Request handlers, kept free of HTTP details so they stay testable."""

    def __init__(self, library: LiveryLibrary, shutdown: threading.Event) -> None:
        self.library = library
        self.shutdown = shutdown

    def state(self, query: dict) -> dict:
        config = self.library.config
        data = {
            "version": __version__,
            "configured": self.library.configured,
            "xplane_path": config.xplane_path,
            "recent_paths": config.recent_paths,
            "disabled_dir_name": config.disabled_dir_name,
            "thumbnails": HAVE_PILLOW,
        }
        if not self.library.configured:
            data["detected"] = [v.to_dict() for v in self.library.detect()]
        return data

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
        self._send(status, payload, "application/json; charset=utf-8")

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
            match = re.fullmatch(r"/api/thumb/([0-9a-f]{6,32})", path)
            if match:
                return self._serve_thumb(match.group(1))
        except ActionError as exc:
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
            body = self._read_body()
            if path == "/api/setup":
                return self._json(self.api.setup(body))
            if path == "/api/validate":
                return self._json(self.api.validate(body))
            if path == "/api/quit":
                self.api.shutdown.set()
                return self._json({"ok": True})
            match = re.fullmatch(r"/api/livery/([0-9a-f]{6,32})/(\w+)", path)
            if match:
                return self._json(self.api.livery_action(match.group(1), match.group(2), body))
            match = re.fullmatch(r"/api/trash/(\w+)", path)
            if match:
                return self._json(self.api.trash_action(match.group(1), body))
        except ActionError as exc:
            return self._error(str(exc))
        except Exception as exc:  # pragma: no cover - last-resort guard
            return self._error(f"Unexpected error: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)
        return self._error("Not found", HTTPStatus.NOT_FOUND)

    # --- content -------------------------------------------------------------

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
        except ActionError as exc:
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
) -> int:
    """Run the UI until Ctrl+C or the Quit button."""
    chosen_port = _pick_port(host, port or library.config.port)
    token = secrets.token_urlsafe(24)
    shutdown = threading.Event()
    api = Api(library, shutdown)
    handler = partial(Handler, api=api, token=token)
    httpd = ThreadingHTTPServer((host, chosen_port), handler)
    httpd.daemon_threads = True

    url = f"http://{host}:{chosen_port}/?t={token}"
    lines = [f"LiveryManager {__version__}", f"  Open: {url}"]
    if not library.configured:
        lines.append("  First run - the page will help you find your X-Plane folder.")
    else:
        lines.append(f"  X-Plane: {library.config.xplane_path}")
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
        httpd.shutdown()
        httpd.server_close()
    return 0
