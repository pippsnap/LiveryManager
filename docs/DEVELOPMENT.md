# Working on LiveryManager

## Running it

```bash
python3 -m liverymanager                 # web UI (opens a browser)
python3 -m liverymanager web --no-browser --port 8791
python3 -m liverymanager status

# the moving map, flying a simulated leg so X-Plane is not needed
python3 -m liverymanager web --mock --speed 400
python3 -m liverymanager web --mock --acf "Airbus A330-300" --engines 2
# --mock flies gate to gate - taxi, flight, landing, parking - so the
# tracker logs a flight each cycle: at --speed 400 that is about a minute.
```

No virtualenv or install step is needed — the app imports nothing outside the
standard library. Install it properly with `pip install -e .` if you want the
`liverymanager` command on your PATH.

## Tests

```bash
python3 -m unittest discover -s . -p "test_*.py"     # ~325 tests, ~25 s
python3 -m unittest tests.test_actions -v            # one module
```

The suite uses `unittest` rather than pytest so it runs on a machine with
nothing installed. `tests/support.py` builds a synthetic X-Plane tree in a
temporary folder that mirrors the real quirks: a publisher folder, an add-on
with `_XP11_StdDef` variants, a livery with `objects/`, an empty livery, and a
pack that was never unzipped.

The same tree carries what the map reads: a three-airport `apt.dat` under
`Global Scenery/`, and a filed plan in `Output/FMS plans`.

`InstallTestCase` also redirects `XDG_CONFIG_HOME`/`XDG_CACHE_HOME`/
`XDG_DATA_HOME` into the temporary folder, so **tests never touch your real
config or your real X-Plane install**. Keep it that way: any new test that
needs a library should go through `self.library()`.

## Verifying the UI

The UI is not covered by the test suite, so check it in a real browser. For a
quick automated look, screenshot it headlessly:

```bash
python3 -m liverymanager web --no-browser --port 8791 &
# the URL with its token is printed on startup
google-chrome-stable --headless=new --disable-gpu --hide-scrollbars \
  --virtual-time-budget=12000 --window-size=1600,1000 \
  --screenshot=/tmp/ui.png "http://127.0.0.1:8791/?t=<token>"
```

`--virtual-time-budget` matters: the page fetches its data after load, so a
plain screenshot catches an empty shell.

**Not for the map**, though: virtual time never advances while the map's SSE
stream is open, and Chrome hangs until it is killed. Drive a real headless
Chrome over the DevTools protocol instead — start it with
`--remote-debugging-port`, `Page.navigate`, wait, `Page.captureScreenshot`.
`liverymanager.wsclient` is enough of a WebSocket client to do it in a dozen
lines. `?view=map` on the app URL opens straight onto the map, which is what
makes it screenshottable at all.

To measure layout rather than eyeball it, have the page write numbers into
`document.title` and read them back with `--dump-dom | grep title`. That is how
the grid row-sizing bug was found — the cards were being clipped to 16 px
because auto-placed rows were not sized by content, fixed with
`grid-auto-rows: max-content`.

## House rules

* **Anything that writes to the X-Plane folder goes through `actions.py`** and
  gets `ensure_inside`, a refusal to overwrite, and a test. No exceptions:
  this code runs against people's simulator installs.
* **Prefer moving to deleting.** If a new feature needs to remove something,
  route it through the trash.
* **Keep the standard-library-only rule** for the core. Optional extras are
  fine if the app still runs without them (see `preview.py` for the pattern).
* **Layout knowledge belongs in `scanner.py`**, and any new assumption about
  X-Plane's file layout should be verified against a real install and written
  down in `docs/XPLANE_LIVERIES.md`.
* **`--mock` keeps its flights to itself.** The tracker logs the simulated
  flight into `<data>/mock/` and never moves an airframe, so trying the map
  out leaves the pilot's logbook and fleet as they were. Keep it that way
  (`FlightOps(state_dir=...)`).
* **The sim link reads and never writes.** `simlink.py` subscribes to
  datarefs; it must never set one or send a command. A map that can move the
  aeroplane is a map that can crash it.
* Comments explain constraints, not mechanics.
