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
| `actions.py` | Every write: enable, disable, rename, delete, restore, purge. All the safety rules. |
| `preview.py` | Turning a livery's images into a cached thumbnail. Degrades without Pillow. |
| `library.py` | Holds current state, serialises mutations behind a lock, re-scans after writes. |
| `cli.py` | argparse front end. |
| `web/server.py` | HTTP, routing, auth, static files. `Api` holds the request logic, free of HTTP details. |
| `web/static/` | The UI: one HTML file, one stylesheet, one script. No build step. |

## Decisions worth knowing

**No dependencies.** The app runs on a bare Python 3.10+. That matters for a
tool flight simmers install alongside a game rather than inside a dev
environment. Pillow is optional and only widens thumbnail support (`.dds`) and
downscales huge textures; without it the UI still works and simply shows fewer
previews.

**A local web UI instead of a desktop toolkit.** Tkinter is not installed on
every Linux box (it was broken on the machine this was built on), PySide6 is a
150 MB dependency, and neither renders a thumbnail grid as easily as a browser.
A localhost server reaches the same UI on any OS, and it is the natural shape
for the planned downloader, which will need to talk HTTP anyway.

**The browser is not trusted with paths.** Liveries are addressed by a short
id derived from their path (`make_id`). The server resolves an id against the
in-memory library, so a crafted request cannot name a folder that is not in it.
Paths still get checked with `ensure_inside` before any write, because defence
in depth costs nothing here.

**The API is token-gated.** Any process on the machine can reach a localhost
port. A per-run token, printed in the terminal and passed in the URL, keeps the
API to the browser window the user actually opened. Static files are served
without it; they contain nothing.

**Full re-scan after every mutation.** A scan of a 6.4 GB, 118-livery install
takes under 0.2 s because only `liveries/` folders are walked, never the
aircraft's own data. That buys correctness for free: ids change when a folder
moves, and there is no cache to invalidate incorrectly.

**Moves, never copies; and never a real delete.** Enable/disable is a rename
within the aircraft folder. Delete is a rename into a trash folder inside the
X-Plane install, so it stays on the same filesystem and is instant even for a
gigabyte of textures. `purge` is the only operation that destroys anything, and
only the user can trigger it.

## Data flow of a click

1. The browser POSTs `/api/livery/<id>/disable` with the session token.
2. `Handler` authenticates, parses, and calls `Api.livery_action`.
3. `LiveryLibrary.set_enabled` takes the lock, resolves the id to a `Livery`.
4. `actions.set_enabled` checks the path is inside `Aircraft/`, refuses an
   existing destination, and renames the folder into `liveries_disabled/`.
5. `LiveryLibrary` re-scans and returns the whole library.
6. The page re-renders from that payload — no client-side state to drift.
