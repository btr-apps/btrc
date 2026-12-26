"""Each device of tests/devices runs one small program: with arguments and a file, and it gives back an exit status, the
output and a file.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_devices
"""

import tempfile
import unittest
from pathlib import Path

from tests.devices import DEVICES, Missing, Run, available, device, run_on

PROGRAM = Path(__file__).parent / "devices/program"


class TestDevices(unittest.TestCase):
    def test_a_program_on_each_device(self):
        with tempfile.TemporaryDirectory(prefix="btrc-devices-") as folder:
            given = Path(folder, "given.txt")
            given.write_text("ä file")
            for name in DEVICES:
                with self.subTest(name):
                    here = device(name)
                    if why := here.missing():
                        self.skipTest(f"no {name} here: {why}")
                    self.assertEqual(run_on(name, PROGRAM, ["ä", "two words"]), Run(7, "argument ä\nargument two words\nan error line\n", {}))
                    if here.has_files:
                        self.assertEqual(run_on(name, PROGRAM, [given.name], files=[given]), Run(
                            7, "argument given.txt\ngiven ä file\nan error line\n", {"left.txt": "ä file and left".encode()}))
                    else:
                        with self.assertRaisesRegex(ValueError, f"no files on {name}"):
                            run_on(name, PROGRAM, files=[given])

    def test_a_device_that_is_missing_is_an_error(self):
        for name in DEVICES:
            if not available(name):
                with self.assertRaisesRegex(Missing, f"no {name} here: ."):
                    run_on(name, PROGRAM)

    def test_a_device_that_nobody_knows(self):
        with self.assertRaisesRegex(ValueError, "there's no device 'toaster'"):
            run_on("toaster", PROGRAM)


if __name__ == "__main__":
    unittest.main()
