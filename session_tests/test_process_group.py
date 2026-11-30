"""An exited child process group is not an error when the runner stops it."""

from __future__ import annotations

import signal
import subprocess
import sys
import unittest
from unittest.mock import patch

from counterfoil_session.process_group import signal_process_group


class SignalProcessGroupTests(unittest.TestCase):
    def child(self, code: str) -> subprocess.Popen:
        process = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        self.addCleanup(process.wait, 5)
        self.addCleanup(process.kill)
        return process

    def test_running_group_is_signalled(self) -> None:
        process = self.child("import time; time.sleep(30)")
        signal_process_group(process)
        self.assertEqual(process.wait(timeout=5), -signal.SIGKILL)

    def test_reaped_group_is_ignored(self) -> None:
        process = self.child("pass")
        process.wait(timeout=5)
        signal_process_group(process)

    def test_permission_error_is_ignored_only_after_the_leader_exited(self) -> None:
        exited = self.child("pass")
        exited.wait(timeout=5)
        with patch("os.killpg", side_effect=PermissionError(1, "Operation not permitted")):
            signal_process_group(exited)
        running = self.child("import time; time.sleep(30)")
        with (
            patch("os.killpg", side_effect=PermissionError(1, "Operation not permitted")),
            self.assertRaises(PermissionError),
        ):
            signal_process_group(running)


if __name__ == "__main__":
    unittest.main()
