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
