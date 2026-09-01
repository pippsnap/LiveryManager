"""Working out who built an aircraft and who made the add-on.

X-Plane records neither. An ``.acf`` carries only ``_name``, ``_ICAO``,
``_author``, ``_descrip`` and ``_tailnum`` (verified against a real 12.4.3
install), so both facts have to be inferred from the strings that are there.
Two different questions get two different answers:

* the **manufacturer** built the real aeroplane — Airbus, Cessna, Boeing;
* the **developer** made the add-on — ToLiss, FlightFactor, Laminar Research.

They are unrelated. ToLiss makes Airbus aircraft, FlightFactor makes Boeings,
and Laminar ships most of the world's manufacturers in one folder. Grouping by
the folder under ``Aircraft/`` conflates the two and drops every top-level
payware add-on into "Other".

Everything here is best-effort and never required: an aircraft with no match
still scans, still lists and still works. The tables are meant to be edited
when someone hits an add-on they do not cover.
"""

from __future__ import annotations

import re

#: Canonical manufacturer -> the spellings that appear in names and folders.
#: Ordered longest-alias-first at match time, so "Robinson" wins over "Robin"
#: and "McDonnell Douglas" is never shortened to "Douglas".
MANUFACTURER_ALIASES: dict[str, tuple[str, ...]] = {
    "Airbus": ("airbus",),
    "Aero-Works": ("aero-works", "aeroworks"),
    "Antonov": ("antonov",),
    "ATR": ("atr",),
    "Beechcraft": ("beechcraft", "beech"),
    "Bell": ("bell",),
    "BETA Technologies": ("beta technologies",),
    "Boeing": ("boeing",),
    "Bombardier": ("bombardier", "canadair"),
    "Cessna": ("cessna",),
    "Cirrus": ("cirrus",),
    "CubCrafters": ("cubcrafters", "cub crafters"),
    "Dassault": ("dassault",),
    "De Havilland": ("de havilland", "dehavilland"),
    "Diamond": ("diamond",),
    "Embraer": ("embraer",),
    "Eurocopter": ("eurocopter",),
    "Grumman": ("grumman",),
    "Gulfstream": ("gulfstream",),
    "ICON": ("icon a5",),
    "Lancair": ("lancair",),
    "Learjet": ("learjet",),
    "Lockheed": ("lockheed",),
    "McDonnell Douglas": ("mcdonnell douglas", "mcdonnell-douglas"),
    "Mooney": ("mooney",),
    "Pilatus": ("pilatus",),
    "Piper": ("piper",),
    "Quest": ("quest",),
    "Robinson": ("robinson",),
    "Schleicher": ("schleicher",),
    "Sikorsky": ("sikorsky",),
    "Socata": ("socata", "daher"),
    "Stinson": ("stinson",),
    "Van's Aircraft": ("van's aircraft", "vans aircraft", "van's", "vans"),
}

#: ICAO type codes fall back in when no name or folder mentions a maker, which
#: is the normal case for payware named after its developer ("ToLiSs A321 Hi
#: Def" -> A321 -> Airbus). Patterns only cover families where the code really
#: does imply one manufacturer; a name or folder match always wins, so an
#: awkward code such as C130 is corrected by the "Lockheed" in its folder.
ICAO_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"^A\d{2,3}$", "Airbus"),
    (r"^B7\d{2}$", "Boeing"),
    (r"^BE\w{2}$", "Beechcraft"),
    (r"^C\d{3}$", "Cessna"),
    (r"^MD\d{2}$", "McDonnell Douglas"),
    (r"^DC\d{1,2}$", "McDonnell Douglas"),
    (r"^PA\d{2}$", "Piper"),
    (r"^SR\d{2}$", "Cirrus"),
    (r"^SF\d{2}$", "Cirrus"),
    (r"^R\d{2}$", "Robinson"),
    (r"^S7\d$", "Sikorsky"),
    (r"^AS\d{2}$", "Schleicher"),
    (r"^RV\d{1,2}$", "Van's Aircraft"),
    (r"^E1\d{2}$", "Embraer"),
    (r"^E[23]\d{2}$", "Embraer"),
    (r"^AT\d{2}$", "ATR"),
    (r"^DH8\w$", "De Havilland"),
    (r"^PC\d{2}$", "Pilatus"),
    (r"^CRJ\d?$", "Bombardier"),
    (r"^EVOT$", "Lancair"),
    (r"^ALIA$", "BETA Technologies"),
    (r"^L5$", "Stinson"),
)

#: Add-on developers that install straight into ``Aircraft/`` and so have no
#: publisher folder to be read from. Matched against the folder name and the
#: aircraft name, both of which usually carry the brand ("ToLissA321_V1p9p1").
DEVELOPER_ALIASES: dict[str, tuple[str, ...]] = {
    "Aerobask": ("aerobask",),
    "AirfoilLabs": ("airfoillabs", "airfoil labs"),
    "Attitude Simulations": ("attitude simulations",),
    "Carenado": ("carenado",),
    "Colimata": ("colimata",),
    "Felis": ("felis",),
    "FlightFactor": ("flightfactor", "flight factor"),
    "FlyJSim": ("flyjsim",),
    "Hot Start": ("hot start", "hotstart"),
    "iniBuilds": ("inibuilds",),
    "IXEG": ("ixeg",),
    "JARDesign": ("jardesign", "jar design"),
    "Just Flight": ("just flight", "justflight"),
    "Laminar Research": ("laminar research", "laminar"),
    "Leading Edge": ("leading edge",),
    "Magknight": ("magknight",),
    "Rotate": ("rotate",),
    "SSG": ("ssg",),
    "StepToSky": ("steptosky",),
    "Thranda": ("thranda",),
    "ToLiss": ("toliss",),
    "vFlyteAir": ("vflyteair",),
    "X-Works": ("x-works", "xworks"),
    "Zibo": ("zibo",),
}


def _normalise(text: str) -> str:
    """Fold the punctuation add-on folders vary on, so aliases stay simple."""
    return re.sub(r"[‘’`]", "'", (text or "").lower())


def _find_alias(table: dict[str, tuple[str, ...]], *haystacks: str) -> str:
    """First canonical name whose alias appears in any haystack, longest first.

    Longest-first matters for real folder names: "Robinson R22 Beta II" holds
    both "robinson" and "robin", and only one of them is the maker.
    """
    candidates = sorted(
        ((alias, canonical) for canonical, aliases in table.items() for alias in aliases),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    for haystack in haystacks:
        text = _normalise(haystack)
        if not text:
            continue
        for alias, canonical in candidates:
            # Word boundaries keep "atr" out of "Beechcraft" and "ssg" out of
            # longer words; aliases with punctuation still match literally.
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", text):
                return canonical
    return ""


def identify_manufacturer(name: str, folder_name: str = "", icao: str | None = None,
                          description: str = "") -> str:
    """Who built the real aircraft, or "" when nothing in the strings says.

    The folder is consulted after the name because it is often the more
    complete of the two ("F-14 Tomcat" lives in "Grumman F-14 Tomcat"), and the
    ICAO code last because it is a guess about a family rather than a reading.
    """
    found = _find_alias(MANUFACTURER_ALIASES, name, folder_name, description)
    if found:
        return found
    code = (icao or "").strip().upper()
    if code:
        for pattern, manufacturer in ICAO_PATTERNS:
            if re.match(pattern, code):
                return manufacturer
    return ""


def identify_developer(publisher: str, name: str = "", folder_name: str = "") -> str:
    """Who made the add-on.

    A publisher folder is X-Plane's own answer and is taken as given — it is
    what the developer chose to call themselves on disk. Only add-ons that
    install directly into ``Aircraft/`` need the name and folder inspected.
    ``_author`` is deliberately not consulted: on a ToLiss A321 it reads
    "Gliding Kiwi", who painted a livery rather than built the aeroplane.
    """
    if publisher:
        return publisher
    return _find_alias(DEVELOPER_ALIASES, folder_name, name)
