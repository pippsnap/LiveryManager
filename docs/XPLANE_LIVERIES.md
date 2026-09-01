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

**More than one executable can be present.** Verified on the developer's
install at `/mnt/games/Xplane 12/X-Plane 12`, which is on a drive shared with a
Windows boot and holds *both* `X-Plane-x86_64` and `X-Plane.exe`, identical in
size (76,150,760 bytes) and both marked executable:

```bash
find "<X-Plane 12>" -maxdepth 1 -iname "*X-Plane*" -printf "%M %s %p\n"
```

So "whichever one exists" is the wrong rule for launching the sim: the choice
has to be made by platform (`actions._EXECUTABLES`), or a Linux user ends up
running the Windows binary. Note the `.exe` is the Windows *binary*, not a
launcher, so nothing on Linux can use it.

**Telling whether the sim is already running.** On Linux, comparing
`/proc/<pid>/exe` against the install root catches an X-Plane started from the
desktop as well as one started by this app. No equivalent check is done on
Windows or macOS, so there the app only knows about simulators it started
itself.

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

Note that the folder under `Aircraft/` is *not* a reliable publisher, let alone
a manufacturer — see "Who built it, and who made the add-on" below.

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

### Who built it, and who made the add-on

**X-Plane records neither.** The only strings an `.acf` carries are `_name`,
`_ICAO`, `_author`, `_descrip` and `_tailnum` — verified by dumping every
non-numeric `acf/` key from a ToLiss A321 and a Laminar Cessna 172. There is no
manufacturer field, no developer field, and no vendor id anywhere in the file.

Two separate facts have to be inferred, and they are unrelated:

| | Question | Example |
| --- | --- | --- |
| **Manufacturer** | who built the real aeroplane | Airbus, Cessna, Boeing |
| **Developer** | who made the add-on | ToLiss, FlightFactor, Laminar Research |

ToLiss makes Airbus aircraft, FlightFactor makes Boeings, and Laminar ships
twenty different manufacturers inside one folder. Treating the folder under
`Aircraft/` as "the publisher" collapses these into one wrong answer: every
top-level payware add-on (ToLiss, X-Works) falls into "Other" while twenty
unrelated aircraft pile up under "Laminar Research".

`brands.py` resolves them from the strings that do exist:

* **Manufacturer** — match a known maker against `_name`, then the folder name,
  then `_descrip`; fall back to the `_ICAO` family (`A321` → Airbus). The name
  is checked first but the folder is often the more complete of the two:
  Laminar's `_name` is `F-14 Tomcat` while the folder is
  `Grumman F-14 Tomcat`, and `ALIA 250` lives in `BETA Technologies Alia-250`.
  The ICAO fallback exists for payware named after its developer, where nothing
  else mentions the maker at all (`ToLiSs A321 Hi Def` in `ToLissA321_V1p9p1`).
* **Developer** — the publisher folder when there is one, since that is what
  the developer chose to call itself on disk; otherwise match a known
  developer against the folder and name.

Two traps worth keeping in mind:

* **`_author` is not the developer.** On a ToLiss A321 it reads `Gliding Kiwi`,
  who painted a livery. It is never consulted for this.
* **Match longest alias first.** `Robinson R22 Beta II` contains both
  "robinson" and "beta", and only one of them is the manufacturer.

Both fields are best-effort and may be empty; nothing in the scan depends on
them. In the reference install all 28 aircraft resolved, spread across 16
manufacturers and 4 developers.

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

**"Hi Def" and "Std Def" are variants of one aircraft, not two aircraft.**
ToLiss ships four `.acf` files per folder and gives each its own `_name`:

| File | `acf/_name` |
| --- | --- |
| `a319.acf` | `ToLiSs A319 Hi Def` |
| `a319_StdDef.acf` | `ToLiSs A319 Std Def` |
| `a319_XP11.acf` | `ToLiSs A319 XP11 Hi Def` |
| `a319_XP11_StdDef.acf` | `ToLiSs A319 XP11 Std Def` |

Hi Def carries higher-resolution cockpit textures and PBR panel materials; Std
Def exists to buy back framerate on weaker hardware. The difference is entirely
in the aircraft's own textures.

**The liveries are shared.** There is one `liveries/` folder per aircraft
folder, so every variant sees exactly the same paints — verified on the
reference install, where `ToLissA319_V1p12p1/liveries/` holds one set of
`objects/*.png` and no per-variant texture folders. Nothing needs to be
deduplicated or switched between: one aircraft folder is one entry, and that
entry's liveries serve all four variants.

The one thing that *is* per-variant is the aircraft-picker icon. A livery ships
one per `.acf`:

```
[CFM] Airbus House Livery (by Christoph_T)/
├── a319_icon11.png              <- belongs to a319.acf
├── a319_icon11_thumb.png
├── a319_StdDef_icon11.png       <- belongs to a319_StdDef.acf
├── a319_StdDef_icon11_thumb.png
└── objects/                     <- the actual paint, shared by all variants
```

This matters more than it looks, because **one folder can hold several
airframes**. The FlightFactor 757 ships `757-200`, `757-300`, `757-RF` and
`757-c32` `.acf` files, and each livery ships an icon for every airframe it
covers. Of the 51 multi-icon liveries in the reference install, 32 span
genuinely different airframes rather than mere variants. Taking whichever name
sorts first shows a 757-200 for the 757-RF, a G1000 for the plain Cessna 172
and a mariner for the plain R22.

`_find_preview` therefore prefers an icon whose **airframe** matches the
primary `.acf`. The `_xp11` / `_xp12` / `_StdDef` / `_lo` qualifiers are
stripped before comparing, because they are the same aeroplane — and because
matching them strictly is actively worse: FlightFactor burn an "X-Plane 12 /
FlightFactor" watermark into their `_xp12` icons while the `_xp11` renders of
the same paint are clean. When a livery ships no icon for the aircraft's own
airframe, the sorted fallback still applies, which is right: it shows the paint
that is actually there.

Because the variant suffix describes a rendering option rather than an
aeroplane, the UI strips it for display: showing "A319 Hi Def" in a list of
folders implies a "A319 Std Def" entry that does not, and cannot, exist.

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
