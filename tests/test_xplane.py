"""Detection and validation of the X-Plane folder."""

from pathlib import Path

from liverymanager import xplane

from .support import InstallTestCase


class ValidationTests(InstallTestCase):
    def test_accepts_a_real_looking_install(self):
        result = xplane.validate(self.root)
        self.assertTrue(result.ok, result.problems)
        self.assertEqual(result.version, "12.4.3-r2-abcdef")

    def test_reports_every_check_by_name(self):
        names = {c.name for c in xplane.validate(self.root).checks}
        self.assertIn("Aircraft/ folder", names)
        self.assertIn("Resources/ folder", names)
        self.assertIn("Write access", names)

    def test_rejects_a_missing_folder(self):
        result = xplane.validate(self.root / "nope")
        self.assertFalse(result.ok)
        self.assertTrue(result.problems)

    def test_rejects_a_folder_that_is_not_xplane(self):
        other = Path(self._tmp.name) / "Documents"
        other.mkdir()
        result = xplane.validate(other)
        self.assertFalse(result.ok)
        self.assertIn("Aircraft/ folder", " ".join(result.problems))

    def test_missing_executable_is_a_warning_not_a_failure(self):
        (self.root / "X-Plane.exe").unlink()
        result = xplane.validate(self.root)
        self.assertTrue(result.ok)
        executable = next(c for c in result.checks if c.name == "X-Plane executable")
        self.assertFalse(executable.ok)
        self.assertFalse(executable.required)
