"""Watching a downloads folder.

The tests drive ``poll()`` directly rather than the background thread, so they
are deterministic and take no time. What matters most here is what the watcher
*refuses* to look at: the folder it watches is a personal one, full of things
that are none of this app's business.
"""

from __future__ import annotations

import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from liverymanager.watcher import DownloadWatcher

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 400


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.seen: list[Path] = []
        # since=0 so files created in the test are always candidates; settling
        # is what the tests exercise, not the clock.
        self.watcher = DownloadWatcher(self.folder, self.seen.append, since=0)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name: str, data: bytes = b"PK\x03\x04payload") -> Path:
        path = self.folder / name
        path.write_bytes(data)
        return path

    def _settle(self):
        """Two polls with the settle time elapsed between them."""
        self.watcher.poll()
        for record in self.watcher._pending.values():
            record.last_change -= 10
        return self.watcher.poll()

    def test_an_archive_is_handed_over_once_it_settles(self):
        self._write("Swiss A330.zip")
        self.assertEqual(self._settle(), [self.folder / "Swiss A330.zip"])
        self.assertEqual([p.name for p in self.seen], ["Swiss A330.zip"])

    def test_nothing_is_handed_over_on_the_first_sighting(self):
        """A file still being written must not be opened."""
        self._write("Swiss A330.zip")
        self.assertEqual(self.watcher.poll(), [])
        self.assertEqual(self.seen, [])

    def test_a_growing_file_is_left_alone(self):
        path = self._write("big.zip", b"x" * 10)
        self.watcher.poll()
        for record in self.watcher._pending.values():
            record.last_change -= 10
        path.write_bytes(b"x" * 20)  # still downloading
        self.assertEqual(self.watcher.poll(), [])

    def test_the_same_archive_is_not_handed_over_twice(self):
        self._write("Swiss A330.zip")
        self._settle()
        self.assertEqual(self._settle(), [])
        self.assertEqual(len(self.seen), 1)

    def test_non_archives_are_ignored(self):
        """The folder is full of personal files; they are never touched."""
        for name in ("tax-return-2025.pdf", "photo.jpg", "notes.txt", "sheet.xlsx", "video.mp4"):
            self._write(name)
        self.assertEqual(self._settle(), [])
        self.assertEqual(self.seen, [])

    def test_part_downloaded_files_are_ignored(self):
        for name in ("a.zip.crdownload", "b.zip.part", "c.zip.partial", "d.zip.download"):
            self._write(name)
        self.assertEqual(self._settle(), [])

    def test_files_older_than_the_start_time_are_ignored(self):
        """Starting the app must not sweep up what was already in there."""
        old = self._write("downloaded-last-year.zip")
        import os

        os.utime(old, (time.time() - 86400, time.time() - 86400))
        watcher = DownloadWatcher(self.folder, self.seen.append)  # since = now
        watcher.poll()
        for record in watcher._pending.values():
            record.last_change -= 10
        self.assertEqual(watcher.poll(), [])

    def test_an_empty_file_is_not_handed_over(self):
        self._write("empty.zip", b"")
        self.assertEqual(self._settle(), [])

    def test_a_failing_callback_does_not_stop_the_watcher(self):
        def explode(path):
            raise RuntimeError("bad archive")

        watcher = DownloadWatcher(self.folder, explode, since=0)
        self._write("broken.zip")
        watcher.poll()
        for record in watcher._pending.values():
            record.last_change -= 10
        watcher.poll()
        self.assertTrue(watcher.errors)
        # And it keeps going for the next one.
        self._write("good.zip")
        watcher.poll()

    def test_a_missing_folder_is_reported_not_raised(self):
        watcher = DownloadWatcher(self.folder / "nope", self.seen.append, since=0)
        self.assertEqual(watcher.poll(), [])
        self.assertTrue(watcher.errors)


class WatcherLibraryTests(unittest.TestCase):
    """The library end: a download becomes a staged, matched pack."""

    def setUp(self):
        from .support import InstallTestCase

        self.case = InstallTestCase("run")
        self.case.setUp()
        self.lib = self.case.library()
        self.downloads = Path(self.case._tmp.name) / "Downloads"
        self.downloads.mkdir()
        self.lib.config.downloads_dir = str(self.downloads)
        # Most tests here are about what lands in staging, so they hold the
        # install back; the default is asserted on its own below.
        self.lib.config.auto_install = False

    def tearDown(self):
        self.case.tearDown()

    def _pack(self, name: str) -> Path:
        path = self.downloads / name
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("Swiss HB-IJA/paint.png", PNG)
        return path

    def test_a_downloaded_pack_is_staged_and_matched(self):
        self.lib._on_downloaded(self._pack("ToLiss A321 Swiss.zip"))
        staged = self.lib.list_staged()
        self.assertEqual(len(staged), 1)
        self.assertIn("A321", staged[0].matches[0]["aircraft_name"])
        self.assertEqual(len(self.lib.take_watch_events()), 1)

    def test_the_aircraft_you_were_browsing_wins_over_the_file_name(self):
        """A pack named after a registration says nothing; the intent does."""
        cessna = next(ac for ac in self.lib.get().aircraft if "Skyhawk" in ac.name)
        self.lib.set_intent(cessna.id)
        self.lib._on_downloaded(self._pack("HB-JHA.zip"))
        self.assertEqual(self.lib.list_staged()[0].matches[0]["aircraft_id"], cessna.id)

    def test_auto_install_is_on_by_default(self):
        """A download the app is sure about should not need a click."""
        fresh = self.case.library()
        fresh.config.downloads_dir = str(self.downloads)
        self.assertTrue(fresh.config.auto_install)
        fresh._on_downloaded(self._pack("ToLiss A321 Swiss.zip"))
        self.assertIsNotNone(fresh.take_watch_events()[0]["installed"])
        self.assertIn("Swiss HB-IJA", [lv.name for lv in fresh.get().liveries])

    def test_an_icon_naming_an_acf_you_own_is_enough_to_install(self):
        """The ITA case: the pack name says nothing, the icon says everything."""
        fresh = self.case.library()
        fresh.config.downloads_dir = str(self.downloads)
        path = self.downloads / "ITA (EI-HJN).zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("ITA (EI-HJN)/a321_icon11.png", PNG)
            zf.writestr("ITA (EI-HJN)/a321_StdDef_icon11.png", PNG)
            zf.writestr("ITA (EI-HJN)/fuselage.png", PNG)
            zf.writestr("ITA_preview.jpg", PNG)
        fresh._on_downloaded(path)
        self.assertIsNotNone(fresh.take_watch_events()[0]["installed"])
        self.assertIn("ITA (EI-HJN)", [lv.name for lv in fresh.get().liveries])

    def test_a_pack_covering_two_airframes_waits_for_a_human(self):
        """Icons for an A319 and an A321 make the target ambiguous again."""
        fresh = self.case.library()
        fresh.config.downloads_dir = str(self.downloads)
        path = self.downloads / "multi.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("Some Livery/a321_icon11.png", PNG)
            zf.writestr("Some Livery/Cessna_172SP_icon11.png", PNG)
            zf.writestr("Some Livery/fuselage.png", PNG)
        fresh._on_downloaded(path)
        self.assertIsNone(fresh.take_watch_events()[0]["installed"])

    def test_auto_install_puts_a_certain_match_straight_in(self):
        self.lib.config.auto_install = True
        self.lib._on_downloaded(self._pack("ToLiss A321 Swiss.zip"))
        events = self.lib.take_watch_events()
        self.assertIsNotNone(events[0]["installed"])
        self.assertIn("Swiss HB-IJA", [lv.name for lv in self.lib.get().liveries])

    def test_auto_install_holds_back_when_the_aircraft_is_unclear(self):
        self.lib.config.auto_install = True
        self.lib._on_downloaded(self._pack("mystery-paint.zip"))
        events = self.lib.take_watch_events()
        self.assertIsNone(events[0]["installed"], "an unmatched pack must wait for a human")

    def test_staged_packs_survive_a_restart(self):
        """A restart must not orphan 150 MB of unpacked livery in the cache."""
        self.lib._on_downloaded(self._pack("ToLiss A321 Swiss.zip"))
        folder = self.lib.list_staged()[0].folder

        restarted = self.case.library()
        self.assertEqual(restarted.list_staged(), [], "a fresh instance starts empty")
        self.assertEqual(restarted.adopt_staged(), 1)

        adopted = restarted.list_staged()[0]
        self.assertEqual(adopted.folder, folder)
        self.assertEqual([c.name for c in adopted.candidates], ["Swiss HB-IJA"])
        self.assertIn("A321", adopted.matches[0]["aircraft_name"])

    def test_adopting_twice_does_not_duplicate(self):
        self.lib._on_downloaded(self._pack("ToLiss A321 Swiss.zip"))
        restarted = self.case.library()
        restarted.adopt_staged()
        restarted.adopt_staged()
        self.assertEqual(len(restarted.list_staged()), 1)

    def test_an_adopted_pack_can_still_be_installed(self):
        self.lib._on_downloaded(self._pack("ToLiss A321 Swiss.zip"))
        restarted = self.case.library()
        restarted.adopt_staged()
        staged = restarted.list_staged()[0]
        result = restarted.install_staged(staged.id, staged.matches[0]["aircraft_id"])
        self.assertTrue(result.ok)
        self.assertIn("Swiss HB-IJA", [lv.name for lv in restarted.get().liveries])

    def test_a_broken_archive_is_reported_and_not_staged(self):
        path = self.downloads / "evil.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("../escape.png", PNG)
        self.lib._on_downloaded(path)
        events = self.lib.take_watch_events()
        self.assertIn("error", events[0])
        self.assertEqual(self.lib.list_staged(), [])


if __name__ == "__main__":
    unittest.main()
