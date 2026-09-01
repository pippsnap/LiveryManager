# Roadmap

## Done — v0.1, managing what you already have

Setup with auto-detection and validation, full-library scan with previews and
sizes, enable/disable/rename/delete with an undoable trash, problem detection,
search and filters, a matching CLI, and a test suite.

## Done — installing what you download

Drop a pack in, or let the downloads folder do it for you: the archive is
unpacked into a cache, checked, matched against the aircraft you own, and
installed. An unambiguous match — the pack's picker icons name an `.acf` you
have — goes in without asking; anything else waits in the panel. The "zip with
one extra folder level" case that silently breaks a paint is detected.

## Next — quality of life

These are small, self-contained, and each one is useful on its own.

* **Bulk actions.** Select several liveries (or a whole aircraft) and disable,
  enable or delete them together. The single-item actions already exist; this
  is mostly selection state in the UI plus a loop behind one API call.
* **Duplicates across aircraft.** The same paint installed on both the XP11 and
  XP12 variant of an aircraft is common and wastes gigabytes. Compare by size
  plus file count first, and only hash contents for the candidates that match.
* **"What can I delete?" view.** Liveries sorted by size, showing what has not
  been touched in a year. Folder mtime is already collected.
* **Backup and restore a livery set.** Export the enabled/disabled state (and
  optionally the folders) so a reinstall or a new machine can be brought back
  to the same configuration.
* **Notes and favourites** per livery, stored in LiveryManager's own config so
  nothing is written into the aircraft folder.

## Parked — finding liveries from inside the app

An in-app browser for x-plane.to was built and then taken back out: searching a
catalogue is a different job from managing a library, and the download half
works better in a real browser, which can pass a site's checks and is already
signed in. The code is on the **`xplaneto-browser`** branch — the catalogue
index and its crawler, a saved-forum-thread importer for x-plane.org, and a
URL fetcher with SSRF and size guards. What it taught us stayed behind:

* **Matching a pack to an aircraft you own** was the hard problem, not
  downloading. It lives in `staging.py` and is the reason auto-install can be
  trusted; the regression cases are in `tests/test_install.py`.
* **Respect the sources.** Community sites are ad-supported and their terms do
  not anticipate a scraper. Not fetching at all sidesteps this entirely.
* **Never trust an archive** — absolute paths, `..`, zip bombs. `archive.py`
  owns this and is tested.

If it comes back, it should be a way to *find* a paint that hands the download
to the browser, not a mirror.

## Ideas that need more thought

* Reading X-Plane's own logs to show which liveries you actually fly.
* Comparing two liveries' textures side by side.
* A "livery pack" format for sharing a curated set with a friend.
* Watching the liveries folders and updating the UI live.
