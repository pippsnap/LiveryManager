"""Command line interface.

Mirrors everything the web UI can do, so the library is usable over SSH or
from a script. ``liverymanager`` with no arguments starts the web UI, which is
the normal way to use the app.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__
from .actions import ActionError
from .archive import ArchiveError
from .catalogue import SOURCES
from .download import DownloadError
from .library import LiveryLibrary
from .staging import StagingError
from .models import Library, Livery, human_size

_COLOR = sys.stdout.isatty()


def _c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def bold(t: str) -> str:
    return _c(t, "1")


def dim(t: str) -> str:
    return _c(t, "2")


def green(t: str) -> str:
    return _c(t, "32")


def yellow(t: str) -> str:
    return _c(t, "33")


def red(t: str) -> str:
    return _c(t, "31")


def cyan(t: str) -> str:
    return _c(t, "36")


# --- helpers -----------------------------------------------------------------


def _require_setup(lib: LiveryLibrary) -> None:
    if not lib.configured:
        raise ActionError("No X-Plane folder configured yet. Run: liverymanager setup")


def _match_liveries(library: Library, query: str) -> list[Livery]:
    lowered = query.lower()
    exact = [lv for lv in library.liveries if lv.id == query or lv.name.lower() == lowered]
    if exact:
        return exact
    return [lv for lv in library.liveries if lowered in lv.name.lower()]


def _resolve_one(lib: LiveryLibrary, query: str) -> Livery:
    matches = _match_liveries(lib.get(), query)
    if not matches:
        raise ActionError(f"No livery matches '{query}'.")
    if len(matches) > 1:
        listing = "\n".join(f"  {m.id}  {m.name}  {dim('(' + m.aircraft_name + ')')}" for m in matches[:12])
        more = f"\n  ... and {len(matches) - 12} more" if len(matches) > 12 else ""
        raise ActionError(f"'{query}' matches {len(matches)} liveries:\n{listing}{more}\n\nUse the id instead.")
    return matches[0]


def _print_validation(validation) -> None:
    header = green("VALID") if validation.ok else red("NOT AN X-PLANE FOLDER")
    print(f"{bold(str(validation.path))}  [{header}]")
    for check in validation.checks:
        mark = green("OK  ") if check.ok else (red("FAIL") if check.required else yellow("WARN"))
        print(f"  [{mark}] {check.name:<20} {dim(check.detail)}")


# --- commands ----------------------------------------------------------------


def cmd_setup(args, lib: LiveryLibrary) -> int:
    if args.path:
        validation = lib.validate(args.path)
        _print_validation(validation)
        if not validation.ok:
            return 1
        lib.set_xplane_path(args.path)
        print(green(f"\nSaved. X-Plane folder is now {validation.path}"))
        return cmd_status(args, lib)

    print(bold("Looking for X-Plane 12 installations...\n"))
    found = lib.detect()
    if not found:
        print(yellow("No installation found automatically."))
        print("Point LiveryManager at your X-Plane folder with:\n")
        print("  liverymanager setup '/path/to/X-Plane 12'")
        return 1

    for validation in found:
        _print_validation(validation)
        print()

    chosen = found[0]
    lib.set_xplane_path(str(chosen.path))
    print(green(f"Saved. X-Plane folder is now {chosen.path}"))
    if len(found) > 1:
        print(dim("Another install was found too; switch with: liverymanager setup <path>"))
    return cmd_status(args, lib)


def cmd_status(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    library = lib.get(refresh=True)
    stats = library.stats()
    print()
    print(bold("X-Plane"), library.xplane_path)
    if library.version:
        print(bold("Version"), library.version)
    print(bold("Aircraft"), f"{stats['aircraft']} ({stats['aircraft_with_liveries']} with liveries)")
    print(bold("Liveries"), f"{stats['liveries']} ({stats['enabled']} enabled, {stats['disabled']} disabled)")
    print(bold("On disk "), stats["size_human"])
    if stats["issues"]:
        print(yellow(f"Issues   {stats['issues']} - see: liverymanager doctor"))
    print(dim(f"Scanned in {library.scan_seconds}s"))
    return 0


def cmd_aircraft(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    library = lib.get()
    print()
    print(bold(f"{'AIRCRAFT':<38} {'ICAO':<6} {'LIVERIES':>9} {'SIZE':>9}  PUBLISHER"))
    for aircraft in library.aircraft:
        if args.with_liveries and not aircraft.liveries:
            continue
        counts = f"{aircraft.enabled_count}"
        if aircraft.disabled_count:
            counts += f"+{aircraft.disabled_count}"
        print(
            f"{aircraft.name[:37]:<38} {(aircraft.icao or '-'):<6} {counts:>9} "
            f"{human_size(aircraft.size_bytes):>9}  {dim(aircraft.developer or aircraft.publisher or 'Aircraft/')}"
        )
    return 0


def cmd_liveries(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    library = lib.get()
    rows = library.liveries
    if args.aircraft:
        needle = args.aircraft.lower()
        rows = [lv for lv in rows if needle in lv.aircraft_name.lower()]
    if args.search:
        needle = args.search.lower()
        rows = [lv for lv in rows if needle in lv.name.lower()]
    if args.disabled:
        rows = [lv for lv in rows if not lv.enabled]
    if args.issues:
        rows = [lv for lv in rows if lv.issues]

    if not rows:
        print(yellow("No liveries match those filters."))
        return 0

    print()
    print(bold(f"{'ID':<13} {'':1} {'LIVERY':<42} {'SIZE':>8}  AIRCRAFT"))
    for livery in sorted(rows, key=lambda lv: (lv.aircraft_name.lower(), lv.name.lower())):
        mark = green("*") if livery.enabled else dim("-")
        name = livery.name[:41]
        line = f"{dim(livery.id):<13} {mark} {name:<42} {human_size(livery.size_bytes):>8}  {dim(livery.aircraft_name)}"
        print(line)
        for issue in livery.issues:
            print(f"              {yellow('! ' + issue)}")
    print(dim(f"\n{len(rows)} liveries  ({sum(1 for r in rows if not r.enabled)} disabled)"))
    return 0


def cmd_info(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    livery = _resolve_one(lib, args.query)
    print()
    print(bold(livery.name))
    print(f"  {'Aircraft':<12} {livery.aircraft_name}")
    print(f"  {'Status':<12} {'enabled' if livery.enabled else 'disabled'}")
    print(f"  {'Size':<12} {human_size(livery.size_bytes)} in {livery.file_count} files ({livery.texture_count} textures)")
    print(f"  {'Modified':<12} {time.strftime('%Y-%m-%d %H:%M', time.localtime(livery.modified))}")
    if livery.author:
        print(f"  {'Author':<12} {livery.author}")
    if livery.tags:
        print(f"  {'Tags':<12} {', '.join(livery.tags)}")
    if livery.notes:
        print(f"  {'Docs':<12} {', '.join(livery.notes)}")
    print(f"  {'Preview':<12} {livery.preview.name if livery.preview else dim('none')}")
    print(f"  {'Path':<12} {livery.path}")
    for issue in livery.issues:
        print(f"  {yellow('Issue')}        {issue}")
    return 0


def cmd_toggle(args, lib: LiveryLibrary, enabled: bool) -> int:
    _require_setup(lib)
    livery = _resolve_one(lib, args.query)
    result = lib.set_enabled(livery.id, enabled)
    print(green(result.message) if result.ok else red(result.message))
    return 0 if result.ok else 1


def cmd_rename(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    livery = _resolve_one(lib, args.query)
    result = lib.rename(livery.id, args.new_name)
    print(green(result.message))
    return 0


def cmd_delete(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    livery = _resolve_one(lib, args.query)
    if not args.yes:
        prompt = f"Move '{livery.name}' ({human_size(livery.size_bytes)}) to the LiveryManager trash? [y/N] "
        if input(prompt).strip().lower() not in {"y", "yes"}:
            print("Cancelled.")
            return 1
    result = lib.delete(livery.id)
    print(green(result.message))
    print(dim("Restore it with: liverymanager trash --restore <id>"))
    return 0


def cmd_launch(args, lib: LiveryLibrary) -> int:
    """Start the simulator."""
    _require_setup(lib)
    status = lib.xplane_status()
    if not status["available"]:
        print(red("No X-Plane executable found in the configured folder."), file=sys.stderr)
        return 1
    result = lib.launch_xplane()
    print(green(result.message))
    return 0


def cmd_browse(args, lib: LiveryLibrary) -> int:
    """Show what is available to download, newest first."""
    _require_setup(lib)
    catalogue = lib.catalogue

    if args.refresh or not catalogue.listings:
        print(bold(f"Refreshing from {', '.join(s.label for s in SOURCES)}..."))
        added = lib.refresh_catalogue(
            full=args.full,
            limit=args.pages * 17,
            progress=lambda page, count: print(dim(f"  page {page}: {count} listings"), end="\r", flush=True),
        )
        print(green(f"  {len(added)} new listing(s); {len(catalogue.listings)} indexed in total."))

    new_ids = {lst.id for lst in catalogue.new_listings()}
    rows = lib.browse(query=args.query or "", owned_only=not args.all, limit=args.limit)
    if not rows:
        where = "your aircraft" if not args.all else "the catalogue"
        print(yellow(f"Nothing in {where} matches that. Try --all, or --refresh --full."))
        return 0

    print()
    for listing in rows:
        flag = green(" NEW") if listing.id in new_ids else "   "
        fits = listing.matches[0]["aircraft_name"] if listing.matches else dim("no aircraft matched")
        print(f"{flag} {bold(listing.title[:66])}")
        print(f"     {cyan(listing.aircraft_tag or '-'):<34} {dim('->')} {fits}")
        print(f"     {listing.size_human:>9}  {dim(listing.author)}  {dim(listing.url)}")
    print(dim(f"\n{len(rows)} listing(s). Install one with: liverymanager install <url>"))
    catalogue.mark_seen()
    return 0


def _progress(written: int, total: int | None) -> None:
    if not _COLOR:
        return
    if total:
        share = written / total
        bar = "#" * int(share * 30)
        print(f"\r  [{bar:<30}] {share:6.1%} of {human_size(total)}", end="", flush=True)
    else:
        print(f"\r  {human_size(written)} downloaded", end="", flush=True)


def cmd_install(args, lib: LiveryLibrary) -> int:
    """Download or open an archive, then put the liveries in it where they go."""
    _require_setup(lib)
    source = args.source
    is_url = source.startswith("http://") or source.startswith("https://")

    print(bold(f"Fetching {source}") if is_url else bold(f"Opening {source}"))
    staged = lib.stage_url(source, progress=_progress) if is_url else lib.stage_file(Path(source))
    if is_url and _COLOR:
        print()
    for note in staged.notes:
        print(dim(f"  {note}"))

    aircraft_id = args.aircraft
    if aircraft_id is None:
        if not staged.matches:
            lib.discard_staged(staged.id)
            print(red("Could not tell which of your aircraft this is for."), file=sys.stderr)
            print(dim("Re-run with --aircraft <id>; 'liverymanager aircraft' lists them."), file=sys.stderr)
            return 1
        best = staged.matches[0]
        aircraft_id = best["aircraft_id"]
        print(f"  Aircraft: {bold(best['aircraft_name'])} {dim('(matched ' + ', '.join(best['matched']) + ')')}")
        if not args.yes and input("  Install there? [Y/n] ").strip().lower() in {"n", "no"}:
            lib.discard_staged(staged.id)
            print("Cancelled.")
            return 1

    installed = 0
    for candidate in list(staged.candidates):
        result = lib.install_staged(staged.id, aircraft_id, candidate_name=candidate.name)
        print(green(f"  {result.message}") + dim(f"  {human_size(candidate.size_bytes)}, {candidate.texture_count} textures"))
        installed += 1
    print(green(f"Installed {installed} livery/liveries."))
    return 0


def cmd_trash(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    if args.restore:
        print(green(lib.restore(args.restore).message))
        return 0
    if args.purge:
        if not args.yes and input("Permanently delete everything in the trash? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Cancelled.")
            return 1
        print(green(lib.purge().message))
        return 0

    entries = lib.trash()
    if not entries:
        print("The trash is empty.")
        return 0
    print()
    print(bold(f"{'ID':<24} {'LIVERY':<40} {'SIZE':>8}  DELETED"))
    for entry in entries:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.get("deleted_at", 0)))
        print(
            f"{dim(entry['id']):<24} {entry['name'][:39]:<40} "
            f"{human_size(entry.get('size_bytes', 0)):>8}  {dim(stamp)}"
        )
    print(dim("\nRestore with: liverymanager trash --restore <id>"))
    return 0


def cmd_doctor(args, lib: LiveryLibrary) -> int:
    _require_setup(lib)
    library = lib.get(refresh=True)
    problems = 0

    print()
    print(bold("Installation"))
    _print_validation(lib.validate(str(library.xplane_path)))

    print()
    print(bold("Liveries"))
    for livery in library.liveries:
        for issue in livery.issues:
            problems += 1
            print(f"  {yellow('!')} {livery.aircraft_name} / {livery.name}")
            print(f"    {dim(issue)}")

    aircraft_issues = [(ac, i) for ac in library.aircraft for i in ac.issues]
    if aircraft_issues:
        print()
        print(bold("Aircraft"))
        for aircraft, issue in aircraft_issues:
            print(f"  {dim('-')} {aircraft.name}: {dim(issue)}")

    print()
    if problems:
        print(yellow(f"{problems} livery problem(s) found."))
    else:
        print(green("No livery problems found."))
    return 0


def cmd_web(args, lib: LiveryLibrary) -> int:
    from .web.server import serve

    return serve(lib, port=args.port, open_browser=not args.no_browser, host=args.host)


# --- parser ------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="liverymanager",
        description="Browse and manage X-Plane 12 aircraft liveries.",
        epilog="Run without a command to open the web interface.",
    )
    parser.add_argument("--version", action="version", version=f"LiveryManager {__version__}")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("setup", help="find or set your X-Plane 12 folder")
    p.add_argument("path", nargs="?", help="path to the X-Plane 12 folder (auto-detect if omitted)")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("status", help="show the configured install and library totals")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("aircraft", help="list aircraft")
    p.add_argument("--with-liveries", action="store_true", help="only aircraft that have liveries")
    p.set_defaults(func=cmd_aircraft)

    p = sub.add_parser("liveries", aliases=["ls"], help="list liveries")
    p.add_argument("--aircraft", help="filter by aircraft name")
    p.add_argument("--search", help="filter by livery name")
    p.add_argument("--disabled", action="store_true", help="only disabled liveries")
    p.add_argument("--issues", action="store_true", help="only liveries with problems")
    p.set_defaults(func=cmd_liveries)

    p = sub.add_parser("info", help="show everything about one livery")
    p.add_argument("query", help="livery id or part of its name")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("enable", help="make a livery visible to X-Plane")
    p.add_argument("query")
    p.set_defaults(func=lambda a, l: cmd_toggle(a, l, True))

    p = sub.add_parser("disable", help="hide a livery from X-Plane without deleting it")
    p.add_argument("query")
    p.set_defaults(func=lambda a, l: cmd_toggle(a, l, False))

    p = sub.add_parser("rename", help="rename a livery folder")
    p.add_argument("query")
    p.add_argument("new_name")
    p.set_defaults(func=cmd_rename)

    p = sub.add_parser("delete", help="move a livery to the LiveryManager trash")
    p.add_argument("query")
    p.add_argument("-y", "--yes", action="store_true", help="skip the confirmation")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("launch", aliases=["fly"], help="start X-Plane")
    p.set_defaults(func=cmd_launch)

    p = sub.add_parser("browse", aliases=["find"], help="find liveries to download")
    p.add_argument("query", nargs="?", help="filter by airline, aircraft or painter")
    p.add_argument("--refresh", action="store_true", help="check the sources for new listings first")
    p.add_argument("--full", action="store_true", help="re-index everything, not just what is new")
    p.add_argument("--pages", type=int, default=3, help="how many pages to pull when refreshing")
    p.add_argument("--all", action="store_true", help="include aircraft you do not own")
    p.add_argument("--limit", type=int, default=40, help="how many listings to show")
    p.set_defaults(func=cmd_browse)

    p = sub.add_parser("install", help="install a livery from a URL or a downloaded archive")
    p.add_argument("source", help="a direct download link, or a path to a .zip/.rar/.7z")
    p.add_argument("--aircraft", help="aircraft id to install into (default: best match)")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask to confirm the aircraft")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("trash", help="list, restore or purge deleted liveries")
    p.add_argument("--restore", metavar="ID", help="restore one deleted livery")
    p.add_argument("--purge", action="store_true", help="permanently delete everything in the trash")
    p.add_argument("-y", "--yes", action="store_true")
    p.set_defaults(func=cmd_trash)

    p = sub.add_parser("doctor", help="report problems with the install and liveries")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("web", aliases=["gui"], help="open the web interface (default)")
    p.add_argument("--port", type=int, default=None, help="port to listen on")
    p.add_argument("--host", default="127.0.0.1", help="address to bind (default: localhost only)")
    p.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    p.set_defaults(func=cmd_web)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        args = parser.parse_args([*(argv or []), "web"])

    lib = LiveryLibrary()
    try:
        return args.func(args, lib)
    except (ActionError, ArchiveError, DownloadError, StagingError) as exc:
        print(red(str(exc)), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
