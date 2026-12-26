"""The tests that are btrc programs: `btrc-build test tests/packages`, for those who run the tests in Python.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_btrc_tests
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import shared_tools  # noqa: E402, F401


class Packages(unittest.TestCase):
    def test_every_test_of_the_packages_passes(self):
        """What ran nowhere is skipped here, with what it needs. BTRC_PACKAGES_STORE names a store that is kept between runs."""
        with tempfile.TemporaryDirectory(prefix="btrc-packages-") as folder:
            ran = subprocess.run([sys.executable, "-B", "-S", "-m", "btrc.cli", "test", "tests/packages", "--forget",
                                  "--store", os.environ.get("BTRC_PACKAGES_STORE") or f"{folder}/store"],
                                 capture_output=True, text=True, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")})
        lines = ran.stdout.splitlines()
        self.assertIn(ran.returncode, (0, 3), "\n".join([*(line for line in lines if line.startswith("FAILED ")), ran.stderr, *lines[-1:]]))
        print(lines[-1], file=sys.stderr)
        for line in lines:
            if line.startswith("ran nowhere, "):
                with self.subTest(line):
                    self.skipTest(line)


if __name__ == "__main__":
    unittest.main()
