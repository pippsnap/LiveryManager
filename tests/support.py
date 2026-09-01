"""A synthetic X-Plane installation for the tests.

Mirrors the real layout: a publisher folder with a Laminar aircraft, an
add-on sitting directly in Aircraft/ with several .acf variants, liveries with
and without textures, and the odd broken folder.
"""

from __future__ import annotations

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

        # Keep the real user config untouched.
        self._env_backup = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME")}
        for key in self._env_backup:
            os.environ[key] = str(base / key.lower())

    def tearDown(self) -> None:
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def library(self):
        from liverymanager.config import Config
        from liverymanager.library import LiveryLibrary

        config = Config()
        config.set_xplane_path(self.root)
        return LiveryLibrary(config)
