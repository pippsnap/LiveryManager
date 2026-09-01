# LiveryManager — notes for Claude Code

An app for managing X-Plane 12 aircraft liveries. Python 3.10+, **standard
library only** in the core, a local web UI, and a CLI. See
[README.md](README.md) for what it does and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how it is put together.

## Before you touch the scanner

Read [docs/XPLANE_LIVERIES.md](docs/XPLANE_LIVERIES.md). It records how X-Plane
actually lays out aircraft and liveries, verified against a real install rather
than guessed. If you need a new fact about the file layout, **verify it against
a real installation and add it to that document** — do not infer it.

A real install is usually available on the developer's machine; find it with:

```bash
cat ~/.x-plane/x-plane_install_12.txt      # Linux
python3 -c "from liverymanager import xplane; print([str(v.path) for v in xplane.detect_installs()])"
```

## Commands

```bash
python3 -m liverymanager                              # web UI
python3 -m liverymanager web --no-browser --port 8791 # UI without opening a browser
python3 -m liverymanager status | doctor | ls | info  # CLI
python3 -m unittest discover -s . -p "test_*.py"      # the whole suite, ~4 s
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
6. Comments explain constraints, not mechanics. Match the surrounding style.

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

## Agents

Task-specific agents live in [.claude/agents/](.claude/agents/). Use
`xplane-domain-expert` before changing scanning assumptions, and
`livery-safety-reviewer` before shipping anything that writes to disk.
