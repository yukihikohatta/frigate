"""Exercise the Windows desktop supervisor without starting cameras."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from windows import run_frigate


@unittest.skipUnless(os.name == "nt", "Windows instance locking")
class TestDesktopSupervisor(unittest.TestCase):
    """Verify desktop startup, stop requests and lock ownership."""

    def test_desktop_lifecycle(self) -> None:
        """Keep an existing recorder running and clean up its status on exit."""
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            args = ["run_frigate.py", "--data-dir", directory]

            def run(path: Path, stop: Path) -> int:
                self.assertEqual(path, data)
                self.assertFalse(stop.exists())
                self.assertEqual(os.environ["PYTHONNOUSERSITE"], "1")
                self.assertNotIn("PYTHONHOME", os.environ)
                (data / ".desktop-port").write_text("8971", encoding="ascii")
                with patch.object(sys, "argv", args), self.assertRaises(SystemExit):
                    run_frigate.main()
                with patch.object(sys, "argv", [*args, "--stop"]):
                    self.assertEqual(run_frigate.main(), 0)
                self.assertTrue(stop.exists())
                print("Started")
                return 0

            with (
                patch.dict(os.environ, PYTHONHOME="unused"),
                patch.object(sys, "argv", [*args, "--desktop"]),
                patch.object(sys, "stdout"),
                patch.object(sys, "stderr"),
                patch.object(run_frigate, "run_services", run),
            ):
                try:
                    self.assertEqual(run_frigate.main(), 0)
                finally:
                    sys.stdout.close()
            self.assertIn("Started", (data / "logs/desktop.log").read_text())
            self.assertFalse((data / ".desktop-port").exists())
            self.assertFalse((data / ".stop_requested").exists())
