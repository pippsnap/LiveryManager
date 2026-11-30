# Architecture

## Shape of the app

```
                    ┌──────────────┐
   browser  ◄─HTTP──┤ web/server.py│  local, token-protected, stdlib only
                    └──────┬───────┘
                           │
   terminal ◄──────► cli.py│
                           ▼
                    ┌──────────────┐
                    │  library.py  │  LiveryLibrary: config + scan + lock
                    └──┬────┬────┬─┘
                       │    │    │
          scanner.py ◄─┘    │    └─► actions.py   (writes to disk)
                            │
                       models.py     (Aircraft / Livery / Library)
             xplane.py ─────┘        (find and validate the install)
             config.py                (user settings on disk)
             preview.py                (thumbnails, optional Pillow)
```

Installing a downloaded livery is a second path into the same `actions.py`:

```
   Downloads/ ──► watcher.py ──► staging.py ──► archive.py ──► actions.py
                  what just       which of your   unpack and     install
                  landed there    aircraft is it  check it       into it
```

The moving map is the other half of the app, and hangs off a facade of its
own:

```
   browser ◄─SSE──┐
                  │
          ┌───────┴────────┐
          │  flightmap.py  │  FlightMap: route, airports, plans, sim link
          └──┬─────┬─────┬─┘
             │     │     │
   simlink.py┘     │     └─ fms.py       (filed flight plans, read-only)
      │            └─────── airports.py  (apt.dat → ICAO lookup, cached)
      └── wsclient.py ────► X-Plane's own web server on :8086
```

The pilot's side - tracking, logbook, fleet, SimBrief - is a third facade,
built on the map's sim link and the library:

```
                   ┌───────────────┐
   browser ◄─poll──┤ flightops.py  │  FlightOps: two background loops
                   └─┬──┬───┬───┬──┘
                     │  │   │   └─► simbrief.py   (poller: new OFP -> route)
          tracker.py◄┘  │   └─────► fleet.py      (airframes, by registration)
     (5 Hz, from the    └─────────► logbook.py    (finished flights)
      map's SimLink)                    │
                                  jsonstore.py    (atomic JSON, app data dir)
```

`LiveryLibrary` is the only thing the two front ends talk to. Both the CLI and
the web UI are thin: they format output and collect input, and every decision
about the filesystem lives below them. Adding a third front end (a native GUI,
say) means implementing exactly one interface.

## Module responsibilities

| Module | Owns |
| --- | --- |
| `config.py` | Where settings live per platform, and reading/writing them atomically. |
| `xplane.py` | Finding installs and proving a folder really is one. No knowledge of liveries. |
| `models.py` | `Aircraft`, `Livery`, `Library`, id generation, human-readable sizes. Pure data. |
| `scanner.py` | Filesystem → models. All the X-Plane layout knowledge lives here. |
| `actions.py` | Every write: enable, disable, rename, delete, restore, purge, install. All the safety rules. |
| `archive.py` | Unpacking an archive and finding the liveries in it. Trusts nothing inside one. |
| `staging.py` | The holding area between "downloaded" and "installed", and the guess at which aircraft a pack is for. |
| `watcher.py` | Polls the downloads folder for archives that have finished arriving. |
| `preview.py` | Turning a livery's images into a cached thumbnail. Degrades without Pillow. |
| `library.py` | Holds current state, serialises mutations behind a lock, re-scans after writes. |
| `cli.py` | argparse front end. |
| `web/server.py` | HTTP, routing, auth, static files. `Api` holds the request logic, free of HTTP details. |
| `web/static/` | The UI: one HTML file, one stylesheet, one script. No build step. |
| `flightmap.py` | The moving map's facade: the route, and the three things below it. |
| `simlink.py` | One connection to a running X-Plane, and the latest value of every dataref. Reads only. |
| `wsclient.py` | A minimal RFC 6455 client, because the core takes no dependencies. |
| `airports.py` | `apt.dat` → an ICAO lookup, parsed once and cached, plus where each airport sits in the file. |
| `aptlayout.py` | One airport's block of `apt.dat` → the runways, pavement, markings and stands the map draws. |
| `fms.py` | Filed `.fms` flight plans. |
| `simbrief.py` | Fetching an OFP by pilot ID, and writing it out as a plan the rest of the map already understands. |
| `web/static/map.*` | The map page: a Cesium globe, framed by the shell. |
| `tracker.py` | One flight, gate to gate, as a pure state machine fed snapshots: phases, times, fuel, distance, the landing. |
| `logbook.py` | Finished flights in `logbook.json`: validation, stats, CSV. |
| `fleet.py` | Airframes in `fleet.json`, and reading a registration and airline out of a livery's name. |
| `flightops.py` | The facade over those three and SimBrief: the sampler and poller threads, and filling a flight in from the plan and the airframe. |
| `jsonstore.py` | Atomic JSON writes; a damaged file is set aside, never overwritten. |
| `web/static/ops.js` | Dashboard, Plan a Flight, Logbook, Fleet and Settings. Leaflet is loaded from unpkg, pinned by hash, the first time a map is shown. |
| `web/static/live.js` | The Live Map: the aircraft from `/api/map/stream`, the track from `/api/flight/track`, the filed route, and airport charts from `/api/map/layout`. |
| `aircraft_types.py` | ICAO type designators spelled out, and the readable model name the map and logbook show. |

## Decisions worth knowing

**No dependencies.** The app runs on a bare Python 3.10+. That matters for a
tool flight simmers install alongside a game rather than inside a dev
environment. Pillow is optional and only widens thumbnail support (`.dds`) and
downscales huge textures; without it the UI still works and simply shows fewer
previews.

**A local web UI instead of a desktop toolkit.** Tkinter is not installed on
every Linux box (it was broken on the machine this was built on), PySide6 is a
150 MB dependency, and neither renders a thumbnail grid as easily as a browser.
A localhost server reaches the same UI on any OS.

**The browser is not trusted with paths.** Liveries are addressed by a short
id derived from their path (`make_id`). The server resolves an id against the
in-memory library, so a crafted request cannot name a folder that is not in it.
Paths still get checked with `ensure_inside` before any write, because defence
in depth costs nothing here.

**The API is token-gated.** Any process on the machine can reach a localhost
port. A per-run token, printed in the terminal and passed in the URL, keeps the
API to the browser window the user actually opened. Static files are served
without it; they contain nothing.

**The map is a second page, framed rather than merged.** Cesium brings a lot
of global CSS with it, and both halves of the app want the whole viewport, so
`map.html` is its own document inside an `<iframe>` rather than a section of
`index.html`. It is still one app: one process, one port, one session token,
and the frame is not created until the Map view is first opened, so a session
that never opens it never fetches Cesium.

**The sim is read, never written.** `simlink.py` subscribes to datarefs and
sets none, and sends no commands. The map cannot move the aeroplane, and a bug
in it cannot.

**One WebSocket for every browser.** The link to X-Plane is held once by the
server; browsers get Server-Sent Events at 10 Hz and interpolate to 60 fps.
Opening the map in three tabs still costs the sim one subscription.

**Full re-scan after every mutation.** A scan of a 6.4 GB, 118-livery install
takes under 0.2 s because only `liveries/` folders are walked, never the
aircraft's own data. That buys correctness for free: ids change when a folder
moves, and there is no cache to invalidate incorrectly.

**Moves, never copies; and never a real delete.** Enable/disable is a rename
within the aircraft folder. Delete is a rename into a trash folder inside the
X-Plane install, so it stays on the same filesystem and is instant even for a
gigabyte of textures. `purge` is the only operation that destroys anything, and
only the user can trigger it.

**Downloads come in through the filesystem, not the network.** The app fetches
nothing itself: you download a paint in your own browser, which is the only
thing that can pass a site's checks and use the session you are already signed
in to. `watcher.py` notices the archive land, and everything after that is
local. Nothing is installed on a guess — `staging.py` ranks the aircraft you
own against the pack, and only an unambiguous match is installed without being
asked (`LiveryLibrary._certain`).

**The tracker is a pure function of snapshots.** `FlightTracker.update`
takes the dict `SimLink.snapshot` produces and a timestamp, and nothing else.
The tests fly whole flights through it as lists of dicts, so every number it
logs is checked exactly, and the live sim, the mock and a test all drive the
same code.

**Durations are sim time, stamps are wall time.** Block and air time are
summed from the sim's zulu clock, so pause and time acceleration behave the
way they do for the aircraft. When something happened is the real clock.

**A flight survives the app.** The flight in progress is saved every 15 s
and on every phase change. On restart it resumes; a position jump on the
first sample is accepted only if an airliner could have flown it in the time
the app was closed, so restarting the sim elsewhere is still a reposition.

**The airframe is a record, the livery is a link.** An airframe is linked to
a livery by aircraft id and livery *name*, because a livery's id follows its
folder and enabling or disabling it moves the folder. Stats are never stored
on the airframe; they are summed from the logbook when asked, so editing or
deleting a flight cannot leave them wrong.

**A new SimBrief plan never lands mid-flight.** The poller applies a new OFP
at once on the ground; airborne it is held and applied when the flight is
logged. Pressing *Check SimBrief now* is the user saying they mean it, and
applies immediately.

**Two maps, one stream.** The Live Map (Leaflet, in the shell) and the
Infotainment map (Cesium, in a frame) both read `/api/map/stream`. Each opens
it only while it is on screen, and the Cesium frame is not even created
until Infotainment is first opened, so a flight spent on the flat chart never
loads the globe. Airport charts on the Live Map are drawn on a canvas
renderer from the same `apt.dat` layout the globe uses, only from zoom 12 in,
and only the last six are kept.

**The simulated flight has its own logbook.** `--mock` runs `FlightOps` with
a `state_dir`, so the flights it logs and its flight in progress live in
`<data>/mock/`, and airframes are not moved.

## Data flow of a click

1. The browser POSTs `/api/livery/<id>/disable` with the session token.
2. `Handler` authenticates, parses, and calls `Api.livery_action`.
3. `LiveryLibrary.set_enabled` takes the lock, resolves the id to a `Livery`.
4. `actions.set_enabled` checks the path is inside `Aircraft/`, refuses an
   existing destination, and renames the folder into `liveries_disabled/`.
5. `LiveryLibrary` re-scans and returns the whole library.
6. The page re-renders from that payload — no client-side state to drift.

## Data flow of a flight

1. `FlightOps._sample_loop` reads `SimLink.snapshot()` five times a second
   and calls `FlightTracker.update`.
2. Moving on the ground starts a flight at the nearest `apt.dat` airport;
   two samples off the ground are a takeoff; the last vertical speed seen in
   the air is the landing rate; stopped with the brake set or the engines
   off is the arrival.
3. `FlightTracker._complete` builds the entry and hands it to
   `FlightOps._log`, which adds the SimBrief plan if it departed from the
   same field, and the airframe being flown.
4. `Logbook.add` validates and writes it; the airframe is moved to the
   destination; a plan that was held back is applied.
5. The next `/api/live` poll carries a "logged" event, and the page reloads
   the logbook and fleet.

## Data flow of a download

1. `DownloadWatcher` sees a new `.zip` in the downloads folder stop growing.
   (Files that were there before the app started are ignored until the user
   asks for a sweep — `LiveryLibrary.scan_downloads`.)
2. `LiveryLibrary._on_downloaded` is the single funnel for both routes.
3. `StagingArea.add_from_file` unpacks it into the cache — never the X-Plane
   folder — and `archive.find_liveries` reports what is inside.
4. `rank_aircraft` scores the pack against every aircraft owned, using the
   picker icons in the pack, which name the `.acf` they belong to.
5. Certain match and auto-install on: `actions.install_from_dir` moves it in.
   Otherwise it waits in the panel for the user to pick the aircraft.
