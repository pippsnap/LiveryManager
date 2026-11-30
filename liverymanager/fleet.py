"""The fleet: the airframes the pilot flies, each one a registration.

An airframe is the pilot's record, not a folder: a registration, a type, an
airline, where it was last parked. It can point at an aircraft and a livery
in the library, which gives it a picture and says which paint to load - but
the fleet lives in the app's own data folder and never writes to X-Plane.

The link to a livery is by aircraft id and livery *name*, not livery id. A
livery's id follows its folder, and enabling or disabling it moves the
folder; the name stays put.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from pathlib import Path

from .config import data_dir
from .jsonstore import read_json, write_json


class FleetError(Exception):
    """A request the fleet cannot carry out, worded for the user."""


def fleet_file() -> Path:
    return data_dir() / "fleet.json"


_TEXT = {"name": 80, "airline": 60, "livery_name": 200, "notes": 2000, "aircraft_id": 32}

#: Registrations as liveries usually spell them: a one- or two-character
#: national prefix and a hyphen (D-AIBA, HB-JVE, 9H-SZN, C-FTJO), or one of
#: the hyphenless schemes (N776AV, JA801A, HL7782).
_HYPHENATED = re.compile(r"(?<![A-Za-z0-9-])((?:[A-Z]{1,2}|[0-9][A-Z]|[A-Z][0-9])-[A-Z0-9]{3,5})(?![A-Za-z0-9-])")
_UNHYPHENATED = re.compile(r"(?<![A-Za-z0-9-])(N[1-9][0-9]{0,4}[A-Z]{0,2}|JA[0-9]{3}[A-Z0-9]|HL[0-9]{4})(?![A-Za-z0-9-])")


def guess_registration(text: str) -> str | None:
    """A registration written in a livery's name, if there is one."""
    for match in _HYPHENATED.finditer(text or ""):
        prefix, suffix = match.group(1).split("-", 1)
        # An all-digit suffix is a model number ("A3-200") except in the
        # Chinese and Taiwanese registers, which are B- and four digits.
        if suffix.isdigit() and not (prefix == "B" and len(suffix) == 4):
            continue
        return match.group(1)
    match = _UNHYPHENATED.search(text or "")
    return match.group(1) if match else None


def guess_airline(livery_name: str, registration: str | None) -> str:
    """The livery's name with the noise removed: engine tags, credits, the reg."""
    text = livery_name or ""
    text = re.sub(r"\[[^\]]*\]", " ", text)                       # [CFM], [IAE]
    text = re.sub(r"\((?:by|from)\b[^)]*\)", " ", text, flags=re.I)  # (by Painter)
    text = re.sub(r"\b(?:by|from)\s+\S+.*$", " ", text, flags=re.I)
    if registration:
        text = text.replace(registration, " ")
    text = re.sub(r"[_]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -–—_.,()")
    return text[:60]


def _clean(fields: dict) -> dict:
    out: dict = {}
    if "registration" in fields:
        reg = re.sub(r"\s+", "", str(fields["registration"] or "")).upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,11}", reg):
            raise FleetError("A registration is 2 to 12 letters, digits and hyphens, like D-AIBA or N776AV.")
        out["registration"] = reg
    if "type" in fields:
        code = str(fields["type"] or "").strip().upper()
        if code and not re.fullmatch(r"[A-Z0-9]{2,4}", code):
            raise FleetError("The type is an ICAO designator of 2 to 4 characters, like A20N or B738.")
        out["type"] = code or None
    if "simbrief_type" in fields:
        code = str(fields["simbrief_type"] or "").strip()
        if code and not re.fullmatch(r"[A-Za-z0-9_]{2,40}", code):
            raise FleetError("The SimBrief type is the airframe code SimBrief uses, letters and digits only.")
        out["simbrief_type"] = code or None
    if "airline_icao" in fields:
        code = str(fields["airline_icao"] or "").strip().upper()
        if code and not re.fullmatch(r"[A-Z]{3}", code):
            raise FleetError("The airline code is the three-letter ICAO code, like DLH or AVA.")
        out["airline_icao"] = code or None
    if "location" in fields:
        code = re.sub(r"[^A-Za-z0-9]", "", str(fields["location"] or "")).upper()
        if code and not 3 <= len(code) <= 4:
            raise FleetError("The location is an airport code of 3 or 4 characters.")
        out["location"] = code or None
    for key, limit in _TEXT.items():
        if key in fields:
            value = fields[key]
            out[key] = None if value in (None, "") else str(value).strip()[:limit] or None
    if out.get("aircraft_id") and not re.fullmatch(r"[0-9a-f]{6,32}", out["aircraft_id"]):
        raise FleetError("Unknown aircraft.")
    return out


class Fleet:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or fleet_file()
        self._lock = threading.RLock()
        self._data: dict | None = None

    def _load(self) -> dict:
        """The fleet on disk. Like the logbook, an unreadable file raises
        rather than passing for an empty fleet."""
        if self._data is None:
            raw = read_json(self.path, {}, valid=lambda d: isinstance(d, dict)
                            and isinstance(d.get("airframes", []), list))
            frames = [a for a in (raw.get("airframes") or []) if isinstance(a, dict) and a.get("id")]
            active = raw.get("active") if any(a["id"] == raw.get("active") for a in frames) else None
            self._data = {"active": active, "airframes": frames}
        return self._data

    def _commit(self, data: dict) -> None:
        """Write first, then adopt: a failed write changes nothing."""
        write_json(self.path, {"version": 1, **data})
        self._data = data

    # --- reading -------------------------------------------------------------

    def all(self) -> list[dict]:
        with self._lock:
            return [dict(a) for a in self._load()["airframes"]]

    def get(self, airframe_id: str | None) -> dict | None:
        if not airframe_id:
            return None
        with self._lock:
            found = next((a for a in self._load()["airframes"] if a["id"] == airframe_id), None)
            return dict(found) if found else None

    @property
    def active_id(self) -> str | None:
        with self._lock:
            return self._load()["active"]

    def by_registration(self, registration: str | None) -> dict | None:
        reg = re.sub(r"[^A-Za-z0-9]", "", registration or "").upper()
        if not reg:
            return None
        with self._lock:
            for frame in self._load()["airframes"]:
                if re.sub(r"[^A-Za-z0-9]", "", frame.get("registration") or "").upper() == reg:
                    return dict(frame)
        return None

    # --- writing -------------------------------------------------------------

    def _check_unique(self, registration: str, own_id: str | None = None) -> None:
        other = self.by_registration(registration)
        if other and other["id"] != own_id:
            raise FleetError(f"{registration} is already in the fleet.")

    def add(self, fields: dict) -> dict:
        if not str(fields.get("registration") or "").strip():
            raise FleetError("Enter the registration.")
        clean = _clean(fields)
        with self._lock:
            self._check_unique(clean["registration"])
            frame = {"id": secrets.token_hex(6), "created_at": time.time(), **clean}
            data = self._load()
            self._commit({**data, "airframes": data["airframes"] + [frame]})
            return dict(frame)

    def update(self, airframe_id: str, fields: dict) -> dict:
        clean = _clean(fields)
        with self._lock:
            data = self._load()
            frame = next((a for a in data["airframes"] if a["id"] == airframe_id), None)
            if frame is None:
                raise FleetError("That airframe is not in the fleet.")
            if "registration" in clean:
                self._check_unique(clean["registration"], airframe_id)
            changed = {**frame, **clean}
            self._commit({**data, "airframes": [changed if a is frame else a for a in data["airframes"]]})
            return dict(changed)

    def delete(self, airframe_id: str) -> dict:
        with self._lock:
            data = self._load()
            frame = next((a for a in data["airframes"] if a["id"] == airframe_id), None)
            if frame is None:
                raise FleetError("That airframe is not in the fleet.")
            self._commit({"active": None if data["active"] == airframe_id else data["active"],
                          "airframes": [a for a in data["airframes"] if a is not frame]})
            return frame

    def activate(self, airframe_id: str | None) -> dict | None:
        with self._lock:
            data = self._load()
            if airframe_id and not any(a["id"] == airframe_id for a in data["airframes"]):
                raise FleetError("That airframe is not in the fleet.")
            self._commit({**data, "active": airframe_id or None})
        return self.get(airframe_id)

    def move(self, airframe_id: str, location: str | None) -> None:
        """Park the airframe where its last flight ended."""
        if location:
            self.update(airframe_id, {"location": location})
