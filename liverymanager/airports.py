"""The airport index the moving map looks codes up in.

X-Plane ships every airport it knows about in one ``apt.dat``, so the map does
not need an airport database of its own: it reads the sim's, which means
scenery the user installed is found too. The file is ~380 MB, so the parse
happens once in a background thread and the result is cached; the cache is
keyed on the file's path, size and mtime, so a scenery update re-parses it.

Positions are the average of the runway thresholds, i.e. the middle of the
field rather than a gate or the tower.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from pathlib import Path

from . import aptlayout
from .config import cache_dir

#: Where X-Plane keeps the global airport file, best source first. Verified
#: against a real 12.1 install - see docs/XPLANE_LIVERIES.md.
APT_CANDIDATES = (
    ("Custom Scenery", "Global Airports", "Earth nav data", "apt.dat"),
    ("Global Scenery", "Global Airports", "Earth nav data", "apt.dat"),
    ("Resources", "default scenery", "default apt dat", "Earth nav data", "apt.dat"),
)

#: Row codes that start an airport, and the ones that carry a position.
_HEADERS = (b"1", b"16", b"17")
_WANTED = (b"1 ", b"16 ", b"17 ", b"100 ", b"101 ", b"102 ", b"1302 ")

#: Used when there is no X-Plane folder yet, or its apt.dat is missing. Enough
#: to fly the common city pairs; the real index replaces this entirely.
FALLBACK: dict[str, tuple[str, float, float]] = {
    "LSZH": ("Zurich", 47.4647, 8.5492), "LSGG": ("Geneva", 46.2381, 6.1089),
    "LFSB": ("Basel Mulhouse", 47.5896, 7.5299), "LSZB": ("Bern Belp", 46.9141, 7.4971),
    "EDDF": ("Frankfurt", 50.0333, 8.5706), "EDDM": ("Munich", 48.3538, 11.7861),
    "EGLL": ("London Heathrow", 51.4706, -0.4619), "EGKK": ("London Gatwick", 51.1481, -0.1903),
    "LFPG": ("Paris Charles de Gaulle", 49.0128, 2.55), "EHAM": ("Amsterdam Schiphol", 52.3086, 4.7639),
    "LEMD": ("Madrid Barajas", 40.4719, -3.5626), "LEBL": ("Barcelona", 41.2971, 2.0785),
    "LIRF": ("Rome Fiumicino", 41.8003, 12.2389), "LIMC": ("Milan Malpensa", 45.6306, 8.7281),
    "LOWW": ("Vienna", 48.1103, 16.5697), "EKCH": ("Copenhagen", 55.6181, 12.6561),
    "ESSA": ("Stockholm Arlanda", 59.6519, 17.9186), "ENGM": ("Oslo Gardermoen", 60.1939, 11.1004),
    "LTFM": ("Istanbul", 41.2753, 28.7519), "UUEE": ("Moscow Sheremetyevo", 55.9726, 37.4146),
    "OMDB": ("Dubai", 25.2528, 55.3644), "OTHH": ("Doha Hamad", 25.2731, 51.6081),
    "OERK": ("Riyadh", 24.9576, 46.6988), "HECA": ("Cairo", 30.1219, 31.4056),
    "FAOR": ("Johannesburg", -26.1392, 28.246), "DNMM": ("Lagos", 6.5774, 3.3212),
    "VIDP": ("Delhi", 28.5665, 77.1031), "VABB": ("Mumbai", 19.0887, 72.8679),
    "VHHH": ("Hong Kong", 22.3089, 113.9145), "WSSS": ("Singapore Changi", 1.3502, 103.9944),
    "RJTT": ("Tokyo Haneda", 35.5523, 139.7798), "RJAA": ("Tokyo Narita", 35.7647, 140.3864),
    "RKSI": ("Seoul Incheon", 37.4692, 126.4505), "ZBAA": ("Beijing Capital", 40.0801, 116.5846),
    "ZSPD": ("Shanghai Pudong", 31.1443, 121.8083), "VTBS": ("Bangkok Suvarnabhumi", 13.6811, 100.7473),
    "YSSY": ("Sydney", -33.9461, 151.1772), "YMML": ("Melbourne", -37.6733, 144.8433),
    "NZAA": ("Auckland", -37.0081, 174.7917),
    "KJFK": ("New York JFK", 40.6398, -73.7789), "KEWR": ("Newark", 40.6925, -74.1687),
    "KBOS": ("Boston Logan", 42.3629, -71.0064), "KIAD": ("Washington Dulles", 38.9445, -77.4558),
    "KATL": ("Atlanta", 33.6367, -84.4281), "KORD": ("Chicago O'Hare", 41.9786, -87.9048),
    "KDFW": ("Dallas Fort Worth", 32.8968, -97.038), "KDEN": ("Denver", 39.8617, -104.6732),
    "KLAX": ("Los Angeles", 33.9425, -118.4081), "KSFO": ("San Francisco", 37.6189, -122.375),
    "KSEA": ("Seattle Tacoma", 47.4489, -122.3094), "KMIA": ("Miami", 25.7932, -80.2906),
    "CYYZ": ("Toronto Pearson", 43.6772, -79.6306), "CYVR": ("Vancouver", 49.1939, -123.1844),
    "SBGR": ("Sao Paulo Guarulhos", -23.4356, -46.4731), "SAEZ": ("Buenos Aires Ezeiza", -34.8222, -58.5358),
    "SCEL": ("Santiago", -33.393, -70.7858), "MMMX": ("Mexico City", 19.4363, -99.0721),
    "BIKF": ("Keflavik", 63.985, -22.6056), "LPPT": ("Lisbon", 38.7813, -9.1359),
    "GCLP": ("Gran Canaria", 27.9319, -15.3866), "FIMP": ("Mauritius", -20.4302, 57.6836),
}


@dataclass
class Airport:
    icao: str
    name: str
    lat: float
    lon: float
    elev: float = 0.0
    #: Where this airport's rows sit in apt.dat. Recorded on the way past so
    #: the layout of one field can be read back with a seek instead of a
    #: second walk over 380 MB - see ``aptlayout``. Zero means "not from a
    #: file", which is the built-in list and is why it has no layout.
    off: int = 0
    size: int = 0

    def to_dict(self) -> dict:
        return {"icao": self.icao, "name": self.name, "lat": self.lat,
                "lon": self.lon, "elev": self.elev}


def apt_dat_for(root: Path | None) -> Path | None:
    """The apt.dat inside an X-Plane install, or None if there isn't one."""
    if root is None:
        return None
    for parts in APT_CANDIDATES:
        candidate = Path(root, *parts)
        if candidate.is_file():
            return candidate
    return None


def cache_file() -> Path:
    return cache_dir() / "airports.json"


def _fallback() -> dict[str, Airport]:
    return {icao: Airport(icao, name, lat, lon) for icao, (name, lat, lon) in FALLBACK.items()}


def parse_apt_dat(path: Path) -> dict[str, Airport]:
    """Read every land, sea and heliport out of an apt.dat.

    Rows are whitespace-separated with a numeric code first. 1/16/17 open an
    airport (land, sea, helipad); 100 is a runway and carries both threshold
    coordinates; 101/102 are a water runway and a helipad. 1302 datum_lat/lon
    is the airport's own declared centre; it comes before the runways in the
    file, so it is held aside and used only for an airport that turns out to
    have no surface at all - averaging it in would drag the position off the
    field. Everything else - taxiways, lights, signs - is the bulk of the
    file and is skipped on the first byte, which is what keeps this to a few
    seconds over 380 MB.

    Each airport also gets the byte range its rows occupy, so that the full
    layout of one field - taxiways, markings, stands - can be read later with
    a seek rather than another pass over the whole file.
    """
    out: dict[str, Airport] = {}
    current: Airport | None = None
    sum_lat = sum_lon = 0.0
    count = 0
    datum: list[float | None] = [None, None]

    def flush(ends_at: int) -> None:
        nonlocal current, sum_lat, sum_lon, count
        if current is not None:
            current.size = max(0, ends_at - current.off)
            if count:
                current.lat = sum_lat / count
                current.lon = sum_lon / count
                out[current.icao] = current
            elif datum[0] is not None and datum[1] is not None:
                current.lat, current.lon = datum[0], datum[1]
                out[current.icao] = current
        current = None
        sum_lat = sum_lon = 0.0
        count = 0
        datum[0] = datum[1] = None

    def number(value: bytes) -> float:
        try:
            return float(value)
        except ValueError:
            return 0.0

    offset = 0
    with path.open("rb") as handle:
        for line in handle:
            here = offset
            offset += len(line)
            if not line.startswith(_WANTED):
                line = line.lstrip()
                if not line.startswith(_WANTED):
                    continue
            fields = line.split()
            code = fields[0]
            if code in _HEADERS:
                flush(here)
                if len(fields) < 5:
                    continue
                icao = fields[4].decode("utf-8", "replace")
                name = b" ".join(fields[5:]).decode("utf-8", "replace")
                current = Airport(icao, name, 0.0, 0.0, number(fields[1]), off=here)
            elif current is None:
                continue
            elif code == b"100" and len(fields) >= 20:
                sum_lat += number(fields[9]) + number(fields[18])
                sum_lon += number(fields[10]) + number(fields[19])
                count += 2
            elif code in (b"101", b"102") and len(fields) >= 4:
                sum_lat += number(fields[2])
                sum_lon += number(fields[3])
                count += 1
            elif code == b"1302" and len(fields) >= 3:
                if fields[1] == b"datum_lat":
                    datum[0] = number(fields[2])
                elif fields[1] == b"datum_lon":
                    datum[1] = number(fields[2])
    flush(offset)
    return out


class AirportIndex:
    """Lazily built, cached lookup from ICAO code to position.

    Building it takes seconds, so ``load`` is meant to run on a background
    thread; until it finishes, lookups answer from the built-in list rather
    than blocking the page.
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._airports: dict[str, Airport] = _fallback()
        self._layouts: dict[str, aptlayout.Layout] = {}
        self.source = "built-in"
        self.loaded = False

    @property
    def count(self) -> int:
        return len(self._airports)

    def get(self, icao: str) -> Airport | None:
        return self._airports.get((icao or "").strip().upper())

    def nearest(self, lat: float, lon: float, within_deg: float = 0.5) -> Airport | None:
        """Closest airport to a position, or None if nothing is near.

        Distance is compared in squared degrees with longitude scaled by the
        latitude, which is accurate enough at the ~30 nm cut-off and avoids a
        trig call per airport across a 35,000-entry index.
        """
        scale = math.cos(math.radians(lat))
        best: Airport | None = None
        best_d = within_deg * within_deg
        for airport in self._airports.values():
            d = (airport.lat - lat) ** 2 + ((airport.lon - lon) * scale) ** 2
            if d < best_d:
                best_d = d
                best = airport
        return best

    def layout(self, icao: str) -> "aptlayout.Layout | None":
        """The full field - runways, pavement, markings, stands - or None.

        Only airports that came out of an apt.dat have one: the built-in list
        is positions and nothing else. A handful are kept in memory because
        the map asks for the same two airports repeatedly, and parsing a big
        field is tens of milliseconds.
        """
        code = (icao or "").strip().upper()
        with self._lock:
            hit = self._layouts.get(code)
            airport = self._airports.get(code)
        if hit is not None:
            return hit
        path = apt_dat_for(self.root)
        if path is None or airport is None or not airport.size:
            return None
        parsed = aptlayout.read_layout(path, airport.off, airport.size)
        if parsed is None:
            return None
        with self._lock:
            if len(self._layouts) >= 4:
                self._layouts.pop(next(iter(self._layouts)))
            self._layouts[code] = parsed
        return parsed

    # --- building ------------------------------------------------------------

    def load(self) -> None:
        """Parse apt.dat, or read the cache if it still matches the file."""
        path = apt_dat_for(self.root)
        if path is None:
            with self._lock:
                self.loaded = True
            return
        try:
            stat = path.stat()
        except OSError:
            return
        # The version prefix retires caches written before the byte offsets
        # were recorded; without it they would answer "no layout" for ever.
        stamp = f"v2:{path}:{stat.st_size}:{int(stat.st_mtime)}"

        cached = self._read_cache(stamp)
        if cached is not None:
            self._adopt(cached, "cache")
            return
        try:
            parsed = parse_apt_dat(path)
        except OSError:
            return
        if not parsed:
            return
        self._adopt(parsed, str(path))
        self._write_cache(stamp, parsed)

    def _adopt(self, airports: dict[str, Airport], source: str) -> None:
        with self._lock:
            self._airports = airports
            self._layouts.clear()
            self.source = source
            self.loaded = True

    def _read_cache(self, stamp: str) -> dict[str, Airport] | None:
        try:
            raw = json.loads(cache_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if raw.get("stamp") != stamp:
            return None
        try:
            return {
                icao: Airport(icao, a["name"], a["lat"], a["lon"], a.get("elev", 0.0),
                              a.get("off", 0), a.get("size", 0))
                for icao, a in raw["data"].items()
            }
        except (KeyError, TypeError):
            return None

    def _write_cache(self, stamp: str, airports: dict[str, Airport]) -> None:
        path = cache_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            payload = {"stamp": stamp, "data": {
                i: {**a.to_dict(), "off": a.off, "size": a.size} for i, a in airports.items()
            }}
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass  # A cache we cannot write just means parsing again next time.
