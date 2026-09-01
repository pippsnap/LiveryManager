"""Installing a staged pack into the X-Plane folder.

The write itself is one ``_move``; everything here is about what has to be
true before it happens.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from liverymanager import actions
from liverymanager.actions import ActionError
from liverymanager.staging import rank_aircraft

from .support import InstallTestCase

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 400


def write_zip(path: Path, entries: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


class InstallFromDirTests(InstallTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.lib = self.library()
        self.aircraft = next(ac for ac in self.lib.get().aircraft if "A321" in ac.name)
        self.source = Path(self._tmp.name) / "staged" / "Swiss HB-JHA"
        self.source.mkdir(parents=True)
        (self.source / "paint.png").write_bytes(PNG)

    def test_installs_into_the_liveries_folder(self):
        result = actions.install_from_dir(self.source, self.aircraft, "Swiss HB-JHA", self.root)
        self.assertTrue(result.ok)
        installed = self.aircraft.path / "liveries" / "Swiss HB-JHA"
        self.assertTrue((installed / "paint.png").is_file())
        self.assertFalse(self.source.exists(), "the folder should move, not copy")

    def test_installs_disabled_when_asked(self):
        actions.install_from_dir(self.source, self.aircraft, "Swiss", self.root, enabled=False)
        self.assertTrue((self.aircraft.path / "liveries_disabled" / "Swiss").is_dir())
        self.assertFalse((self.aircraft.path / "liveries" / "Swiss").exists())

    def test_refuses_to_overwrite_an_existing_livery(self):
        existing = next(lv for lv in self.aircraft.liveries if lv.enabled)
        with self.assertRaises(ActionError) as ctx:
            actions.install_from_dir(self.source, self.aircraft, existing.name, self.root)
        self.assertIn("already exists", str(ctx.exception))
        self.assertTrue(self.source.exists(), "a refusal must leave staging alone")

    def test_refuses_a_name_that_collides_with_a_disabled_livery(self):
        """Otherwise the same paint ends up installed twice under one aircraft."""
        actions.install_from_dir(self.source, self.aircraft, "Swiss", self.root, enabled=False)
        again = Path(self._tmp.name) / "staged2" / "Swiss"
        again.mkdir(parents=True)
        (again / "paint.png").write_bytes(PNG)
        with self.assertRaises(ActionError):
            actions.install_from_dir(again, self.aircraft, "Swiss", self.root)

    def test_refuses_a_name_that_escapes_the_aircraft(self):
        for bad in ("../../evil", "/etc/evil", "with/slash"):
            with self.assertRaises(ActionError):
                actions.install_from_dir(self.source, self.aircraft, bad, self.root)

    def test_refuses_an_aircraft_outside_the_install(self):
        outsider = self.aircraft
        outsider.path = Path(self._tmp.name) / "elsewhere"
        outsider.path.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(ActionError) as ctx:
            actions.install_from_dir(self.source, outsider, "Swiss", self.root)
        self.assertIn("outside", str(ctx.exception))


class StagingPipelineTests(InstallTestCase):
    """Archive on disk to installed livery, the whole way through."""

    def setUp(self) -> None:
        super().setUp()
        self.lib = self.library()
        self.tmp = Path(self._tmp.name)

    def test_stage_then_install(self):
        pack = write_zip(self.tmp / "ToLiss A321 Swiss livery.zip", {"Swiss HB-IJA/paint.png": PNG})
        staged = self.lib.stage_file(pack)

        self.assertEqual([c.name for c in staged.candidates], ["Swiss HB-IJA"])
        self.assertTrue(staged.matches, "the A321 in the fixture should be matched")
        self.assertIn("A321", staged.matches[0]["aircraft_name"])

        result = self.lib.install_staged(staged.id, staged.matches[0]["aircraft_id"])
        self.assertTrue(result.ok)
        names = [lv.name for lv in self.lib.get().liveries]
        self.assertIn("Swiss HB-IJA", names)

    def test_staging_is_cleared_after_the_last_livery_is_installed(self):
        pack = write_zip(self.tmp / "a321 pack.zip", {"One/paint.png": PNG})
        staged = self.lib.stage_file(pack)
        self.lib.install_staged(staged.id, staged.matches[0]["aircraft_id"])
        self.assertFalse(staged.folder.exists())
        self.assertEqual(self.lib.list_staged(), [])

    def test_a_multi_livery_pack_installs_one_at_a_time(self):
        pack = write_zip(
            self.tmp / "a321 collection.zip",
            {"Swiss/paint.png": PNG, "Edelweiss/paint.png": PNG},
        )
        staged = self.lib.stage_file(pack)
        aircraft_id = staged.matches[0]["aircraft_id"]

        self.lib.install_staged(staged.id, aircraft_id, candidate_name="Swiss")
        self.assertEqual([c.name for c in staged.candidates], ["Edelweiss"])
        self.assertTrue(staged.folder.exists(), "the rest of the pack must survive")

        self.lib.install_staged(staged.id, aircraft_id, candidate_name="Edelweiss")
        names = [lv.name for lv in self.lib.get().liveries]
        self.assertIn("Swiss", names)
        self.assertIn("Edelweiss", names)

    def test_discarding_removes_the_unpacked_files(self):
        pack = write_zip(self.tmp / "a321 pack.zip", {"One/paint.png": PNG})
        staged = self.lib.stage_file(pack)
        folder = staged.folder
        self.lib.discard_staged(staged.id)
        self.assertFalse(folder.exists())

    def test_a_bad_archive_leaves_nothing_behind(self):
        pack = write_zip(self.tmp / "evil.zip", {"../escape.png": PNG})
        with self.assertRaises(Exception):
            self.lib.stage_file(pack)
        self.assertEqual(self.lib.list_staged(), [])
        self.assertFalse((self.tmp / "escape.png").exists())


class AircraftMatchingTests(InstallTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.library_data = self.library().get()

    def _best(self, text: str):
        ranked = rank_aircraft(text, self.library_data)
        return ranked[0]["aircraft_name"] if ranked else None

    def test_matches_on_the_aircraft_type(self):
        self.assertIn("A321", self._best("Lufthansa livery for ToLiss A321"))

    def test_matches_on_the_developer(self):
        self.assertIn("A321", self._best("ToLiss repaint pack v2"))

    def test_matches_the_cessna(self):
        """The fixture's .acf calls it "Cessna Skyhawk"; only the folder says 172."""
        self.assertIn("Skyhawk", self._best("Cessna 172 blue paint"))

    def test_unrelated_pack_matches_nothing(self):
        self.assertIsNone(self._best("Boeing 777 Freighter livery"))

    def test_generic_words_alone_do_not_match(self):
        self.assertIsNone(self._best("livery pack for xp12 v2 final"))
