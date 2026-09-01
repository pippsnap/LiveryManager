# LiveryManager

A local app for keeping an overview of the liveries installed in your
**X-Plane 12** aircraft. Point it at your X-Plane folder and it finds every
aircraft, every livery, what they weigh, what they look like, and what is
broken — then lets you enable, disable, rename and delete them without digging
through folders.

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

Around 170 tests covering detection, validation, scanning, every mutation,
unpacking, installing, the safety guards and the HTTP layer. They build a synthetic X-Plane tree in a
temporary folder and never touch your real install.

## Status

Version 0.1. Managing your library and installing what you download both work
and are tested against a real installation. The app never fetches anything
itself — your browser downloads, LiveryManager installs.
