"""A synthetic X-Plane installation for the tests.

Mirrors the real layout: a publisher folder with a Laminar aircraft, an
add-on sitting directly in Aircraft/ with several .acf variants, liveries with
and without textures, and the odd broken folder.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path

ACF_TEMPLATE = """I
1200 Version
ACF

PROPERTIES_BEGIN
P _blad/0/_Croot 0.008333334
P acf/_ICAO {icao}
P acf/_author {author}
P acf/_descrip {descrip}
P acf/_name {name}
P acf/_tailnum {tail}
P after/acf 1
PROPERTIES_END
"""


def write_acf(path: Path, name: str, icao: str = "C172", author: str = "Test Author") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        ACF_TEMPLATE.format(name=name, icao=icao, author=author, descrip=f"{name} description", tail="N12345"),
        encoding="utf-8",
    )


def write_livery(folder: Path, textures: int = 2, objects: bool = False, extra: dict | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(textures):
        (folder / f"paint{i or ''}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 512)
    if objects:
        obj = folder / "objects"
        obj.mkdir(exist_ok=True)
        (obj / "fuselage.dds").write_bytes(b"DDS " + b"0" * 2048)
    for name, content in (extra or {}).items():
        (folder / name).write_bytes(content if isinstance(content, bytes) else content.encode())
    return folder


#: Three airports covering the ways one can carry a position: a land airport
#: with a runway, a heliport, and one with nothing but a declared datum. The
#: taxiway row is there to be skipped.
APT_DAT = """I
1100 Version - synthetic test data

1    1416 0 0 LSZH Zurich
1302 datum_lat 47.400000
1302 datum_lon 8.500000
100 45.00 1 0 0.25 0 2 1 16 47.460000 8.550000 0.00 0.00 3 0 0 0 34 47.470000 8.560000 0.00 0.00 3 0 0 0
1050 125730 ATIS
1054 118100 TWR
14 47.462500 8.554500 138 0
19 47.463000 8.555000 0
110 1 0.25 0.00 taxiway
111 47.461000 8.551000 1
111 47.461500 8.551500
112 47.462000 8.552000 47.462100 8.552100
113 47.461200 8.552000
120 centreline paint
111 47.463000 8.553000 1
115 47.463500 8.553500
1300 47.462000 8.554000 120.5 gate jets Gate A1
1301 C airline swr baw
1    100 0 0 XHEL Helipad Field
102 H1 47.000000 9.000000 0.00 20.00 20.00 2 0 0.25 0
1    50 0 0 XNOP Datum Only Field
1302 datum_lat 10.500000
1302 datum_lon -20.250000
99
"""

#: A three-point plan in the format SimBrief and X-Plane write (1100).
FMS_PLAN = """I
1100 Version
CYCLE 2507
ADEP LSZH
DEPRWY RW16
ADES OMDB
DESRWY RW12L
NUMENR 3
1 LSZH ADEP 1416.000000 47.464700 8.549200
11 KLO UN871 25000.000000 47.457000 8.545000
1 OMDB ADES 62.000000 25.252800 55.364400
"""


def make_install(root: Path) -> Path:
    """Create a believable X-Plane 12 tree and return its root."""
    (root / "Resources").mkdir(parents=True, exist_ok=True)
    (root / "X-Plane.exe").write_text("stub", encoding="utf-8")
    (root / "Log.txt").write_text(
        "Log.txt for X-Plane 12.4.3-r2-abcdef (build 124311 Intel 64-bit, Vulkan)\n", encoding="utf-8"
    )

    # Publisher folder, the Laminar layout.
    cessna = root / "Aircraft" / "Laminar Research" / "Cessna 172 SP"
    write_acf(cessna / "Cessna_172SP.acf", "Cessna Skyhawk", "C172")
    write_livery(cessna / "liveries" / "Blue Stripes", textures=3)
    write_livery(cessna / "liveries" / "N737HK (by Painter)", textures=1, objects=True)
    (cessna / "liveries" / "Empty Livery").mkdir(parents=True)  # no files at all

    # Add-on sitting directly in Aircraft/, with .acf variants.
    toliss = root / "Aircraft" / "ToLissA321_V1p9p1"
    write_acf(toliss / "a321.acf", "ToLiSs A321 Hi Def", "A321", author="Gliding Kiwi")
    write_acf(toliss / "a321_XP11_StdDef.acf", "WRONG VARIANT", "A321")
    write_livery(
        toliss / "liveries" / "[CFM] Lufthansa (by Christoph_T)",
        textures=2,
        objects=True,
        extra={"readme.txt": "install notes"},
    )
    write_livery(toliss / "liveries" / "Broken Pack", textures=0, extra={"livery.zip": b"PK\x03\x04junk"})

    # One folder can hold several airframes, and a livery ships a picker icon
    # per airframe it covers. The a319 icon sorts first and is the wrong plane;
    # the _StdDef qualifier must not stop a321's icon from being recognised.
    write_livery(
        toliss / "liveries" / "[IAE] Air France",
        textures=0,
        extra={
            "a319_icon11.png": b"\x89PNG\r\n\x1a\n" + b"3" * 256,
            "a321_StdDef_icon11.png": b"\x89PNG\r\n\x1a\n" + b"S" * 256,
        },
    )

    # The moving map reads two things outside Aircraft/: the global airport
    # file and any filed flight plan. Both are tiny stand-ins for the real
    # thing, in the same places X-Plane puts them.
    apt = root / "Global Scenery" / "Global Airports" / "Earth nav data" / "apt.dat"
    apt.parent.mkdir(parents=True, exist_ok=True)
    apt.write_text(APT_DAT, encoding="utf-8")

    plans = root / "Output" / "FMS plans"
    plans.mkdir(parents=True, exist_ok=True)
    (plans / "TESTPLAN.fms").write_text(FMS_PLAN, encoding="utf-8")

    # An aircraft with no liveries folder at all.
    glider = root / "Aircraft" / "Laminar Research" / "Schleicher ASK 21"
    write_acf(glider / "ASK21.acf", "ASK 21", "AS21")

    return root


class InstallTestCase(unittest.TestCase):
    """Base class giving each test an isolated install and config directory."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = make_install(base / "X-Plane 12")

        # Keep the real user config untouched. Windows keeps it under
        # APPDATA/LOCALAPPDATA rather than the XDG folders, so both sets are
        # redirected - otherwise the suite writes into the developer's config.
        self._env_backup = {k: os.environ.get(k) for k in (
            "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA")}
        for key in self._env_backup:
            os.environ[key] = str(base / key.lower())

        # The app looks for flight plans in a "plans" folder beside wherever it
        # was started, so the working directory is part of what a test must be
        # isolated from - otherwise the suite reads the developer's own files.
        self._cwd = Path.cwd()
        self.cwd = base / "cwd"
        self.cwd.mkdir(parents=True, exist_ok=True)
        os.chdir(self.cwd)

    def tearDown(self) -> None:
        os.chdir(self._cwd)
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        with contextlib.suppress(OSError):
            self._tmp.cleanup()

    def library(self):
        from liverymanager.config import Config
        from liverymanager.library import LiveryLibrary

        config = Config()
        config.set_xplane_path(self.root)
        return LiveryLibrary(config)
