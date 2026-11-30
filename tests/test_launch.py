"""Starting X-Plane from the app.

Nothing here actually launches a simulator: ``subprocess.Popen`` is replaced,
and what is asserted is the command that *would* have run - which executable
was chosen, from which directory, and that it sits inside the configured
install rather than anywhere else on disk.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from liverymanager import actions
from liverymanager.actions import ActionError

from .support import InstallTestCase


class FakePopen:
    """Stands in for a launched simulator that is still running."""

    def __init__(self, command, **kwargs):
        self.command = command
        self.kwargs = kwargs
        self.alive = True

    def poll(self):
        return None if self.alive else 0


class LaunchTests(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.lib = self.library()
        actions._STARTED.clear()
        self.addCleanup(actions._STARTED.clear)

    def _add(self, name: str, executable: bool = True) -> Path:
        path = self.root / name
        path.write_text("stub", encoding="utf-8")
        if executable:
            path.chmod(0o755)
        return path

    # --- picking the right binary --------------------------------------------

    def test_prefers_the_binary_for_this_platform(self):
        """A drive shared with a Windows boot holds both; the .exe is not ours."""
        self._add("X-Plane.exe")
        self._add("X-Plane-x86_64")
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(actions.find_executable(self.root).name, "X-Plane-x86_64")

    def test_finds_the_windows_binary_on_windows(self):
        self._add("X-Plane.exe")
        self._add("X-Plane-x86_64")
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(actions.find_executable(self.root).name, "X-Plane.exe")

    def test_reports_nothing_when_there_is_no_executable(self):
        for stray in self.root.glob("X-Plane*"):
            stray.unlink()
        self.assertIsNone(actions.find_executable(self.root))

    # --- launching ------------------------------------------------------------

    def test_runs_the_executable_from_the_install_folder(self):
        """X-Plane resolves its resources relative to the working directory."""
        self._add("X-Plane-x86_64")
        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(actions.subprocess, "Popen", FakePopen) as _:
            result = actions.launch_xplane(self.root)
        started = actions._STARTED[0]
        self.assertTrue(result.ok)
        self.assertEqual(started.command, [str(self.root / "X-Plane-x86_64")])
        self.assertEqual(started.kwargs["cwd"], str(self.root))
        self.assertTrue(started.kwargs["start_new_session"], "must outlive LiveryManager")

    def test_refuses_when_no_executable_is_present(self):
        for stray in self.root.glob("X-Plane*"):
            stray.unlink()
        with self.assertRaises(ActionError) as ctx:
            actions.launch_xplane(self.root)
        self.assertIn("No X-Plane executable", str(ctx.exception))

    # The check reads the file's mode bits, which Windows does not keep.
    @unittest.skipIf(os.name == "nt", "no executable bit on Windows")
    def test_refuses_a_file_without_the_executable_bit(self):
        self._add("X-Plane-x86_64", executable=False)
        with mock.patch.object(sys, "platform", "linux"), \
             self.assertRaises(ActionError) as ctx:
            actions.launch_xplane(self.root)
        self.assertIn("not executable", str(ctx.exception))

    def test_refuses_to_start_a_second_copy(self):
        self._add("X-Plane-x86_64")
        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(actions.subprocess, "Popen", FakePopen):
            actions.launch_xplane(self.root)
            with self.assertRaises(ActionError) as ctx:
                actions.launch_xplane(self.root)
        self.assertIn("already running", str(ctx.exception))

    def test_a_finished_simulator_can_be_started_again(self):
        self._add("X-Plane-x86_64")
        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(actions.subprocess, "Popen", FakePopen):
            actions.launch_xplane(self.root)
            actions._STARTED[0].alive = False  # the user quit X-Plane
            # No live process, and nothing in this temp root is in /proc.
            self.assertFalse(actions.is_running(self.root))
            actions.launch_xplane(self.root)
        self.assertEqual(len(actions._STARTED), 1, "the dead handle is pruned")

    def test_uses_open_on_macos(self):
        (self.root / "X-Plane.app").mkdir(exist_ok=True)
        with mock.patch.object(sys, "platform", "darwin"), \
             mock.patch.object(actions.subprocess, "Popen", FakePopen):
            actions.launch_xplane(self.root)
        self.assertEqual(actions._STARTED[0].command[:2], ["open", "-a"])

    # --- what the UI is told --------------------------------------------------

    def test_status_reports_the_executable(self):
        self._add("X-Plane-x86_64")
        with mock.patch.object(sys, "platform", "linux"):
            status = self.lib.xplane_status()
        self.assertTrue(status["available"])
        self.assertEqual(status["executable"], "X-Plane-x86_64")

    def test_status_without_a_configured_install(self):
        from liverymanager.config import Config
        from liverymanager.library import LiveryLibrary

        status = LiveryLibrary(Config()).xplane_status()
        self.assertFalse(status["available"])
        self.assertFalse(status["running"])
