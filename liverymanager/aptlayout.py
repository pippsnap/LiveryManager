"""One airport's layout, read straight out of X-Plane's ``apt.dat``.

``airports.py`` reads the same file for positions and records, per airport,
the byte range its block occupies. That is what makes this affordable: drawing
Zurich means seeking to one offset and parsing ~13,000 lines, not walking
380 MB again.

Row codes are documented in docs/XPLANE_LIVERIES.md and were checked against
a real 12.1 install rather than the spec. The ones that matter here:

* ``100``/``102``  a land runway and a helipad, both carrying their corners
* ``110``/``120``/``130``  a paved polygon, a painted line, the airport fence,
  each followed by a chain of node rows
* ``111``-``116``  those nodes: plain, bezier, ring-closing, chain-ending
* ``1300``/``1301``  a parking position and its size/operator metadata
* ``1050``-``1056`` (and legacy ``50``-``56``) the published frequencies
* ``14``/``18``/``19``  tower, beacon, windsocks

Coordinates leave here as flat ``[lon, lat, lon, lat, ...]`` arrays rounded to
six decimals - about 10 cm, well under the accuracy of the source - because a
big airport is tens of thousands of points and the browser has to fetch them.

Nothing here writes: the file is opened read-only and the sim never sees us.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

#: Node rows, and the subsets that carry a bezier control point, close a ring,
#: or end a chain. A ring-closing node also ends the chain it is in.
_NODES = frozenset({111, 112, 113, 114, 115, 116})
_BEZIER = frozenset({112, 114, 116})
_CLOSES = frozenset({113, 114})
_ENDS = frozenset({113, 114, 115, 116})

#: How many straight segments a bezier is flattened into. The curves are a few
#: tens of metres across, so 10 is already below what a screen can show; the
#: payload, not the eye, is the limit here.
_CURVE_STEPS = 10

#: apt.dat frequency rows. The 1050 series is in kHz (8.33 kHz-capable), the
#: legacy 50 series in units of 10 kHz. Both name the same seven roles.
_FREQ_KINDS = {0: "ATIS", 1: "UNICOM", 2: "DEL", 3: "GND", 4: "TWR", 5: "APP", 6: "DEP"}


def _f(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        return 0.0


def _i(value: str) -> int:
    try:
        return int(float(value))
    except ValueError:
        return 0


@dataclass
class _Node:
    lon: float
    lat: float
    ctrl: tuple[float, float] | None      # the outgoing bezier handle, if any
    line: int                             # painted marking carried from here on
    closes: bool


def _node(fields: list[str], code: int) -> _Node:
    lat, lon = _f(fields[1]), _f(fields[2])
    ctrl = None
    rest = 3
    if code in _BEZIER and len(fields) >= 5:
        ctrl = (_f(fields[4]), _f(fields[3]))
        rest = 5
    # A node carries up to two attributes: a line type and a light type. With
    # only one present the value says which it is - lights are numbered from
    # 100 up, paint stops at 99.
    line = 0
    if len(fields) > rest + 1:
        line = _i(fields[rest])
    elif len(fields) > rest:
        single = _i(fields[rest])
        line = 0 if single >= 100 else single
    return _Node(lon, lat, ctrl, line, code in _CLOSES)


def _mirror(node: _Node) -> tuple[float, float]:
    """The incoming handle of a bezier node: its outgoing one, reflected."""
    assert node.ctrl is not None
    return (2 * node.lon - node.ctrl[0], 2 * node.lat - node.ctrl[1])


def _curve(a: _Node, b: _Node) -> list[tuple[float, float]]:
    """The points between two nodes, straight or bezier as the handles say.

    Only ``a``'s trailing point is omitted - the caller has already emitted it
    - so segments chain without repeating a vertex.
    """
    p0, p3 = (a.lon, a.lat), (b.lon, b.lat)
    if a.ctrl is None and b.ctrl is None:
        return [p3]
    if a.ctrl is not None and b.ctrl is not None:
        p1, p2 = a.ctrl, _mirror(b)
        cubic = True
    else:
        p1 = a.ctrl if a.ctrl is not None else _mirror(b)
        p2 = p1
        cubic = False
    out: list[tuple[float, float]] = []
    for step in range(1, _CURVE_STEPS + 1):
        t = step / _CURVE_STEPS
        u = 1 - t
        if cubic:
            w = (u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t)
            out.append((
                w[0] * p0[0] + w[1] * p1[0] + w[2] * p2[0] + w[3] * p3[0],
                w[0] * p0[1] + w[1] * p1[1] + w[2] * p2[1] + w[3] * p3[1],
            ))
        else:
            w = (u * u, 2 * u * t, t * t)
            out.append((
                w[0] * p0[0] + w[1] * p1[0] + w[2] * p3[0],
                w[0] * p0[1] + w[1] * p1[1] + w[2] * p3[1],
            ))
    return out


def _flatten(nodes: list[_Node]) -> tuple[list[float], list[tuple[int, int]]]:
    """A node chain as a flat coordinate array, plus its painted runs.

    A run is ``(line_type, index of its first coordinate)``; the run ends where
    the next one starts. Markings are drawn from these rather than from the
    nodes, because a bezier's paint has to follow the curve.
    """
    if len(nodes) < 2:
        return [], []
    flat: list[float] = [round(nodes[0].lon, 6), round(nodes[0].lat, 6)]
    runs: list[tuple[int, int]] = [(nodes[0].line, 0)]
    pairs = list(zip(nodes, nodes[1:]))
    if nodes[-1].closes:
        pairs.append((nodes[-1], nodes[0]))
    for a, b in pairs:
        for lon, lat in _curve(a, b):
            flat.append(round(lon, 6))
            flat.append(round(lat, 6))
        if b.line != runs[-1][0]:
            runs.append((b.line, len(flat) // 2 - 1))
    return flat, runs


def _paint(flat: list[float], runs: list[tuple[int, int]], out: list[dict]) -> None:
    """Split a flattened chain into one entry per painted marking type."""
    total = len(flat) // 2
    for index, (line, start) in enumerate(runs):
        if not line:
            continue
        stop = runs[index + 1][1] if index + 1 < len(runs) else total - 1
        if stop <= start:
            continue
        out.append({"t": line, "c": flat[start * 2:(stop + 1) * 2]})


# --- runway geometry ---------------------------------------------------------

_R_EARTH = 6371008.8


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _R_EARTH * math.asin(math.sqrt(a))


def _offset(lat: float, lon: float, bearing_deg: float, metres: float) -> tuple[float, float]:
    """A point ``metres`` away on a bearing. Flat-earth is fine over a runway."""
    b = math.radians(bearing_deg)
    dlat = metres * math.cos(b) / _R_EARTH
    dlon = metres * math.sin(b) / (_R_EARTH * math.cos(math.radians(lat)))
    return (lon + math.degrees(dlon), lat + math.degrees(dlat))


def _rectangle(lat1: float, lon1: float, lat2: float, lon2: float, width: float) -> list[float]:
    """The four corners of a strip of the given width between two points."""
    course = _bearing(lat1, lon1, lat2, lon2)
    half = max(width, 1.0) / 2
    corners = [
        _offset(lat1, lon1, course - 90, half), _offset(lat1, lon1, course + 90, half),
        _offset(lat2, lon2, course + 90, half), _offset(lat2, lon2, course - 90, half),
    ]
    return [round(v, 6) for lon, lat in corners for v in (lon, lat)]


# --- the parse ---------------------------------------------------------------

@dataclass
class Layout:
    """Everything the map draws for one airport, ready to serialise."""

    icao: str = ""
    name: str = ""
    kind: str = "land"
    elev_ft: float = 0.0
    lat: float = 0.0
    lon: float = 0.0
    city: str = ""
    country: str = ""
    runways: list[dict] = field(default_factory=list)
    helipads: list[dict] = field(default_factory=list)
    pavements: list[dict] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    boundary: list[list[float]] = field(default_factory=list)
    starts: list[dict] = field(default_factory=list)
    freqs: list[dict] = field(default_factory=list)
    windsocks: list[float] = field(default_factory=list)
    tower: dict | None = None
    beacon: dict | None = None

    def to_dict(self) -> dict:
        return {
            "icao": self.icao, "name": self.name, "kind": self.kind,
            "elevFt": self.elev_ft, "lat": self.lat, "lon": self.lon,
            "city": self.city, "country": self.country,
            "runways": self.runways, "helipads": self.helipads,
            "pavements": self.pavements, "lines": self.lines,
            "boundary": self.boundary, "starts": self.starts,
            "freqs": self.freqs, "windsocks": self.windsocks,
            "tower": self.tower, "beacon": self.beacon,
        }


def parse_layout(text: str) -> Layout:
    """Parse one airport's block of apt.dat - header row through to the last row."""
    layout = Layout()
    rows: list[list[str]] = []
    for raw in text.splitlines():
        fields = raw.split()
        if fields:
            rows.append(fields)

    sum_lat = sum_lon = 0.0
    fixes = 0
    index = 0
    while index < len(rows):
        fields = rows[index]
        index += 1
        code = _i(fields[0])

        if code in _NODES:
            continue  # an orphan chain - its header was skipped or malformed

        if code in (1, 16, 17) and len(fields) >= 5:
            layout.kind = {1: "land", 16: "sea", 17: "heliport"}[code]
            layout.elev_ft = _f(fields[1])
            layout.icao = fields[4]
            layout.name = " ".join(fields[5:])

        elif code == 100 and len(fields) >= 26:
            ends = [
                {"name": fields[8], "lat": _f(fields[9]), "lon": _f(fields[10]),
                 "dthrM": _f(fields[11]), "markings": _i(fields[13]), "lighting": _i(fields[14])},
                {"name": fields[17], "lat": _f(fields[18]), "lon": _f(fields[19]),
                 "dthrM": _f(fields[20]), "markings": _i(fields[22]), "lighting": _i(fields[23])},
            ]
            width = _f(fields[1])
            length = _distance(ends[0]["lat"], ends[0]["lon"], ends[1]["lat"], ends[1]["lon"])
            layout.runways.append({
                "ends": ends, "widthM": width, "surface": _i(fields[2]),
                "lengthM": round(length, 1),
                "bearing": round(_bearing(ends[0]["lat"], ends[0]["lon"],
                                          ends[1]["lat"], ends[1]["lon"]), 1),
                "centreLights": _i(fields[5]) != 0, "edgeLights": _i(fields[6]) != 0,
                "poly": _rectangle(ends[0]["lat"], ends[0]["lon"],
                                   ends[1]["lat"], ends[1]["lon"], width),
            })
            for end in ends:
                sum_lat += end["lat"]
                sum_lon += end["lon"]
            fixes += 2

        elif code == 101 and len(fields) >= 6:      # water runway: name, then both ends
            width = _f(fields[1])
            lat1, lon1, lat2, lon2 = (_f(fields[3]), _f(fields[4]), _f(fields[6]), _f(fields[7])) \
                if len(fields) >= 8 else (_f(fields[3]), _f(fields[4]), _f(fields[3]), _f(fields[4]))
            layout.runways.append({
                "ends": [{"name": fields[2], "lat": lat1, "lon": lon1, "dthrM": 0.0,
                          "markings": 0, "lighting": 0},
                         {"name": fields[5] if len(fields) >= 8 else "", "lat": lat2, "lon": lon2,
                          "dthrM": 0.0, "markings": 0, "lighting": 0}],
                "widthM": width, "surface": 13, "lengthM": round(_distance(lat1, lon1, lat2, lon2), 1),
                "bearing": round(_bearing(lat1, lon1, lat2, lon2), 1),
                "centreLights": False, "edgeLights": False,
                "poly": _rectangle(lat1, lon1, lat2, lon2, width),
            })
            sum_lat += lat1 + lat2
            sum_lon += lon1 + lon2
            fixes += 2

        elif code == 102 and len(fields) >= 8:
            lat, lon = _f(fields[2]), _f(fields[3])
            heading, length, width = _f(fields[4]), _f(fields[5]), _f(fields[6])
            half = length / 2
            near = _offset(lat, lon, heading + 180, half)
            far = _offset(lat, lon, heading, half)
            layout.helipads.append({
                "name": fields[1], "lat": lat, "lon": lon, "headingDeg": heading,
                "lengthM": length, "widthM": width, "surface": _i(fields[7]),
                "poly": _rectangle(near[1], near[0], far[1], far[0], width),
            })
            sum_lat += lat
            sum_lon += lon
            fixes += 1

        elif code in (110, 120, 130):
            surface = _i(fields[1]) if code == 110 and len(fields) >= 2 else 0
            rings: list[list[float]] = []
            while index < len(rows) and _i(rows[index][0]) in _NODES:
                nodes: list[_Node] = []
                while index < len(rows):
                    node_code = _i(rows[index][0])
                    if node_code not in _NODES:
                        break
                    nodes.append(_node(rows[index], node_code))
                    index += 1
                    if node_code in _ENDS:
                        break
                flat, runs = _flatten(nodes)
                if not flat:
                    continue
                _paint(flat, runs, layout.lines)
                if nodes[-1].closes:
                    rings.append(flat)
            if code == 110 and rings:
                layout.pavements.append({"surface": surface, "rings": rings})
            elif code == 130 and rings:
                layout.boundary = rings

        elif code == 1300 and len(fields) >= 7:
            layout.starts.append({
                "lat": _f(fields[1]), "lon": _f(fields[2]), "headingDeg": _f(fields[3]),
                "kind": fields[4], "types": fields[5], "name": " ".join(fields[6:]),
                "size": "", "ops": "", "airlines": "",
            })

        elif code == 1301 and layout.starts and len(fields) >= 3:
            layout.starts[-1]["size"] = fields[1]
            layout.starts[-1]["ops"] = fields[2]
            layout.starts[-1]["airlines"] = " ".join(fields[3:]).upper()

        elif code == 1302 and len(fields) >= 3:
            if fields[1] == "city":
                layout.city = " ".join(fields[2:])
            elif fields[1] == "country":
                layout.country = " ".join(fields[3:]) or " ".join(fields[2:])

        elif code in (14, 18, 19) and len(fields) >= 3:
            spot = {"lat": _f(fields[1]), "lon": _f(fields[2])}
            if code == 14:
                spot["heightFt"] = _f(fields[3]) if len(fields) >= 4 else 0.0
                layout.tower = spot
            elif code == 18:
                layout.beacon = spot
            else:
                layout.windsocks.extend([round(spot["lon"], 6), round(spot["lat"], 6)])

        elif len(fields) >= 3 and (50 <= code <= 56 or 1050 <= code <= 1056):
            raw = _i(fields[1])
            mhz = raw / 1000 if code >= 1050 else raw / 100
            layout.freqs.append({
                "kind": _FREQ_KINDS.get((code - 1050) if code >= 1050 else (code - 50), ""),
                "mhz": round(mhz, 3), "name": " ".join(fields[2:]),
            })

    if fixes:
        layout.lat = round(sum_lat / fixes, 6)
        layout.lon = round(sum_lon / fixes, 6)
    return layout


def read_layout(path: Path, offset: int, size: int) -> Layout | None:
    """Parse the airport whose block starts at ``offset`` and runs ``size`` bytes."""
    if size <= 0:
        return None
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            raw = handle.read(size)
    except OSError:
        return None
    layout = parse_layout(raw.decode("utf-8", "replace"))
    return layout if layout.icao else None
