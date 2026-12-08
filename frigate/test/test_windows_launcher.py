"""Tests for the Windows launcher in windows/frigate_win."""

import io
import os
import signal
import sys
import tempfile
import threading
import time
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


@unittest.skipUnless(IS_WINDOWS, "the Windows launcher only runs on Windows")
class TestLauncherConsole(unittest.TestCase):
    def test_ctrl_c_closes_stdin_of_the_launcher(self) -> None:
        from frigate_win import launcher

        # stands in for a launcher, which stops when its stdin closes
        script = (
            "import sys\n"
            "print('started', flush=True)\n"
            "sys.stdin.buffer.read()\n"
            "print('stopping', flush=True)\n"
            "sys.exit(3)\n"
        )
        output = io.StringIO()
        test_handler = signal.getsignal(signal.SIGINT)

        def press_ctrl_c() -> None:
            deadline = time.monotonic() + 30

            while "started" not in output.getvalue() and time.monotonic() < deadline:
                time.sleep(0.1)

            # only while run_with_console handles it, never in the test runner
            if signal.getsignal(signal.SIGINT) is not test_handler:
                signal.raise_signal(signal.SIGINT)

        threading.Thread(target=press_ctrl_c, daemon=True).start()

        with patch("sys.stdout", output):
            returncode = launcher.run_with_console([sys.executable, "-c", script])

        self.assertEqual(returncode, 3)
        self.assertEqual(output.getvalue().splitlines(), ["started", "stopping"])


if __name__ == "__main__":
    unittest.main()
