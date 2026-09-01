"""Everything that writes to the X-Plane folder."""

from pathlib import Path

from liverymanager import actions
from liverymanager.actions import ActionError

from .support import InstallTestCase


class NameTests(InstallTestCase):
    def test_accepts_ordinary_names(self):
        self.assertEqual(actions.validate_name("  Lufthansa D-AIMA  "), "Lufthansa D-AIMA")

    def test_rejects_separators_and_traversal(self):
        for bad in ("../evil", "a/b", "a\\b", "..", ""):
            with self.subTest(bad=bad), self.assertRaises(ActionError):
                actions.validate_name(bad)

    def test_rejects_windows_reserved_names(self):
        with self.assertRaises(ActionError):
            actions.validate_name("CON")

    def test_rejects_overlong_names(self):
        with self.assertRaises(ActionError):
            actions.validate_name("x" * 200)


class GuardTests(InstallTestCase):
    def test_refuses_paths_outside_the_aircraft_folder(self):
        with self.assertRaises(ActionError):
            actions.ensure_inside(Path("/etc/passwd"), self.root / "Aircraft")

    def test_refuses_traversal_that_climbs_out(self):
        with self.assertRaises(ActionError):
            actions.ensure_inside(self.root / "Aircraft" / ".." / ".." / "elsewhere", self.root / "Aircraft")

    def test_allows_paths_inside(self):
        inside = self.root / "Aircraft" / "Laminar Research"
        self.assertEqual(actions.ensure_inside(inside, self.root / "Aircraft"), inside)


class ToggleTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.lib = self.library()

    def livery(self, name):
        return next(lv for lv in self.lib.get().liveries if lv.name == name)

    def test_disable_moves_the_folder_out_of_liveries(self):
        original = self.livery("Blue Stripes").path
        result = self.lib.set_enabled(self.livery("Blue Stripes").id, False)

        self.assertTrue(result.ok)
        self.assertFalse(original.exists())
        moved = original.parent.parent / "liveries_disabled" / "Blue Stripes"
        self.assertTrue(moved.is_dir())
        self.assertFalse(self.livery("Blue Stripes").enabled)

    def test_disabled_folder_gets_an_explanatory_readme(self):
        self.lib.set_enabled(self.livery("Blue Stripes").id, False)
        readme = self.root / "Aircraft/Laminar Research/Cessna 172 SP/liveries_disabled/README.txt"
        self.assertIn("disabled", readme.read_text())

    def test_enable_puts_it_back_and_cleans_up(self):
        self.lib.set_enabled(self.livery("Blue Stripes").id, False)
        self.lib.set_enabled(self.livery("Blue Stripes").id, True)

        aircraft_dir = self.root / "Aircraft" / "Laminar Research" / "Cessna 172 SP"
        self.assertTrue((aircraft_dir / "liveries" / "Blue Stripes").is_dir())
        self.assertFalse((aircraft_dir / "liveries_disabled").exists())
        self.assertTrue(self.livery("Blue Stripes").enabled)

    def test_toggling_keeps_the_files_intact(self):
        before = sorted(p.name for p in self.livery("Blue Stripes").path.iterdir())
        self.lib.set_enabled(self.livery("Blue Stripes").id, False)
        self.lib.set_enabled(self.livery("Blue Stripes").id, True)
        after = sorted(p.name for p in self.livery("Blue Stripes").path.iterdir())
        self.assertEqual(before, after)

    def test_disabling_twice_is_harmless(self):
        self.lib.set_enabled(self.livery("Blue Stripes").id, False)
        result = self.lib.set_enabled(self.livery("Blue Stripes").id, False)
        self.assertTrue(result.ok)
        self.assertIn("already", result.message)

    def test_disabled_liveries_are_still_listed(self):
        self.lib.set_enabled(self.livery("Blue Stripes").id, False)
        stats = self.lib.get().stats()
        self.assertEqual(stats["liveries"], 5)
        self.assertEqual(stats["disabled"], 1)


class RenameTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.lib = self.library()

    def livery(self, name):
        return next(lv for lv in self.lib.get().liveries if lv.name == name)

    def test_renames_the_folder(self):
        old = self.livery("Blue Stripes").path
        self.lib.rename(self.livery("Blue Stripes").id, "Red Stripes")
        self.assertFalse(old.exists())
        self.assertTrue((old.parent / "Red Stripes").is_dir())

    def test_refuses_to_overwrite_a_sibling(self):
        with self.assertRaises(ActionError):
            self.lib.rename(self.livery("Blue Stripes").id, "Empty Livery")
        self.assertTrue(self.livery("Blue Stripes").path.is_dir())

    def test_refuses_a_name_with_a_separator(self):
        with self.assertRaises(ActionError):
            self.lib.rename(self.livery("Blue Stripes").id, "../escaped")


class TrashTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.lib = self.library()

    def livery(self, name):
        return next(lv for lv in self.lib.get().liveries if lv.name == name)

    def test_delete_moves_to_trash_and_leaves_the_library(self):
        original = self.livery("Blue Stripes").path
        self.lib.delete(self.livery("Blue Stripes").id)

        self.assertFalse(original.exists())
        self.assertEqual(self.lib.get().stats()["liveries"], 4)
        entries = self.lib.trash()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["name"], "Blue Stripes")

    def test_restore_puts_it_back_where_it_was(self):
        original = self.livery("Blue Stripes").path
        self.lib.delete(self.livery("Blue Stripes").id)
        self.lib.restore(self.lib.trash()[0]["id"])

        self.assertTrue(original.is_dir())
        self.assertEqual(self.lib.trash(), [])
        self.assertEqual(self.lib.get().stats()["liveries"], 5)

    def test_restored_files_survive_the_trip(self):
        before = sorted(p.name for p in self.livery("Blue Stripes").path.iterdir())
        self.lib.delete(self.livery("Blue Stripes").id)
        self.lib.restore(self.lib.trash()[0]["id"])
        self.assertEqual(sorted(p.name for p in self.livery("Blue Stripes").path.iterdir()), before)

    def test_purge_is_final(self):
        self.lib.delete(self.livery("Blue Stripes").id)
        self.lib.purge()
        self.assertEqual(self.lib.trash(), [])
        with self.assertRaises(ActionError):
            self.lib.restore("nope")

    def test_restoring_an_unknown_id_is_refused(self):
        with self.assertRaises(ActionError):
            self.lib.restore("does-not-exist")

    def test_trash_lives_inside_the_xplane_folder(self):
        self.lib.delete(self.livery("Blue Stripes").id)
        self.assertTrue((self.root / ".liverymanager" / "trash").is_dir())
