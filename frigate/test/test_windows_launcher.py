"""Tests for the Windows launcher in windows/frigate_win."""

import os
import tempfile
import unittest
from unittest.mock import patch

from frigate.const import IS_WINDOWS


@unittest.skipUnless(IS_WINDOWS, "the Windows launcher only runs on Windows")
class TestLauncherLogs(unittest.TestCase):
    def test_log_of_previous_run_is_kept(self) -> None:
        # imported here because windows/ is only on the path of a Windows install
        from frigate_win import launcher

        with tempfile.TemporaryDirectory() as log_dir:
            os.makedirs(os.path.join(log_dir, "frigate"))

            with open(os.path.join(log_dir, "frigate", "current"), "w") as f:
                f.write("last run\n")

            with patch.object(launcher, "LOG_DIR", log_dir):
                instance = launcher.Launcher(echo=False)

            try:
                instance.logs["frigate"].write("this run")
            finally:
                for log in instance.logs.values():
                    log.close()

            with open(os.path.join(log_dir, "frigate", "previous")) as f:
                self.assertEqual(f.read(), "last run\n")

            with open(os.path.join(log_dir, "frigate", "current")) as f:
                lines = f.read().splitlines()

            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].endswith("  this run"))


if __name__ == "__main__":
    unittest.main()
