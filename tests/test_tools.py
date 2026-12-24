"""The programs of tools/, which btrc builds when it needs one and keeps in the store.

    python3 -m unittest tests.test_tools
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import tools  # noqa: E402
from btrc.run import BuildError  # noqa: E402
from btrc.store import Store  # noqa: E402

GREET = """import Library.System.File;
import Words.Greeting;

i32 main(Vector<string> args) {
	File.writeText(args[2], greeting(File.readText(args[1])));
	return 0;
}
"""


class Tools(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.tools, self.store = self.root / "tools", self.root / "store"
        self.write("words/btrc.toml", '[package]\nname = "Words"\nstdlib = ["Library.Core"]\n')
        self.words("Hello")
        self.write("greet/btrc.toml", '[package]\nname = "Greet"\nstdlib = ["Library.Core", "Library.System"]\n\n'
                                      '[dependencies]\nWords = { path = "../words" }\n')
        self.write("greet/Main.btrc", GREET)
        changed = mock.patch.object(tools, "FOLDER", str(self.tools))
        changed.start()
        self.addCleanup(changed.stop)

    def write(self, name: str, text: str) -> None:
        (self.tools / name).parent.mkdir(parents=True, exist_ok=True)
        (self.tools / name).write_text(text)

    def words(self, word: str) -> None:
        self.write("words/Greeting.btrc",
                   f'public string greeting(string name) {{\n\treturn f"{word}, {{name}}";\n}}\n')

    def greets(self, expected: str) -> str:
        program = tools.tool(self.store, "greet")
        (self.root / "in").write_text("Ada")
        subprocess.run([program, self.root / "in", self.root / "out"], check=True, timeout=60)
        self.assertEqual((self.root / "out").read_text(), expected)
        return program

    def test_a_tool_is_built_once_and_again_when_a_file_of_it_changes(self):
        first = self.greets("Hello, Ada")
        self.assertTrue(first.startswith(str(self.store / "tools")))
        self.assertEqual(sorted(os.listdir(self.tools / "greet")), ["Main.btrc", "btrc.toml"])  # it can be read-only
        written = os.stat(first).st_mtime_ns
        self.assertEqual(tools.tool(self.store, "greet"), first)
        self.assertEqual(os.stat(first).st_mtime_ns, written)
        self.words("Welcome")
        self.assertNotEqual(self.greets("Welcome, Ada"), first)

    def test_a_tool_is_for_this_computer(self):
        elsewhere = self.root / "cc"
        elsewhere.write_text("#!/bin/sh\nexit 1\n")
        elsewhere.chmod(0o755)
        with mock.patch.dict(os.environ, {"SDKROOT": str(self.root / "sdk"), "BTRC_CC": str(elsewhere)}):
            self.greets("Hello, Ada")

    def test_what_is_wrong_with_a_tool_is_said_with_its_name(self):
        self.write("greet/Main.btrc", GREET.replace("args[2]", "args.other"))
        with self.assertRaisesRegex(BuildError, r"(?s)tools/greet can't be built:.*Main\.btrc:5.*'other'"):
            tools.tool(self.store, "greet")

    def test_a_tool_needs_no_tool(self):
        with mock.patch.dict(os.environ, {"BTRC_TOOL": "greet"}), self.assertRaisesRegex(
                BuildError, "tools/greet can't be built from a package that needs tools/other"):
            tools.tool(self.store, "other")

    def test_the_store_keeps_a_tool_that_is_used(self):
        used, day = tools.tool(self.store, "greet"), 86400
        self.words("Welcome")
        newer = tools.tool(self.store, "greet")
        for program, days in ((used, 40), (newer, 1)):
            home = Path(program).relative_to(self.store / "tools").parts[0]
            os.utime(self.store / "tools" / home, times=2 * [time.time() - days * day])
        for each in (self.store / "live").glob("*"):
            os.utime(each, times=2 * [time.time() - 40 * day])
        store = Store(self.store)
        store.swept = 0
        self.assertGreater(store.sweep(30 * day, set()), 0)
        self.assertEqual((os.path.exists(used), os.path.exists(newer)), (False, True))


if __name__ == "__main__":
    unittest.main()
