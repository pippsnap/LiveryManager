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
from liverymanager.staging import rank_aircraft, safe_filename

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

    def test_a_manufacturer_name_alone_does_not_match(self):
        """"China Airlines Boeing 787-9" must not match a 737 on "Boeing"."""
        self.assertIsNone(self._best("China Airlines Boeing 787-9 Magknight"))

    def test_an_airline_name_alone_does_not_match(self):
        self.assertIsNone(self._best("Air France cargo international"))


class MatcherRegressionTests(InstallTestCase):
    """Cases from real livery packs that the matcher once got wrong."""

    def setUp(self) -> None:
        super().setUp()
        self.library_data = self.library().get()

    def _best(self, text: str):
        ranked = rank_aircraft(text, self.library_data)
        return ranked[0]["aircraft_name"] if ranked else None

    def test_a_short_number_is_not_a_type(self):
        """"787-10" yields "10"; that must not match an ASK 21 or an RV-10."""
        self.assertIsNone(self._best("China Airlines Boeing 787-9 & 787-10 Magknight"))

    def test_a_different_type_from_the_same_developer_does_not_match(self):
        """The fixture has a ToLiss A321; an A320neo pack is not for it."""
        self.assertIsNone(self._best("Dart Airlines Livery for the ToLiss A320NEO"))

    def test_the_matching_type_from_that_developer_still_matches(self):
        self.assertIn("A321", self._best("Dart Airlines Livery for the ToLiss A321"))

    def test_the_icon_file_names_the_airframe(self):
        """"ITA (EI-HJN)" names no aeroplane; A330-900_icon11.png does."""
        from liverymanager.staging import icon_hints

        pack = Path(self._tmp.name) / "pack"
        (pack / "ITA (EI-HJN)").mkdir(parents=True)
        for name in ("A330-900_icon11.png", "A330-900_StdDef_icon11.png",
                     "A330-900_XP11_icon11_thumb.png"):
            (pack / "ITA (EI-HJN)" / name).write_bytes(b"x")
        self.assertEqual(icon_hints(pack), "a330-900")

    def test_the_acf_stem_beats_a_similar_aircraft(self):
        """The real miss: an A330-900 pack matching a Laminar A330-300.

        The fixture's A321 add-on ships "a321.acf"; a pack whose icon names
        "a321" must land there rather than on a same-family neighbour.
        """
        ranked = rank_aircraft("ITA EI-HJN a321", self.library_data)
        self.assertIn("A321", ranked[0]["aircraft_name"])
        self.assertIn("a321", ranked[0]["matched"])

    def test_variant_qualifiers_are_stripped_from_acf_names(self):
        from liverymanager.staging import normalise_airframe

        for raw in ("A330-900_XP11_StdDef", "A330-900_StdDef", "A330-900_XP11", "A330-900"):
            self.assertEqual(normalise_airframe(raw), "a330-900")


class SafeFilenameTests(InstallTestCase):
    """A name handed in from outside must never be able to be a path."""

    def test_strips_directories(self):
        self.assertEqual(safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(safe_filename("C:\\windows\\evil.zip"), "evil.zip")

    def test_falls_back_when_empty(self):
        self.assertEqual(safe_filename("..."), "livery.zip")
        self.assertEqual(safe_filename(""), "livery.zip")

    def test_removes_illegal_characters(self):
        self.assertEqual(safe_filename("pa:i*nt?.zip"), "pa_i_nt_.zip")
