"""A readable name for the aircraft being flown.

The sim offers three names and none of them is the model on its own:
``acf_descrip`` is the author's blurb ("A320 with high fidelity system
modelling"), ``acf_ui_name`` is the add-on's name with its rendering variant
("ToLiSs A320 Hi Def"), and ``acf_ICAO`` is a type designator ("A20N").

The designator is the most reliable of the three, so a known one is spelled
out; otherwise the UI name is used without its variant suffix, and the blurb
is the last resort.
"""

from __future__ import annotations

import re

#: ICAO type designators (ICAO Doc 8643) of aircraft people fly in X-Plane.
TYPE_NAMES: dict[str, str] = {
    # Airbus
    "A19N": "Airbus A319neo", "A20N": "Airbus A320neo", "A21N": "Airbus A321neo",
    "A318": "Airbus A318", "A319": "Airbus A319", "A320": "Airbus A320", "A321": "Airbus A321",
    "A306": "Airbus A300-600", "A30B": "Airbus A300", "A310": "Airbus A310",
    "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A337": "Airbus A330-700 BelugaXL",
    "A338": "Airbus A330-800neo", "A339": "Airbus A330-900neo",
    "A342": "Airbus A340-200", "A343": "Airbus A340-300", "A345": "Airbus A340-500",
    "A346": "Airbus A340-600", "A359": "Airbus A350-900", "A35K": "Airbus A350-1000",
    "A388": "Airbus A380-800", "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300",
    # Boeing
    "B712": "Boeing 717", "B721": "Boeing 727-100", "B722": "Boeing 727-200",
    "B732": "Boeing 737-200", "B733": "Boeing 737-300", "B734": "Boeing 737-400",
    "B735": "Boeing 737-500", "B736": "Boeing 737-600", "B737": "Boeing 737-700",
    "B738": "Boeing 737-800", "B739": "Boeing 737-900", "B37M": "Boeing 737 MAX 7",
    "B38M": "Boeing 737 MAX 8", "B39M": "Boeing 737 MAX 9", "B3XM": "Boeing 737 MAX 10",
    "B741": "Boeing 747-100", "B742": "Boeing 747-200", "B743": "Boeing 747-300",
    "B744": "Boeing 747-400", "B748": "Boeing 747-8", "B74S": "Boeing 747SP",
    "B752": "Boeing 757-200", "B753": "Boeing 757-300", "B762": "Boeing 767-200",
    "B763": "Boeing 767-300", "B764": "Boeing 767-400", "B772": "Boeing 777-200",
    "B77L": "Boeing 777-200LR", "B773": "Boeing 777-300", "B77W": "Boeing 777-300ER",
    "B778": "Boeing 777-8", "B779": "Boeing 777-9", "B788": "Boeing 787-8",
    "B789": "Boeing 787-9", "B78X": "Boeing 787-10",
    # McDonnell Douglas, Fokker, others in airline service
    "DC3": "Douglas DC-3", "DC6": "Douglas DC-6", "DC85": "Douglas DC-8", "DC10": "McDonnell Douglas DC-10",
    "MD11": "McDonnell Douglas MD-11", "MD80": "McDonnell Douglas MD-80",
    "MD81": "McDonnell Douglas MD-81", "MD82": "McDonnell Douglas MD-82",
    "MD83": "McDonnell Douglas MD-83", "MD88": "McDonnell Douglas MD-88",
    "MD90": "McDonnell Douglas MD-90", "F70": "Fokker 70", "F100": "Fokker 100",
    "F28": "Fokker F28", "B461": "BAe 146-100", "B462": "BAe 146-200", "B463": "BAe 146-300",
    "RJ70": "Avro RJ70", "RJ85": "Avro RJ85", "RJ1H": "Avro RJ100", "CONC": "Concorde",
    "IL96": "Ilyushin Il-96", "T154": "Tupolev Tu-154", "SU95": "Sukhoi Superjet 100",
    # Regional jets and turboprops
    "CRJ2": "Bombardier CRJ200", "CRJ7": "Bombardier CRJ700", "CRJ9": "Bombardier CRJ900",
    "CRJX": "Bombardier CRJ1000", "E170": "Embraer E170", "E75L": "Embraer E175",
    "E75S": "Embraer E175", "E190": "Embraer E190", "E195": "Embraer E195",
    "E290": "Embraer E190-E2", "E295": "Embraer E195-E2", "E135": "Embraer ERJ-135",
    "E145": "Embraer ERJ-145", "AT43": "ATR 42-300", "AT45": "ATR 42-500",
    "AT46": "ATR 42-600", "AT72": "ATR 72", "AT75": "ATR 72-500", "AT76": "ATR 72-600",
    "DH8A": "Dash 8-100", "DH8B": "Dash 8-200", "DH8C": "Dash 8-300", "DH8D": "Dash 8-400",
    "SF34": "Saab 340", "SB20": "Saab 2000", "JS41": "Jetstream 41", "D328": "Dornier 328",
    "C130": "Lockheed C-130 Hercules", "C30J": "Lockheed C-130J Super Hercules",
    "DHC6": "DHC-6 Twin Otter", "DHC2": "DHC-2 Beaver", "B190": "Beechcraft 1900",
    "PC12": "Pilatus PC-12", "PC24": "Pilatus PC-24", "TBM8": "Daher TBM 850",
    "TBM9": "Daher TBM 900", "KODI": "Kodiak 100", "C208": "Cessna Caravan",
    "BE20": "Beechcraft King Air 200", "BE9L": "Beechcraft King Air C90",
    "B350": "Beechcraft King Air 350",
    # Business jets
    "C25A": "Cessna Citation CJ2", "C25B": "Cessna Citation CJ3", "C25C": "Cessna Citation CJ4",
    "C510": "Cessna Citation Mustang", "C56X": "Cessna Citation Excel", "C750": "Cessna Citation X",
    "C700": "Cessna Citation Longitude", "C68A": "Cessna Citation Latitude",
    "LJ35": "Learjet 35", "LJ45": "Learjet 45", "LJ75": "Learjet 75",
    "GLF4": "Gulfstream IV", "GLF5": "Gulfstream V", "GLF6": "Gulfstream G650",
    "GLEX": "Bombardier Global Express", "CL60": "Bombardier Challenger 600",
    "E50P": "Embraer Phenom 100", "E55P": "Embraer Phenom 300", "HDJT": "HondaJet",
    "SF50": "Cirrus Vision Jet", "FA7X": "Dassault Falcon 7X", "F900": "Dassault Falcon 900",
    # General aviation
    "C150": "Cessna 150", "C152": "Cessna 152", "C172": "Cessna 172", "C182": "Cessna 182",
    "C206": "Cessna 206", "C210": "Cessna 210", "C310": "Cessna 310", "C340": "Cessna 340",
    "C414": "Cessna 414", "P28A": "Piper Cherokee", "P28R": "Piper Arrow",
    "PA34": "Piper Seneca", "PA44": "Piper Seminole", "PA46": "Piper Malibu",
    "PA18": "Piper Super Cub", "J3": "Piper J-3 Cub", "BE35": "Beechcraft Bonanza",
    "BE36": "Beechcraft Bonanza A36", "BE58": "Beechcraft Baron 58", "BE76": "Beechcraft Duchess",
    "SR20": "Cirrus SR20", "SR22": "Cirrus SR22", "S22T": "Cirrus SR22T", "DA40": "Diamond DA40",
    "DA42": "Diamond DA42", "DA62": "Diamond DA62", "M20P": "Mooney M20", "RV7": "Van's RV-7",
    "RV10": "Van's RV-10", "AS21": "Schleicher ASK 21", "EV97": "EV-97 Eurostar",
    # Helicopters
    "EC35": "Airbus H135", "EC45": "Airbus H145", "R22": "Robinson R22", "R44": "Robinson R44",
    "R66": "Robinson R66", "S76": "Sikorsky S-76", "B06": "Bell 206", "B407": "Bell 407",
    "AS50": "Airbus AS350",
}

#: Rendering variants and sim versions that name a build, not an aircraft.
_VARIANT = re.compile(
    r"[\s(\[-]*\b(hi[\s-]?def|std[\s-]?def|high[\s-]?def(?:inition)?|standard[\s-]?def(?:inition)?"
    r"|xp\s?1[0-2]|x-?plane\s?1[0-2]|hd|sd)\b[\s)\]]*$", re.I)


def strip_variant(name: str) -> str:
    out = (name or "").strip()
    for _ in range(3):                      # "A319 XP11 Hi Def" carries two
        shorter = _VARIANT.sub("", out).strip()
        if shorter == out or not shorter:
            break
        out = shorter
    return out


def model_name(icao: str | None, ui_name: str | None = None, descrip: str | None = None) -> str | None:
    """The aircraft as a pilot would name it: "Airbus A320neo"."""
    code = (icao or "").strip().upper()
    if code in TYPE_NAMES:
        return TYPE_NAMES[code]
    for candidate in (ui_name, descrip):
        name = strip_variant(candidate or "")
        if name:
            return name
    return code or None
