# How X-Plane 12 stores liveries

Everything in this document was verified against a real X-Plane 12.4.3
installation (28 aircraft, 118 liveries, 6.4 GB) rather than taken from
documentation. If you change the scanner, re-check your assumptions against an
actual install before trusting them.

## Where the simulator lives

The X-Plane root holds `Aircraft/`, `Resources/`, `Custom Scenery/`,
`Global Scenery/`, `Output/` and a platform-specific executable
(`X-Plane.exe`, `X-Plane-x86_64`, `X-Plane.app`). LiveryManager treats
`Aircraft/` and `Resources/` as required and the executable as a strong hint —
some users point us at a copied or partially synced folder, and being strict
about the executable rejects installs that work fine.

**More than one executable can be present.** Verified on the developer's
install at `/mnt/games/Xplane 12/X-Plane 12`, which is on a drive shared with a
Windows boot and holds *both* `X-Plane-x86_64` and `X-Plane.exe`, identical in
size (76,150,760 bytes) and both marked executable:

```bash
find "<X-Plane 12>" -maxdepth 1 -iname "*X-Plane*" -printf "%M %s %p\n"
```

So "whichever one exists" is the wrong rule for launching the sim: the choice
has to be made by platform (`actions._EXECUTABLES`), or a Linux user ends up
running the Windows binary. Note the `.exe` is the Windows *binary*, not a
launcher, so nothing on Linux can use it.

**Telling whether the sim is already running.** On Linux, comparing
`/proc/<pid>/exe` against the install root catches an X-Plane started from the
desktop as well as one started by this app. No equivalent check is done on
Windows or macOS, so there the app only knows about simulators it started
itself.

**Finding the root automatically.** The official installer records every
install path, one per line, in a plain text file:

| Platform | File |
| --- | --- |
| Linux | `~/.x-plane/x-plane_install_12.txt` |
| macOS | `~/Library/Preferences/x-plane_install_12.txt` |
| Windows | `%LOCALAPPDATA%\x-plane_install_12.txt` |

This is by far the most reliable source and it handles installs on secondary
drives, which guessing never does. Conventional locations are only a fallback.

**Version.** X-Plane rewrites `Log.txt` in the root on every launch, and its
first line reads `Log.txt for X-Plane 12.4.3-r2-... (build 124311 ...)`. That
is the cheapest way to learn the installed version. It only exists after the
sim has been run at least once, so treat it as optional.

## Aircraft

An aircraft is **a folder containing at least one `.acf` file**. There is no
manifest and no registry. Aircraft sit either directly in `Aircraft/` (typical
for payware that ships its own folder, e.g. `Aircraft/ToLissA321_V1p9p1/`) or
one level down under a publisher folder (`Aircraft/Laminar Research/Cessna 172
SP/`). Nesting deeper than that is rare but harmless to support.

Note that the folder under `Aircraft/` is *not* a reliable publisher, let alone
a manufacturer — see "Who built it, and who made the add-on" below.

Once a folder contains an `.acf`, stop descending. Everything below it belongs
to that aircraft, and walking into it means walking through gigabytes of
textures, sounds and plugins for no benefit.

### Reading aircraft metadata from `.acf`

`.acf` files are line-oriented **text**, despite the size (2-3 MB is normal).
The header is:

```
I
1200 Version
ACF

PROPERTIES_BEGIN
P _blad/0/_Croot 0.008333334
...
P acf/_ICAO A321
P acf/_author Gliding Kiwi
P acf/_descrip A321 with high fidelity system modelling
P acf/_name ToLiSs A321 Hi Def
P acf/_tailnum C-GTLU
...
```

Properties are `P <key> <value>` and are **sorted**, so all `acf/` keys sit in
one contiguous block. `parse_acf` reads until that block ends instead of
reading the whole file, which keeps a full-library scan under a second.

`acf/_name` is what the user recognises ("ToLiSs A321 Hi Def"), not the folder
name ("ToLissA321_V1p9p1"). Prefer it for display.

### Who built it, and who made the add-on

**X-Plane records neither.** The only strings an `.acf` carries are `_name`,
`_ICAO`, `_author`, `_descrip` and `_tailnum` — verified by dumping every
non-numeric `acf/` key from a ToLiss A321 and a Laminar Cessna 172. There is no
manufacturer field, no developer field, and no vendor id anywhere in the file.

Two separate facts have to be inferred, and they are unrelated:

| | Question | Example |
| --- | --- | --- |
| **Manufacturer** | who built the real aeroplane | Airbus, Cessna, Boeing |
| **Developer** | who made the add-on | ToLiss, FlightFactor, Laminar Research |

ToLiss makes Airbus aircraft, FlightFactor makes Boeings, and Laminar ships
twenty different manufacturers inside one folder. Treating the folder under
`Aircraft/` as "the publisher" collapses these into one wrong answer: every
top-level payware add-on (ToLiss, X-Works) falls into "Other" while twenty
unrelated aircraft pile up under "Laminar Research".

`brands.py` resolves them from the strings that do exist:

* **Manufacturer** — match a known maker against `_name`, then the folder name,
  then `_descrip`; fall back to the `_ICAO` family (`A321` → Airbus). The name
  is checked first but the folder is often the more complete of the two:
  Laminar's `_name` is `F-14 Tomcat` while the folder is
  `Grumman F-14 Tomcat`, and `ALIA 250` lives in `BETA Technologies Alia-250`.
  The ICAO fallback exists for payware named after its developer, where nothing
  else mentions the maker at all (`ToLiSs A321 Hi Def` in `ToLissA321_V1p9p1`).
* **Developer** — the publisher folder when there is one, since that is what
  the developer chose to call itself on disk; otherwise match a known
  developer against the folder and name.

Two traps worth keeping in mind:

* **`_author` is not the developer.** On a ToLiss A321 it reads `Gliding Kiwi`,
  who painted a livery. It is never consulted for this.
* **Match longest alias first.** `Robinson R22 Beta II` contains both
  "robinson" and "beta", and only one of them is the manufacturer.

Both fields are best-effort and may be empty; nothing in the scan depends on
them. In the reference install all 28 aircraft resolved, spread across 16
manufacturers and 4 developers.

### Multiple `.acf` files per aircraft

Add-ons ship variants in the same folder:

```
a321.acf              <- the one to read metadata from
a321_StdDef.acf       <- lower-detail textures
a321_XP11.acf         <- X-Plane 11 compatibility build
a321_XP11_StdDef.acf
```

`pick_primary_acf` ranks `_XP11`, `_StdDef` and `_lo` variants last and
prefers the shortest plain name. Reading the wrong one gives the wrong
aircraft name.

**"Hi Def" and "Std Def" are variants of one aircraft, not two aircraft.**
ToLiss ships four `.acf` files per folder and gives each its own `_name`:

| File | `acf/_name` |
| --- | --- |
| `a319.acf` | `ToLiSs A319 Hi Def` |
| `a319_StdDef.acf` | `ToLiSs A319 Std Def` |
| `a319_XP11.acf` | `ToLiSs A319 XP11 Hi Def` |
| `a319_XP11_StdDef.acf` | `ToLiSs A319 XP11 Std Def` |

Hi Def carries higher-resolution cockpit textures and PBR panel materials; Std
Def exists to buy back framerate on weaker hardware. The difference is entirely
in the aircraft's own textures.

**The liveries are shared.** There is one `liveries/` folder per aircraft
folder, so every variant sees exactly the same paints — verified on the
reference install, where `ToLissA319_V1p12p1/liveries/` holds one set of
`objects/*.png` and no per-variant texture folders. Nothing needs to be
deduplicated or switched between: one aircraft folder is one entry, and that
entry's liveries serve all four variants.

The one thing that *is* per-variant is the aircraft-picker icon. A livery ships
one per `.acf`:

```
[CFM] Airbus House Livery (by Christoph_T)/
├── a319_icon11.png              <- belongs to a319.acf
├── a319_icon11_thumb.png
├── a319_StdDef_icon11.png       <- belongs to a319_StdDef.acf
├── a319_StdDef_icon11_thumb.png
└── objects/                     <- the actual paint, shared by all variants
```

This matters more than it looks, because **one folder can hold several
airframes**. The FlightFactor 757 ships `757-200`, `757-300`, `757-RF` and
`757-c32` `.acf` files, and each livery ships an icon for every airframe it
covers. Of the 51 multi-icon liveries in the reference install, 32 span
genuinely different airframes rather than mere variants. Taking whichever name
sorts first shows a 757-200 for the 757-RF, a G1000 for the plain Cessna 172
and a mariner for the plain R22.

`_find_preview` therefore prefers an icon whose **airframe** matches the
primary `.acf`. The `_xp11` / `_xp12` / `_StdDef` / `_lo` qualifiers are
stripped before comparing, because they are the same aeroplane — and because
matching them strictly is actively worse: FlightFactor burn an "X-Plane 12 /
FlightFactor" watermark into their `_xp12` icons while the `_xp11` renders of
the same paint are clean. When a livery ships no icon for the aircraft's own
airframe, the sorted fallback still applies, which is right: it shows the paint
that is actually there.

Because the variant suffix describes a rendering option rather than an
aeroplane, the UI strips it for display: showing "A319 Hi Def" in a list of
folders implies a "A319 Std Def" entry that does not, and cannot, exist.

## Liveries

A livery is **a folder inside `<aircraft>/liveries/`**. Its files override the
aircraft's default textures by filename. There is no metadata file, no author
field, and no version — everything the UI shows has to be derived from the
folder itself.

```
Boeing 757 Pro Extended/
├── 757-200ER_xp12.acf
└── liveries/
    ├── 757 AIR FRANCE/
    │   ├── 757-200_xp11_icon11.png        <- aircraft-selector icon
    │   ├── 757-200_xp11_icon11_thumb.png  <- small version of the same
    │   └── objects/
    │       ├── fuselage.png               <- the actual paint, often 5-8 MB
    │       └── wing.dds
    └── 757 DHL/
```

Useful facts:

* **`*_icon11.png` is a rendered preview of the aircraft in that livery**, the
  image X-Plane shows in its aircraft picker. It is the ideal thumbnail: it
  already looks like the livery, and it is small. `_thumb` is the same image at
  lower resolution. Not every livery ships one.
* Textures are `.png` and `.dds`, occasionally `.jpg`. In the reference install
  the split was 948 PNG to 376 DDS. Browsers cannot display DDS, so anything
  showing a DDS preview must convert it (Pillow does).
* Big textures live in `objects/`. A single livery is routinely 20-80 MB, which
  is why sizes are worth showing at all.
* Livery folder names are the only place authors put information, and they use
  loose conventions: `[CFMST] Airbus House A321 (by Christoph_T)`. The
  bracketed prefix is usually an engine or variant code; `(by X)` is the
  author. Both are parsed on a best-effort basis and are never required.

### There is no "disabled" state in X-Plane

X-Plane loads every folder in `liveries/` and offers no way to hide one. To
hide a livery you must move it somewhere the sim does not look.

LiveryManager moves it to **`<aircraft>/liveries_disabled/`**, a sibling of
`liveries/`. X-Plane only reads the `liveries` folder, so the paint disappears
from the picker while staying next to the aircraft it belongs to — it survives
aircraft updates that leave the folder alone, and it is obvious to anyone who
finds it later (we drop a `README.txt` explaining it). Nothing is ever copied,
so toggling a 500 MB livery is instant.

The same reasoning drives the trash: deletes move the folder to
`<X-Plane>/.liverymanager/trash/`, which is on the same filesystem as the
livery, so a delete is a rename rather than a multi-gigabyte copy. A dot-folder
in the root is ignored by the simulator.

## Things that go wrong in real libraries

The scanner flags these because they are common and silently break a paint:

* **Folder is empty** — a failed copy or an interrupted download.
* **No texture files** — usually a livery that was unzipped one level too deep,
  so `liveries/MyLivery/MyLivery/` holds the real content. X-Plane shows the
  default paint with no error.
* **Contains an archive** — the `.zip` was dropped in without unpacking.
* **Junk from unzipping** — `__MACOSX`, `.DS_Store`, `Thumbs.db`.
* **Duplicate names on the same aircraft** — two folders differing only by
  case or trailing space, which is confusing in the sim's picker.

## What the moving map reads

The map is the second thing in the app that reads the install. None of it
writes, and all of it was verified against the same 12.4.3 installation.

### Airports live in one `apt.dat`

Verified at `/mnt/games/Xplane 12/X-Plane 12`:

```
$ ls -la "Global Scenery/Global Airports/Earth nav data/apt.dat"
-rw-r--r-- 380458932 apt.dat        # 380 MB, 38,888 airports
```

Three locations are searched, in this order, and the first that exists wins:

| Path | What it is |
| --- | --- |
| `Custom Scenery/Global Airports/Earth nav data/apt.dat` | The updated Global Airports package, when the user has it |
| `Global Scenery/Global Airports/Earth nav data/apt.dat` | What 12.4.3 ships. **This is the one present on the developer's install** |
| `Resources/default scenery/default apt dat/Earth nav data/apt.dat` | The old XP11-era fallback |

Rows are whitespace-separated with a numeric code first. The map only cares
about five of them:

| Code | Row | What is taken from it |
| --- | --- | --- |
| `1` / `16` / `17` | land airport / seaplane base / heliport | Field 1 elevation, field 4 ICAO code, the rest the name |
| `100` | runway | Both thresholds: fields 9/10 and 18/19 |
| `101` | water runway | Fields 2/3 |
| `102` | helipad | Fields 2/3 |
| `1302 datum_lat` / `datum_lon` | declared airport centre | Only for an airport with no runway or pad at all |

An airport's position is the **average of its runway thresholds**, so the
marker sits in the middle of the field rather than at a gate.

**The datum rows come before the runways**, so they cannot simply be averaged
in with them: doing that pulls the position off the field by a kilometre or
more (LSZH declares 47.400/8.500 and its runways average 47.463/8.553). The
datum is held aside and used only when the airport turns out to have no
surface. `tests/support.py` has an `XNOP` airport that is exactly that case.

Parsing the whole file takes about 5.3 s, so it is done once in a background
thread and cached in the app's cache folder, keyed on the file's path, size
and mtime — a scenery update re-parses it.

The same pass records **the byte range each airport's rows occupy**, and the
cache carries it. That is what makes an airport diagram affordable: drawing
Zurich is a `seek` to one offset and a parse of ~13,700 lines (61 ms), not a
second walk over 380 MB.

| Airport | Offset | Block size | Parse |
| --- | --- | --- | --- |
| LSZH | 69,288,390 | 412 KB | 58 ms |
| EDDF | 50,054,959 | 820 KB | 115 ms |
| KJFK | 97,185,375 | 333 KB | 31 ms |

### Drawing one airport

`aptlayout.py` parses a single airport's block. Verified against LSZH in the
12.4.3 Global Airports file (13,660 rows):

| Code | Row | Fields that matter |
| --- | --- | --- |
| `100` | land runway | 1 width m, 2 surface, 5/6 centre and edge lights, then two ends of nine fields each: name, lat, lon, displaced threshold, overrun, markings, lighting, TDZ, REIL |
| `102` | helipad | 1 name, 2/3 lat/lon, 4 heading, 5/6 length and width, 7 surface |
| `110` | pavement (taxiway, apron) | 1 surface, 2 smoothness, 3 texture orientation; then one or more node chains |
| `120` | painted line, free chain | node chain, no surface |
| `130` | airport boundary | node chain |
| `111` / `112` | node / bezier node | lat, lon (+ control lat/lon for `112`), then line type and light type |
| `113` / `114` | node / bezier node **closing the ring** | as above; the chain closes back to its first node |
| `115` / `116` | node / bezier node **ending the chain** | as above; the chain stays open |
| `1300` | parking position | 1/2 lat/lon, 3 heading, 4 type (`gate`, `tie_down`, `hangar`), 5 aircraft types, 6+ name |
| `1301` | metadata for the `1300` above it | 1 ICAO width class, 2 operation type, 3+ airline codes |
| `50`–`56` / `1050`–`1056` | frequencies | 1 the frequency, 2+ the name. **The `1050` series is in kHz, the legacy `50` series in units of 10 kHz** |
| `14` / `18` / `19` | tower / beacon / windsock | 1/2 lat/lon; for `14`, 3 is the height in feet |

A node's trailing attributes are ambiguous when only one is present: **line
types stop at 99 and light types start at 100**, so a lone value ≥ 100 is a
light, not paint. Both x-dispatch and this parser resolve it that way.

Bezier control points are the *outgoing* handle. The incoming handle of the
next node is that point mirrored through the node, so a curve between two
bezier nodes is cubic and a curve with one bezier end is quadratic.

A `110` pavement's **first ring is the outline and the rest are holes** —
that is the order the file writes them in. LSZH has 223 pavements over 247
rings, 1,826 painted runs and 189 stands, which serialises to 815 KB of JSON
(190 KB gzipped).

### Filed flight plans

X-Plane and SimBrief write `.fms` files (format 1100) into
`<X-Plane 12>/Output/FMS plans`. **The folder does not exist on a fresh
install** — it is created the first time a plan is saved — so it must be
treated as optional rather than as a missing install.

Header lines are `KEY value` (`ADEP`, `ADES`, `DEPRWY`, `DESRWY`, `SID`,
`STAR`, `CYCLE`). Waypoint rows are
`<type> <ident> <via> <alt_ft> <lat> <lon>`, where type 1 is an airport, 2 an
NDB, 3 a VOR, 11 a fix and 28 a plain lat/lon point. A `via` of `DRCT`, `ADEP`
or `ADES` means "no airway". Verified against a SimBrief-generated
`MMMYLEMD01.fms` (50 legs, cycle 2507).

### The sim's own web API

X-Plane 12.1.1 and later run a web server, by default on port **8086**, and
nothing has to be installed into the sim to use it:

* `GET /api/v3/datarefs?filter[name]=<name>&fields=id,name` resolves dataref
  names to ids.
* `ws://<host>:8086/api/v3` accepts `dataref_subscribe_values` and then pushes
  `dataref_update_values` messages.

Three things about it are not obvious and cost time if you rediscover them:

1. **Dataref ids are assigned per session.** They must be re-resolved on every
   reconnect; caching them across a sim restart subscribes to the wrong values.
2. **Only changed values are sent.** Updates must be merged into the state,
   never used to replace it.
3. **The resolve request must ask for `Connection: close`.** X-Plane will not
   accept the WebSocket upgrade while the keep-alive socket from that (large)
   query is still open, and the connection then fails silently, forever.

String datarefs (`acf_descrip`, `acf_tailnum`) arrive base64-encoded and
NUL-padded.

### What the flight tracker reads

The logbook is filled by `tracker.py` from the same subscription the map
uses, plus four datarefs. All of them were checked against the list the sim
ships, `<X-Plane 12>/Resources/plugins/DataRefs.txt` (build 1210 on the
developer's Windows install), rather than taken from memory:

| Dataref | Type | Unit | Used for |
| --- | --- | --- | --- |
| `sim/flightmodel/weight/m_fuel_total` | float | kg | fuel at block off / on |
| `sim/cockpit2/controls/parking_brake_ratio` | float | ratio | "parked" at the gate |
| `sim/flightmodel/engine/ENGN_running` | int[16] | boolean | "parked": engines off |
| `sim/flightmodel/forces/g_nrml` | float | G | touchdown load |
| `sim/aircraft/view/acf_ICAO` | byte[40] | string | the type, for the logbook |
| `sim/aircraft/view/acf_ui_name` | byte[250] | string | the add-on's name, for the model name |

Which name to show: on the developer's install the ToLiSs A320neo reports
`acf_descrip` = "A320 with high fidelity system modelling" (the author's
blurb), `acf_ui_name` = "ToLiSs A320 Hi Def" (the add-on and its rendering
variant), and `acf_ICAO` = "A20N". None of them is the model on its own, so
`aircraft_types.model_name` spells a known designator out ("Airbus A320neo")
and otherwise uses the UI name without its variant suffix.

`m_fuel_total` is in kilograms. Its neighbour `sim/aircraft/weight/acf_m_fuel_tot`
is documented in the same file as "appears to be in lbs" — it is the
aircraft's fuel *capacity*, not what is in the tanks, and is not used.

**Array datarefs arrive as a JSON array of every slot.** Verified against
X-Plane 12.4.4 on Windows with the ToLiss A320neo parked cold and dark at
LSZH: subscribing to `ENGN_running` without an index delivered

```
{"engRunning": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], "engines": 2,
 "fuelKg": 7000.0, "parkBrake": 1.0, "onGround": 1}
```

All sixteen slots come, whatever the aircraft has, so
`simlink._running_engines` counts only the first `acf_num_engines` of them.
All 30 datarefs the app asks for resolved on that install.

**`altitude_ft_pilot` is the altimeter, not the elevation.** In the same
session the A320 at LSZH (field elevation 1,416 ft) read 957 ft: a cold and
dark cockpit whose baro is not set to local QNH. The readouts show it because
it is what the pilot sees; anything that needs where the aircraft really is -
the map's camera, the trail - uses `sim/flightmodel/position/elevation`.

**On Windows, a running X-Plane is recognised by its web API.** The process
check in `actions.is_running` only sees an X-Plane this app started (or, on
Linux, any process from the install). When the web API answers, the server
reports the sim as running and refuses to launch a second copy.

Two things the tracker deliberately does with these:

* **Durations come from `sim/time/zulu_time_sec`**, not the wall clock, so a
  paused sim stops the block clock and time acceleration speeds it up. The
  clock wraps at midnight; a jump of more than 15 minutes between samples is
  the user changing the time, and is not counted.
* **The landing rate is the last `vh_ind_fpm` seen in the air.** By the first
  sample with `onground_any` set, the gear has already absorbed the descent
  and the value is near zero. The tracker samples at 5 Hz.

### `hpath` is not a track when the aircraft is stopped

`sim/flightmodel/position/hpath` is the direction of the velocity vector, so
with no velocity it is noise. Measured on the developer's install, parked at
MMMY in an A330 with the parking brake set:

```
gs 0.000 kt   psi (heading) 31.348   hpath 290.045
gs 0.000 kt   psi (heading) 31.348   hpath 128.582
gs 0.000 kt   psi (heading) 31.348   hpath  76.306
gs 0.000 kt   psi (heading) 31.348   hpath 304.555
```

Heading was rock steady and the position did not move at all; `hpath` swung
across the whole compass several times a second. Anything that orients from
track — the aircraft icon, a track-up map — spins on the spot unless it stops
believing `hpath` at low speed. `simlink.py` reports heading as the track
below `TRACK_VALID_KT` (5 kt).
