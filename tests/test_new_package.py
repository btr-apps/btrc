"""The app that `btrc-build new` writes: it's right as it is, and so is its test.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_new_package
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import native_sdks
from tool_commands import STORE

ROOT = Path(__file__).resolve().parents[1]


class NewPackage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-new-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def command(self, *words: str, **environment: str) -> tuple[int, str, str]:
        done = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", *words, "--store", STORE], cwd=self.folder,
                              env={**os.environ, **environment, "PYTHONPATH": str(ROOT / "engine/python")}, capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr

    def test_an_app_and_its_test(self):
        code, said, errors = self.command("new", "MyApp")
        self.assertEqual((code, errors), (0, ""))
        written = sorted(str(each.relative_to(self.folder)) for each in self.folder.rglob("*") if each.is_file())
        self.assertEqual(sorted(said.splitlines()[:-1]), written)
        self.assertEqual(said.splitlines()[-1], "Now run `btrc-build live MyApp`, and `btrc-build test MyApp/tests` for its test.")
        for each in written:
            self.assertNotIn("NAME", (self.folder / each).read_text())
        self.assertEqual(self.command("fmt", "MyApp", "--check")[0], 0)
        code, said, errors = self.command("test", "MyApp/tests")
        self.assertEqual((code, errors), (0, ""), said)
        self.assertIn("1 passed, 0 failed", said)

    def test_it_is_right_on_each_system(self):
        """For another system it needs that one's headers, and this computer may not have them."""
        headers = {"macos": lambda _: native_sdks.apple(self, "macosx"), "ios": lambda _: native_sdks.apple(self, "iphoneos"),
                   "windows": lambda _: native_sdks.windows(self), "android": lambda folder: native_sdks.android_app(self, folder)}
        here = "macos" if sys.platform == "darwin" else "linux"
        self.assertEqual(self.command("new", "MyApp")[0], 0)
        for target in {here: None, "web": None, **headers}:
            with self.subTest(target=target):
                environment = {}
                if target not in (here, "web"):
                    folder = self.folder / target
                    folder.mkdir()
                    sdk = headers[target](folder)
                    environment = {"SDKROOT": str(sdk.root), "BTRC_CC": native_sdks._script(folder / "cc", sdk.compiler)}
                self.assertEqual(self.command("check", "MyApp", "--target", target, **environment), (0, "", ""))

    def test_a_name_that_no_package_can_have_and_a_folder_that_is_there(self):
        for name in ("my-app", "myApp", "2048"):
            code, said, errors = self.command("new", name)
            self.assertEqual((code, said), (2, ""))
            self.assertIn(f"'{name}' can't be the name of a package", errors)
        (self.folder / "Mine").mkdir()
        code, _, errors = self.command("new", "Mine")
        self.assertEqual(code, 1)
        self.assertIn("Mine is there already", errors)
        self.assertEqual([each.name for each in self.folder.rglob("*")], ["Mine"])


if __name__ == "__main__":
    unittest.main()
