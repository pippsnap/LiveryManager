"""The live link to a running X-Plane, for the moving map.

X-Plane has shipped a web server since 12.1.1, so nothing is installed into
the sim: this opens one WebSocket to it, subscribes to about twenty datarefs,
and keeps the latest value of each. The web UI fans that out to the browser.
Reading the sim costs it almost nothing, and this module never writes to it -
no dataref is ever set, no command ever sent.

Two facts about the sim's API drive the shape of this:

* Dataref *ids* are assigned per session, so they must be re-resolved on every
  reconnect. Caching them across a sim restart subscribes to the wrong values.
* The sim only sends datarefs whose value **changed**, so updates are merged
  into the state, never replace it.
"""

from __future__ import annotations

import base64
import json
import math
import threading
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

from .wsclient import WebSocket, WebSocketError

MS_TO_KT = 1.943844
M_TO_FT = 3.280839895

#: key -> candidate dataref names, first one the sim knows wins. The lists
#: cover XP11/XP12 naming and aircraft that expose only some of these;
#: anything that does not resolve is simply left out.
REFS: dict[str, tuple[str, ...]] = {
    "lat": ("sim/flightmodel/position/latitude",),
    "lon": ("sim/flightmodel/position/longitude",),
    "elevM": ("sim/flightmodel/position/elevation",),
    "aglM": ("sim/flightmodel/position/y_agl",),
    "altFt": ("sim/cockpit2/gauges/indicators/altitude_ft_pilot",),
    "hdgTrue": ("sim/flightmodel/position/psi",),
    "track": ("sim/flightmodel/position/hpath",),
    "pitch": ("sim/flightmodel/position/theta",),
    "roll": ("sim/flightmodel/position/phi",),
    "gsMs": ("sim/flightmodel/position/groundspeed",),
    "tasMs": ("sim/flightmodel/position/true_airspeed",),
    "iasKt": ("sim/flightmodel/position/indicated_airspeed",),
    "vsFpm": ("sim/flightmodel/position/vh_ind_fpm",),
    "oatC": ("sim/cockpit2/temperature/outside_air_temp_degc",
             "sim/weather/aircraft/temperature_ambient_deg_c",
             "sim/weather/temperature_ambient_c"),
    "windKt": ("sim/cockpit2/gauges/indicators/wind_speed_kts",),
    "windDir": ("sim/cockpit2/gauges/indicators/wind_heading_deg_mag",),
    "zuluSec": ("sim/time/zulu_time_sec",),
    "localSec": ("sim/time/local_time_sec",),
    "dateDays": ("sim/time/local_date_days",),
    # X-Plane's flight clock is the elapsed time for the current flight, not
    # wall-clock time since the map page happened to open.
    "flightTimeSec": ("sim/time/total_flight_time_sec",),
    "paused": ("sim/time/paused",),
    "onGround": ("sim/flightmodel/failures/onground_any",),
    "acf": ("sim/aircraft/view/acf_descrip",),
    "tail": ("sim/aircraft/view/acf_tailnum",),
    "engines": ("sim/aircraft/engine/acf_num_engines",),
}

#: String datarefs arrive base64-encoded and NUL-padded.
STRING_KEYS = ("acf", "tail")

RECONNECT_SECONDS = 3.0
#: No packet for this long means the sim is paused, gone, or the aircraft was
#: swapped; the page dims the readouts rather than showing a frozen position.
STALE_SECONDS = 2.0

#: Below this ground speed, X-Plane's hpath is not a track at all. It is the
#: direction of a velocity vector that is numerical noise when the aircraft is
#: not moving: parked at MMMY with a steady heading of 31.3 deg, hpath was
#: measured swinging 76 -> 296 -> 123 -> 305 within a couple of seconds, which
#: spun the map and the aircraft icon on the spot. Standing still, the nose is
#: the only honest answer. Five knots is walking pace - slower than any taxi
#: where the difference between nose and track matters.
TRACK_VALID_KT = 5.0


def _decode_string(value) -> str | None:
    if not isinstance(value, str):
        return value or None
    try:
        text = base64.b64decode(value).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return None
    return text.split("\0", 1)[0].strip() or None


class SimLink:
    """Holds one connection to X-Plane and the latest value of each dataref."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8086,
        api_version: str = "v3",
        mock: bool = False,
        mock_speed: float = 60.0,
        mock_acf: str = "Boeing 737-800",
        mock_engines: int = 2,
        reconnect_seconds: float = RECONNECT_SECONDS,
    ) -> None:
        self.host = host
        self.port = port
        self.api_version = api_version
        self.mock = mock
        self.mock_speed = mock_speed
        self.mock_acf = mock_acf
        self.mock_engines = mock_engines
        self.reconnect_seconds = reconnect_seconds

        self._raw: dict[str, object] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._socket: WebSocket | None = None
        self.connected = False
        self.last_packet_at = 0.0
        self.missing: list[str] = []
        #: Last connection error, shown in the UI instead of a silent nothing.
        self.note = ""

    # --- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        target = self._mock_loop if self.mock else self._sim_loop
        self._thread = threading.Thread(target=target, name="simlink", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        socket_ = self._socket
        if socket_ is not None:
            socket_.close()  # unblocks the reader, which is parked in recv()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # --- state ---------------------------------------------------------------

    def _set(self, values: dict) -> None:
        with self._lock:
            self._raw.update(values)
        self.last_packet_at = time.time()

    def snapshot(self) -> dict:
        """The state the page draws from, in the units it wants."""
        with self._lock:
            raw = dict(self._raw)

        def num(key, default=0.0) -> float:
            value = raw.get(key)
            return float(value) if isinstance(value, (int, float)) else default

        elev_m = num("elevM")
        heading = num("hdgTrue")
        ground_kt = num("gsMs") * MS_TO_KT
        track = num("track", heading) if ground_kt >= TRACK_VALID_KT else heading
        has_fix = isinstance(raw.get("lat"), (int, float))
        return {
            "t": time.time() * 1000.0,
            "connected": self.connected or self.mock,
            "source": "mock" if self.mock else "x-plane",
            "stale": (not self.mock) and (time.time() - self.last_packet_at) > STALE_SECONDS,
            "note": self.note,
            "lat": num("lat") if has_fix else None,
            "lon": num("lon") if has_fix else None,
            "altFt": num("altFt") or elev_m * M_TO_FT,
            "elevM": elev_m,
            "aglFt": num("aglM") * M_TO_FT,
            "hdgTrue": heading,
            "track": track,
            "pitch": num("pitch"),
            "roll": num("roll"),
            "gsKt": ground_kt,
            "tasKt": num("tasMs") * MS_TO_KT,
            "iasKt": num("iasKt"),
            "vsFpm": num("vsFpm"),
            "oatC": num("oatC") if "oatC" in raw else None,
            "windKt": num("windKt") if "windKt" in raw else None,
            "windDir": num("windDir") if "windDir" in raw else None,
            "zuluSec": num("zuluSec") if "zuluSec" in raw else None,
            "localSec": num("localSec") if "localSec" in raw else None,
            "dateDays": num("dateDays") if "dateDays" in raw else None,
            "flightTimeSec": num("flightTimeSec") if "flightTimeSec" in raw else None,
            "paused": bool(raw.get("paused")),
            "onGround": bool(raw.get("onGround")),
            "acf": _decode_string(raw.get("acf")),
            "tail": _decode_string(raw.get("tail")),
            "engines": raw.get("engines"),
        }

    # --- the real sim --------------------------------------------------------

    @property
    def rest_base(self) -> str:
        return f"http://{self.host}:{self.port}/api/{self.api_version}"

    def resolve_datarefs(self) -> dict[str, str]:
        """Ask the sim for the id of every dataref we want, this session."""
        names = [name for candidates in REFS.values() for name in candidates]
        query = "&".join(f"filter%5Bname%5D={quote(n, safe='')}" for n in names)
        # "Connection: close" is load-bearing. X-Plane will not accept the
        # WebSocket upgrade while the keep-alive socket from this (large)
        # query is still open, and the connect then fails silently forever.
        request = Request(
            f"{self.rest_base}/datarefs?{query}&fields=id,name",
            headers={"Accept": "application/json", "Connection": "close"},
        )
        with urlopen(request, timeout=8) as response:
            body = json.loads(response.read().decode("utf-8"))

        by_name = {entry["name"]: entry["id"] for entry in body.get("data", [])}
        mapping: dict[str, str] = {}
        missing: list[str] = []
        for key, candidates in REFS.items():
            hit = next((n for n in candidates if n in by_name), None)
            if hit is None:
                missing.append(key)
            else:
                mapping[str(by_name[hit])] = key
        self.missing = missing
        return mapping

    def _sim_loop(self) -> None:
        request_id = 1
        while not self._stop.is_set():
            try:
                id_to_key = self.resolve_datarefs()
            except Exception as exc:
                self.connected = False
                self.note = f"waiting for X-Plane on {self.host}:{self.port} ({exc})"
                self._stop.wait(self.reconnect_seconds)
                continue

            try:
                socket_ = WebSocket(f"ws://{self.host}:{self.port}/api/{self.api_version}")
            except (WebSocketError, OSError) as exc:
                self.connected = False
                self.note = f"X-Plane refused the connection: {exc}"
                self._stop.wait(self.reconnect_seconds)
                continue

            self._socket = socket_
            self.connected = True
            self.note = ""
            try:
                socket_.send(json.dumps({
                    "req_id": request_id,
                    "type": "dataref_subscribe_values",
                    "params": {"datarefs": [{"id": int(i)} for i in id_to_key]},
                }))
                request_id += 1
                self._read_updates(socket_, id_to_key)
            except (WebSocketError, OSError, ValueError) as exc:
                self.note = f"lost X-Plane: {exc}"
            finally:
                self.connected = False
                self._socket = None
                socket_.close()
            if not self._stop.is_set():
                self._stop.wait(self.reconnect_seconds)

    def _read_updates(self, socket_: WebSocket, id_to_key: dict[str, str]) -> None:
        while not self._stop.is_set():
            message = socket_.receive()
            if message is None:
                return
            try:
                payload = json.loads(message)
            except ValueError:
                continue
            if payload.get("type") == "result" and payload.get("success") is False:
                self.note = f"X-Plane rejected a request: {payload.get('error_message')}"
                continue
            if payload.get("type") != "dataref_update_values":
                continue
            updates = {}
            for dataref_id, value in (payload.get("data") or {}).items():
                key = id_to_key.get(str(dataref_id))
                if key:
                    updates[key] = value
            if updates:
                self._set(updates)

    # --- the mock ------------------------------------------------------------

    def _mock_loop(self) -> None:
        """Fly LSZH -> OMDB on a great circle, so the map can be worked on
        without starting the sim."""
        lat1, lon1 = math.radians(47.4647), math.radians(8.5492)
        lat2, lon2 = math.radians(25.2528), math.radians(55.3644)
        angle = 2 * math.asin(math.sqrt(
            math.sin((lat2 - lat1) / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2))
        total_nm = angle * 6371000 / 1852
        cruise_kt = 460.0
        duration = total_nm / cruise_kt * 3600

        def point(fraction: float) -> tuple[float, float]:
            a = math.sin((1 - fraction) * angle) / math.sin(angle)
            b = math.sin(fraction * angle) / math.sin(angle)
            x = a * math.cos(lat1) * math.cos(lon1) + b * math.cos(lat2) * math.cos(lon2)
            y = a * math.cos(lat1) * math.sin(lon1) + b * math.cos(lat2) * math.sin(lon2)
            z = a * math.sin(lat1) + b * math.sin(lat2)
            return math.atan2(z, math.hypot(x, y)), math.atan2(y, x)

        elapsed = 0.0
        while not self._stop.is_set():
            elapsed = (elapsed + 0.1 * self.mock_speed) % duration
            fraction = elapsed / duration
            lat, lon = point(fraction)
            ahead_lat, ahead_lon = point(min(1.0, fraction + 0.0005))
            delta = ahead_lon - lon
            track = math.degrees(math.atan2(
                math.sin(delta) * math.cos(ahead_lat),
                math.cos(lat) * math.sin(ahead_lat)
                - math.sin(lat) * math.cos(ahead_lat) * math.cos(delta))) % 360

            profile = min(1.0, fraction / 0.06, (1 - fraction) / 0.09)
            alt_ft = 500 + profile * 37500
            self._set({
                "lat": math.degrees(lat), "lon": math.degrees(lon),
                "elevM": alt_ft / M_TO_FT, "altFt": alt_ft, "aglM": alt_ft / M_TO_FT,
                "hdgTrue": track, "track": track,
                "pitch": 8 * (1 - profile) if profile < 1 else 2.5,
                "roll": math.sin(elapsed / 90) * 1.5,
                "gsMs": (120 + profile * (cruise_kt - 120)) / MS_TO_KT,
                "tasMs": (130 + profile * 480) / MS_TO_KT,
                "iasKt": 180 + profile * 100,
                "vsFpm": 2200 if profile < 1 and fraction < 0.5 else (-1800 if profile < 1 else 0),
                "oatC": 15 - (alt_ft / 1000) * 1.98,
                "windKt": 45 + math.sin(elapsed / 400) * 20, "windDir": 280,
                "zuluSec": (36000 + elapsed) % 86400,
                "localSec": (36000 + elapsed + 7200) % 86400,
                "dateDays": 172, "flightTimeSec": elapsed,
                "paused": 0, "onGround": 1 if fraction < 0.004 else 0,
                "acf": base64.b64encode(self.mock_acf.encode()).decode(),
                "tail": base64.b64encode(b"HB-IFE").decode(),
                "engines": self.mock_engines,
            })
            self.connected = True
            self._stop.wait(0.1)
