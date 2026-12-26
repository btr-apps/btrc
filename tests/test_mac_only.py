"""The list of the tests that run only on a Mac: `mac_only.py`."""

import tempfile
import unittest
from pathlib import Path

import mac_only

FILE = """import native_macos, sys, unittest

class Both(unittest.TestCase):
    def test_everywhere(self): pass

    @native_macos.live_macos
    def test_of_a_mac(self): pass

    @(live_session if sys.platform == "darwin" else lambda test: test)
    def test_with_a_session_on_a_mac(self): pass

    def test_that_goes_further_there(self):
        for target in (("ios", "ipados") if sys.platform == "darwin" else ()) + ("linux",): pass

@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class Whole(unittest.TestCase):
    def test_one(self): pass
"""


class MacOnly(unittest.TestCase):
    def test_each_form_in_which_a_test_says_it(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "test_made_up.py")
            file.write_text(FILE)
            self.assertEqual(mac_only.tests_of(file), (["tests.test_made_up.Both.test_of_a_mac", "tests.test_made_up.Whole.test_one"],
                                                       ["tests.test_made_up.Both.test_that_goes_further_there"]))

    def test_the_only_one_that_reads_system_for_ios_is_there(self):
        whole, _ = mac_only.tests_of(mac_only.ROOT / "tests" / "test_stdlib_system_xplat.py")
        self.assertIn("tests.test_stdlib_system_xplat.TestLibrarySystemCrossPlatform.test_apple_systems_bind_against_the_apple_sdk", whole)


if __name__ == "__main__":
    unittest.main()
