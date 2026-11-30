# LiveryManager

A flight companion for **X-Plane 12**. It manages the liveries installed in
your aircraft, keeps your fleet of airframes and your pilot logbook, loads
your SimBrief plans by itself, tracks every flight from gate to gate, and
follows it on a seatback-style moving map.

It does what SimToolkitPro does for X-Plane without its connector: there is
**no plugin to install into the sim**. LiveryManager reads X-Plane through the
web API built into 12.1.1 and later, so there is nothing in the sim to crash —
and it only ever reads.

![The livery browser](docs/screenshot.png)

## Why

Livery folders accumulate. After a season of downloading paints you have
hundreds of folders spread across a dozen aircraft, no idea which ones you
actually use, no idea how many gigabytes they cost, and no way to hide one
without deleting it. X-Plane itself offers no management at all: it loads
whatever is in `liveries/` and that is that.

## Quick start

Requires **Python 3.10 or newer**. Nothing else — the app runs on the standard
library.

```bash
git clone <this repo>
cd LiveryManager
python3 -m liverymanager
```

Your browser opens on the setup screen. LiveryManager reads the path recorded
by the X-Plane installer, so your install is usually already listed — click it,
and you are done.

![Setup](docs/screenshot-setup.png)

Optionally install it as a command, and add thumbnail support for `.dds`
textures:

```bash
pip install -e ".[thumbnails]"
liverymanager
```

## What it does

* **Finds your install by itself** from the file the X-Plane installer writes,
  and validates the folder before accepting it, so a wrong path is caught at
  setup rather than showing an empty library.
* **Scans the whole library in well under a second** — 118 liveries across
  6.4 GB took 0.19 s on the machine it was built on — because it only walks
  livery folders, never the aircraft's own gigabytes.
* **Shows real previews.** Most liveries ship the icon X-Plane renders for its
  aircraft picker; that image is used as the thumbnail.
* **Enable and disable without deleting.** X-Plane has no such concept, so a
  disabled livery is moved to a `liveries_disabled/` folder beside `liveries/`,
  where the sim will not look. Instant, reversible, and obvious to anyone who
  finds the folder later.
* **Deletes are undoable.** A delete moves the folder into a trash inside your
  X-Plane install; restore it from the Trash button until you purge it.
* **Points out what is broken**: empty livery folders, liveries with no
  textures (usually unzipped one level too deep, which silently shows the
  default paint), archives that were never unpacked, `__MACOSX` junk, duplicate
  names.
* **Search and filter** across every aircraft at once, by name, airline, author
  or tag, sorted by size when you are hunting for what to remove.
* **Installs what you download.** Download a paint in your own browser from
  wherever you like; LiveryManager watches your downloads folder, unpacks the
  archive, works out which of your aircraft it is for — the picker icons inside
  a pack name the `.acf` they belong to — and installs it. When the aircraft is
  not obvious it waits and asks. You can also drop a `.zip` onto the panel, or
  point it at archives you downloaded earlier.

## Flying with it

The app opens on the **Dashboard**: the flight in progress, the airframe you
are flying, your SimBrief plan, your last landing and your logbook totals.
The sidebar has the rest.

* **Flights are tracked by themselves.** The moment the aircraft moves, a
  flight starts. The tracker follows it through taxi, takeoff, climb, cruise,
  descent, approach and landing, and logs it when you park — stopped with
  the parking brake set or the engines off. It records block and air time
  (in sim time, so pausing and time acceleration are handled), fuel used,
  distance flown, the landing rate and G, bounces, the highest altitude and
  the track. Taxiing out and back without taking off is not logged. Closing
  the app mid-flight is fine: the flight is saved and picked up again.
* **Live Map** follows the flight on a flat chart: the route you filed, the
  track you have flown, the aircraft, and a panel with progress, time to go,
  arrival time and the next fix. On the ground it opens on the airport,
  drawn from your own scenery's `apt.dat` — pavement, runways, taxi lines,
  hold-short bars and every stand by name — and any airport you zoom into is
  drawn the same way. Satellite imagery is a click away.
* **Infotainment** is the seatback moving map described below. Both maps
  can be used in the same flight; each only runs while it is on screen.
* **My Logbook** shows every flight on a world map with totals, search and
  sorting. Open a flight for its track, times and landing; correct any field,
  add flights by hand, or export the lot as CSV.
* **My Fleet** is your airframes: registration, type, airline, where it is
  parked, and its hours, flights, fuel burned and distance from the logbook.
  An airframe points at an aircraft and livery you have installed, so its
  card shows that livery. *Add to fleet* on any livery fills the airframe in
  from the livery's name (`[IAE] Airbus Prototype F-WWDB` becomes F-WWDB,
  Airbus Prototype). Pick the airframe you are flying — or let a SimBrief plan
  that names its registration pick it — and every flight is logged against
  it, then the airframe is parked at the destination.
* **Plan a Flight** shows the whole SimBrief OFP — route, fuel, weights,
  schedule, METARs and the navlog — and starts a new one: choose an airframe
  and the departure is its current location. With your pilot ID saved in
  **Settings**, the app checks SimBrief every few minutes and loads a new
  plan onto the map without a click. A plan generated mid-flight waits until
  the current flight is logged rather than replacing it.

Everything is kept in the app's own data folder (`%LOCALAPPDATA%\liverymanager`
on Windows, `~/.local/share/liverymanager` on Linux): `logbook.json`,
`fleet.json` and the flight in progress. Nothing of it is written into X-Plane.

## The moving map

The app also flies with you. Switch to **Infotainment** in the sidebar and you get a
seatback-style moving map of the flight in progress: a Cesium globe over
satellite imagery, the route ribbon with times at both ends, and the readouts
a cabin screen shows — altitude, ground speed, outside air, time to
destination, wind, next fix.

Nothing is installed into X-Plane. The sim has shipped a web server since
12.1.1, so LiveryManager opens one WebSocket to it, subscribes to about twenty
datarefs and fans the state out to the page. It costs the sim almost nothing,
and it only ever reads — the map cannot move your aeroplane.

* **Six views.** Map, Forward, Tail, Wing, Below and World. The forward and
  tail views are rendered from terrain, not captured from the sim, so they
  cost the simulator nothing either.
* **Airports come from X-Plane's own `apt.dat`**, so every code the sim knows
  works, including scenery you installed. 38,888 airports on the developer's
  install.
* **Filed flight plans.** Drop a SimBrief or X-Plane `.fms` in any of

  1. `<X-Plane 12>/Output/FMS plans` — where the sim and SimBrief's downloader
     write, and the first place searched,
  2. `~/.local/share/liverymanager/plans`,
  3. a `plans/` folder beside wherever you started the app,

  then press `R` and pick it. The map follows the routing, measuring progress
  *along* the route rather than direct to the destination. Plans are read from
  disk each time you open that panel, so a file you drop in while flying shows
  up without a restart. The plan is read from the file, not from the
  aircraft's FMS — see the seams below.
* **Airport diagrams.** The two ends of your route — and whatever field you
  are at or approaching — are drawn on the globe from the sim's own
  `apt.dat`: pavement coloured by surface, runways, taxiway centrelines and
  hold-short bars, every stand with its name. They appear within about 30 nm
  of the field, and the stand names when you are close enough to be taxiing.
  `A` opens a card with the runway table, the published frequencies and the
  parking count. It opens on the field you are at when there is one, on the
  destination once you are airborne, and on the origin before you leave —
  the other tabs are a click away.

  The first run after an update re-parses `apt.dat`, which takes a few
  seconds; the diagrams appear as soon as it lands.
* **SimBrief.** Put your pilot ID in the route sheet and *Import latest OFP*
  pulls the plan you generated on simbrief.com: the route goes on the map and
  the briefing — fuel, weights, cruise level, alternate — into the airport
  card. The plan is written as an `.fms` into the app's own data folder, so it
  joins the list of filed plans; nothing is written into your X-Plane folder.
  The ID is remembered after the first import.
* **Keys:** `1`–`6` switch view, `R` sets the route, `A` opens the airport
  card, `C` toggles the airport diagrams, `M` cycles the basemap, `L` toggles
  borders and place names, `F` is fullscreen.

Work on the map without starting the sim:

```bash
python3 -m liverymanager web --mock            # a simulated LSZH → OMDB leg
python3 -m liverymanager web --mock --speed 400 # the whole flight in a minute
```

The basemaps (Esri, OpenStreetMap, OpenTopoMap, EOX Sentinel-2),
terrain and Cesium itself are fetched from their public CDNs, so the map — and
only the map — needs a network connection.

**Terrain** is on by default and needs no account: elevation comes from Esri's
global WorldElevation3D service, which Cesium reads natively. The forward,
tail and wing views look out over real ground, and an aircraft on a stand sits
on the field rather than hovering over a smooth ellipsoid. `T` turns it off
(and the choice sticks). A Cesium ion token still wins where you have one —
`?ion=YOUR_TOKEN` on the map frame's URL — since its terrain is finer and it
brings its own imagery.

## Command line

Everything the UI does works from a terminal too.

```bash
liverymanager setup                    # auto-detect and save
liverymanager setup "/path/X-Plane 12" # or say where it is
liverymanager status                   # totals for the whole library
liverymanager aircraft                 # aircraft with livery counts and sizes
liverymanager ls --disabled            # list liveries, filtered
liverymanager ls --search lufthansa
liverymanager info "757 DHL"           # everything about one livery
liverymanager disable "757 DHL"        # hide it from X-Plane
liverymanager enable "757 DHL"
liverymanager rename "757 DHL" "757 DHL Express"
liverymanager delete "757 DHL"         # to the trash
liverymanager trash                    # list, --restore <id>, --purge
liverymanager install paint.zip        # unpack and install one archive
liverymanager downloads                # install what is in your downloads folder
liverymanager doctor                   # report every problem it can find
liverymanager web --no-browser         # just serve the UI
liverymanager web --mock               # UI plus a simulated flight on the map
liverymanager web --xp-port 8086       # where X-Plane's web server is
```

Liveries can be named by id or by any unique part of their name.

## Is it safe to point at my install?

That was the main design constraint. The rules the code follows:

* Nothing is written until you ask for it. Scanning only reads.
* Enabling, disabling and renaming are **folder moves within your aircraft
  folder** — no copying, no rewriting, no touching the files inside.
* Deleting moves the folder to `<X-Plane>/.liverymanager/trash/`. Only
  **Purge** destroys anything.
* Every write is checked to be inside `<X-Plane>/Aircraft`, refuses to
  overwrite an existing folder, and validates any name you type.
* The web UI listens on localhost only and requires a token that is generated
  per run and printed in your terminal.
* The moving map only reads: it subscribes to datarefs, sets none, and sends
  the sim no commands. Outside the sim it reads `apt.dat` and any `.fms` plan,
  and writes nothing back into the X-Plane folder.

## Documentation

| Document | What is in it |
| --- | --- |
| [docs/XPLANE_LIVERIES.md](docs/XPLANE_LIVERIES.md) | How X-Plane 12 actually stores aircraft and liveries, verified against a real install. Read this first if you touch the scanner. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module map, data flow, and the reasoning behind the design. |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Running the app and the tests, verifying the UI, house rules. |
| [docs/ROADMAP.md](docs/ROADMAP.md) | What comes next. |

## Tests

```bash
python3 -m unittest discover -s . -p "test_*.py"
```

Around 325 tests covering detection, validation, scanning, every mutation,
unpacking, installing, the safety guards, the HTTP layer, the map's
airport, flight-plan and sim-link parsing, and the flight tracker, logbook,
fleet and SimBrief polling — whole flights are flown through the tracker as
scripted snapshots. They build a synthetic X-Plane tree in a
temporary folder and never touch your real install.

## Status

Version 0.1. Managing your library, installing what you download, and the
moving map all work and are tested against a real installation. The flight
tracker, logbook and fleet are tested against the simulated flight
(`--mock`) and scripted flights, and the app has been connected to a live
X-Plane 12.4.4 session: every dataref resolves and the parked state reads
correctly. A whole flight has not yet been logged from the live sim. The app never
fetches liveries itself — your browser downloads, LiveryManager installs.
