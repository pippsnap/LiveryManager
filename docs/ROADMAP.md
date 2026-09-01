# Roadmap

## Done — v0.1, managing what you already have

Setup with auto-detection and validation, full-library scan with previews and
sizes, enable/disable/rename/delete with an undoable trash, problem detection,
search and filters, a matching CLI, and a test suite.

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
* **Install from a zip or a folder.** Drag a downloaded pack in, pick the
  aircraft, and have it unpacked into the right place — including detecting the
  common "zip contains one extra folder level" case that silently breaks a
  paint. This is the single most useful missing feature and needs no network
  access at all.
* **Backup and restore a livery set.** Export the enabled/disabled state (and
  optionally the folders) so a reinstall or a new machine can be brought back
  to the same configuration.
* **Notes and favourites** per livery, stored in LiveryManager's own config so
  nothing is written into the aircraft folder.

## Later — the downloader

The goal is: find a paint for an aircraft you own and install it correctly,
without leaving the app.

**Design sketch.** Introduce a `sources` package where each source implements a
small interface — `search(aircraft) -> [Listing]`, `fetch(listing) -> archive`
— and keep everything else source-agnostic. The install half is the same code
path as "install from a zip" above, so build that first: it is the risky part
(unpacking into someone's aircraft folder) and it is testable offline.

**Things to get right before writing any of it:**

* **Matching a listing to an aircraft you own** is the hard problem, not
  downloading. Aircraft have no stable identifier — `acf/_ICAO` plus the
  author and folder name is the best signal available, and it is fuzzy. Expect
  to ask the user to confirm the target aircraft.
* **Respect the sources.** Most X-Plane livery sites (x-plane.org above all)
  are community-run, ad-supported, and their terms do not anticipate a scraper.
  Check each site's terms and `robots.txt`, identify the client honestly in the
  User-Agent, cache aggressively, and rate-limit. Prefer any official API or
  feed over scraping HTML. If a site does not want automated access, respect
  that and support pasting a download link instead.
* **Never trust an archive.** Refuse absolute paths and `..` entries, cap the
  uncompressed size and the file count, and unpack to a temporary folder that
  is validated before anything moves into the aircraft folder.
* **Verify before installing.** A downloaded pack should be checked for the
  same problems the scanner already reports — no textures, an extra nesting
  level, junk files — and offer to fix them rather than dumping it in.
* **Make it undoable.** An installed livery should be removable in one click,
  which the existing trash already handles.

## Ideas that need more thought

* Reading X-Plane's own logs to show which liveries you actually fly.
* Comparing two liveries' textures side by side.
* A "livery pack" format for sharing a curated set with a friend.
* Watching the liveries folders and updating the UI live.
