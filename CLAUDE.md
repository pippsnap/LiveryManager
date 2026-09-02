# LiveryManager — notes for Claude Code

An app for managing X-Plane 12 aircraft liveries, with a seatback-style moving
map of the flight in progress. Python 3.10+, **standard library only** in the
core, a local web UI, and a CLI. See
[README.md](README.md) for what it does and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how it is put together.

## Before you touch the scanner

Read [docs/XPLANE_LIVERIES.md](docs/XPLANE_LIVERIES.md). It records how X-Plane
actually lays out aircraft and liveries — and, at the end, what the map reads:
`apt.dat`, `.fms` plans, and the sim's own web API — verified against a real
install rather than guessed. If you need a new fact about the file layout, **verify it against
a real installation and add it to that document** — do not infer it.

A real install is usually available on the developer's machine; find it with:

```bash
cat ~/.x-plane/x-plane_install_12.txt      # Linux
python3 -c "from liverymanager import xplane; print([str(v.path) for v in xplane.detect_installs()])"
```

## Where to look things up: x-dispatch

A second X-Plane app is checked out next door at
`/home/fabian/Dokumente/Github/x-dispatch` (Electron + React + MapLibre +
SQLite). It solves a lot of the same problems, and its parsers are a good
second opinion when the file format is ambiguous — **consult it before
guessing, and prefer it over inventing an interpretation**. Useful corners:

| Where | What it settles |
| --- | --- |
| `src/lib/parsers/apt/` | `apt.dat` row codes, bezier handling, the line-type/light-type ambiguity |
| `src/lib/parsers/nav/` | `earth_nav/fix/awy.dat` and the CIFP procedure files — none of which we read yet |
| `src/lib/taxiGraph/` | Building a graph from the `1200` taxi network and routing over it |
| `src/lib/simbrief/`, `src/main.ts` | The SimBrief endpoint and its error shapes |
| `src/components/Map/` | Airport, navigation and traffic layers; terrain and tile caching |
| `src/main.ts` (CSP block) | Every keyless third-party endpoint they use, in one list |

Two caveats, both important:

1. **It is GPL-3.0-only and this project is not.** Read it for *facts* —
   file layouts, endpoints, which row code means what. Do not copy its code.
   A fact about a file format is not copyrightable; a function is.
2. Its answers are a starting point, not ground truth. Anything about the
   X-Plane file layout still has to be **verified against a real install**
   and written into [docs/XPLANE_LIVERIES.md](docs/XPLANE_LIVERIES.md), per
   the rule above.

[docs/ideas.md](docs/ideas.md) has a feature-by-feature comparison of the two
maps, what was taken and why, and what is still worth taking.

## Commands

```bash
python3 -m liverymanager                              # web UI
python3 -m liverymanager web --no-browser --port 8791 # UI without opening a browser
python3 -m liverymanager web --mock --speed 400       # map, flying without the sim
python3 -m liverymanager status | doctor | ls | info  # CLI
python3 -m unittest discover -s . -p "test_*.py"      # the whole suite, ~10 s
```

## Rules that matter

1. **Every write to the X-Plane folder goes through `actions.py`.** It must
   call `ensure_inside`, refuse to overwrite an existing destination, validate
   any user-supplied name, and have a test. This code runs against people's
   simulator installs; a bug here loses their work.
2. **Move, never copy; trash, never delete.** Enable/disable and delete are
   renames. Only `purge` destroys data, and only when the user asks.
3. **No third-party dependencies in the core.** Optional extras are fine when
   the app still works without them — `preview.py` shows the pattern for
   Pillow.
4. **The browser never sends a path.** Liveries are addressed by id and
   resolved against the in-memory library server-side.
5. **Tests must not touch the real install or the real config.** Use
   `InstallTestCase`, which builds a synthetic tree and redirects the XDG dirs.
6. **The moving map reads the sim; it never writes to it.** `simlink.py`
   subscribes to datarefs and must never set one or send a command. Outside
   the sim the map reads `apt.dat` and `.fms` plans and writes nothing back
   into the X-Plane folder — only the route, into the app's own data folder.
7. Comments explain constraints, not mechanics. Match the surrounding style.

## Verifying UI changes

The test suite does not cover the front end. Screenshot it headlessly, and give
the page time to fetch its data:

```bash
google-chrome-stable --headless=new --disable-gpu --hide-scrollbars \
  --virtual-time-budget=12000 --window-size=1600,1000 \
  --screenshot=/tmp/ui.png "http://127.0.0.1:8791/?t=<token from startup>"
```

For layout questions, write measurements into `document.title` from the page
and read them back with `--dump-dom`. Guessing at CSS bugs from a screenshot
wastes more time than measuring.

**The map needs a different approach.** `--virtual-time-budget` never settles
while its SSE stream is open, and Chrome hangs. Start headless Chrome with
`--remote-debugging-port=9333`, then `Page.navigate` / wait /
`Page.captureScreenshot` over the DevTools WebSocket — `liverymanager.wsclient`
is a good enough client for it. Open the map directly with `?view=map` on the
app URL, or `/static/map.html?t=<token>` for the page on its own.

## Agents

Task-specific agents live in [.claude/agents/](.claude/agents/). Use
`xplane-domain-expert` before changing scanning assumptions, and
`livery-safety-reviewer` before shipping anything that writes to disk.
