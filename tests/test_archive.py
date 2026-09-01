"""Unpacking, and refusing to unpack, downloaded livery packs."""

from __future__ import annotations

import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from liverymanager import archive
from liverymanager.archive import ArchiveError

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 400


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


class ArchiveSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.dest = self.tmp / "unpacked"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rejects_parent_traversal(self):
        zip_path = make_zip(self.tmp / "evil.zip", {"../escaped.png": PNG})
        with self.assertRaises(ArchiveError) as ctx:
            archive.extract(zip_path, self.dest)
        self.assertIn("outside the archive", str(ctx.exception))
        self.assertFalse((self.tmp / "escaped.png").exists())

    def test_rejects_absolute_path(self):
        zip_path = make_zip(self.tmp / "abs.zip", {"/tmp/owned.png": PNG})
        with self.assertRaises(ArchiveError):
            archive.extract(zip_path, self.dest)

    def test_rejects_windows_drive_letter(self):
        zip_path = make_zip(self.tmp / "drive.zip", {"C:/windows/owned.png": PNG})
        with self.assertRaises(ArchiveError):
            archive.extract(zip_path, self.dest)

    def test_rejects_symlink_entry(self):
        zip_path = self.tmp / "link.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            info = zipfile.ZipInfo("link.png")
            info.external_attr = (0xA1FF << 16)  # symlink mode bits
            zf.writestr(info, "/etc/passwd")
        with self.assertRaises(ArchiveError) as ctx:
            archive.extract(zip_path, self.dest)
        self.assertIn("symlink", str(ctx.exception))

    def test_rejects_too_many_entries(self):
        zip_path = self.tmp / "many.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for i in range(archive.MAX_ENTRIES + 1):
                zf.writestr(f"f{i}.txt", b"x")
        with self.assertRaises(ArchiveError) as ctx:
            archive.extract(zip_path, self.dest)
        self.assertIn("more than", str(ctx.exception))

    def test_rejects_compression_bomb(self):
        zip_path = self.tmp / "bomb.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("huge.bin", b"\0" * (64 * 1024 * 1024))
        with self.assertRaises(ArchiveError) as ctx:
            archive.extract(zip_path, self.dest)
        self.assertIn("expands", str(ctx.exception))

    def test_rejects_tar_with_link_member(self):
        tar_path = self.tmp / "link.tar"
        with tarfile.open(tar_path, "w") as tf:
            info = tarfile.TarInfo("evil")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        with self.assertRaises(ArchiveError) as ctx:
            archive.extract(tar_path, self.dest)
        self.assertIn("link or device", str(ctx.exception))

    def test_rejects_non_archive(self):
        stray = self.tmp / "notes.txt"
        stray.write_text("hello")
        with self.assertRaises(ArchiveError):
            archive.extract(stray, self.dest)


class LiveryDetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.dest = self.tmp / "unpacked"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _unpack(self, entries: dict[str, bytes], name: str = "pack.zip"):
        zip_path = make_zip(self.tmp / name, entries)
        archive.extract(zip_path, self.dest)
        return archive.find_liveries(self.dest, fallback_name="Fallback Name")

    def test_textures_at_top_level_use_the_archive_name(self):
        found = self._unpack({"paint.png": PNG, "paint2.png": PNG})
        self.assertEqual([c.name for c in found.candidates], ["Fallback Name"])
        self.assertEqual(found.candidates[0].texture_count, 2)

    def test_single_wrapper_folder_is_the_livery(self):
        """The case that silently breaks a paint when copied by hand."""
        found = self._unpack({"Lufthansa D-AIMA/paint.png": PNG})
        self.assertEqual([c.name for c in found.candidates], ["Lufthansa D-AIMA"])

    def test_several_liveries_side_by_side(self):
        found = self._unpack(
            {"Swiss/paint.png": PNG, "Edelweiss/paint.png": PNG, "readme.txt": b"notes"}
        )
        self.assertEqual([c.name for c in found.candidates], ["Edelweiss", "Swiss"])
        self.assertIn("2 liveries", " ".join(found.notes))

    def test_objects_subfolder_stays_part_of_its_livery(self):
        found = self._unpack({"Swiss/paint.png": PNG, "Swiss/objects/wing.dds": PNG})
        self.assertEqual([c.name for c in found.candidates], ["Swiss"])
        self.assertTrue(found.candidates[0].has_objects)

    def test_a_screenshot_beside_the_livery_does_not_swallow_the_pack(self):
        """The real shape of an x-plane.org pack: promo shots at the top level.

        Counting those as textures made the archive root the livery, so the
        whole 150 MB arrived as one nameless entry.
        """
        found = self._unpack({
            "ITA (EI-HJN)/A330-900_icon11.png": PNG,
            "ITA (EI-HJN)/fuselage.png": PNG,
            "ITA_a.jpg": PNG,
            "_readme.txt": b"notes",
        })
        self.assertEqual([c.name for c in found.candidates], ["ITA (EI-HJN)"])

    def test_a_wrapper_with_many_loose_textures_is_still_the_livery(self):
        """Three or more textures at the top is a paint job, not packaging."""
        found = self._unpack({
            "a.png": PNG, "b.png": PNG, "c.png": PNG,
            "objects/wing.dds": PNG,
        })
        self.assertEqual([c.name for c in found.candidates], ["Fallback Name"])

    def test_macos_junk_is_ignored(self):
        found = self._unpack({"Swiss/paint.png": PNG, "__MACOSX/Swiss/._paint.png": PNG})
        self.assertEqual([c.name for c in found.candidates], ["Swiss"])

    def test_archive_without_textures_is_refused(self):
        with self.assertRaises(ArchiveError) as ctx:
            self._unpack({"readme.txt": b"just docs", "notes/manual.pdf": b"pdf"})
        self.assertIn("No textures", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
