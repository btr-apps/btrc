"""Which tests run again after a change: `kept_classes.py` in a small repository that looks like this one.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_kept_classes
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).with_name("kept_classes.py")
# An engine that opens every file of the library, and says which modules it has read.
LANGUAGE = ("import os\nfrom pathlib import Path\nfrom types import SimpleNamespace\nROOT = Path(__file__).resolve().parents[3]\n\n\n"
            "def build(package, *read, profile='', only_look=False):\n"
            "    for folder in (ROOT / 'engine/python/btrc', ROOT / 'spec', *sorted((ROOT / 'stdlib').iterdir()), Path(package)):\n"
            "        for name in sorted(os.listdir(folder)):\n            if (folder / name).is_file():\n"
            "                (folder / name).read_bytes()\n"
            "    return SimpleNamespace(steps=[SimpleNamespace(stage='parse', name=each) for each in read])\n")
# A class builds a package of its own or runs one through the command, and one of them has nothing to do with btrc.
TESTS = {"test_words": "import helper\n\n\nclass Words(unittest.TestCase):\n    def test_one(self):\n        self.assertTrue(helper.WORD)\n",
         "test_uses": "from btrc.build import ROOT, build\n\n\nclass Uses(unittest.TestCase):\n    def test_a(self):\n"
                      "        build(ROOT / 'tests/app', 'App.Main', 'Library.A.A')\n\n    def test_b(self):\n"
                      "        build(ROOT / 'tests/app', 'App.Main', 'Library.B.B')\n",
         "test_wrong": "from btrc.build import ROOT, build\n\n\nclass Wrong(unittest.TestCase):\n    def test_one(self):\n"
                       "        build(ROOT / 'tests/app')\n",
         "test_runs": "import subprocess\nimport sys\nimport tempfile\nfrom pathlib import Path\n\n"
                      "TOML = '[package]\\nstdlib = [\"Library.B\"]\\n'\n\n\n"
                      "class Runs(unittest.TestCase):\n    def test_one(self):\n        with tempfile.TemporaryDirectory() as folder:\n"
                      "            Path(folder, 'btrc.toml').write_text(TOML)\n"
                      "            subprocess.run([sys.executable, '-m', 'btrc.cli', 'check', folder],\n"
                      "                           capture_output=True)\n",
         # The store of the tools is a folder that is called `tools` itself, and it stays.
         "test_tool": "import btrc.build\nimport os\nimport subprocess\nfrom pathlib import Path\n\n\n"
                      "class Tool(unittest.TestCase):\n    def test_one(self):\n"
                      "        store = Path(os.environ['BTRC_KEPT_CLASSES']).with_name('tools')\n"
                      "        program = store / 'tools/0123456789abcdef/formatter/build/bin/formatter'\n"
                      "        program.parent.mkdir(parents=True, exist_ok=True)\n"
                      "        program.unlink(missing_ok=True)\n        program.symlink_to('/bin/sh')\n"
                      "        subprocess.run([str(program), '-c', 'true'], check=True)\n",
         "test_skips": "class Skips(unittest.TestCase):\n    def test_here(self):\n        pass\n\n    def test_there(self):\n"
                       "        self.skipTest('there is no phone')\n\n    def test_partly(self):\n        with self.subTest():\n"
                       "            self.skipTest('no Metal here')\n",
         "test_always": "RUNS_ALWAYS = 'it asks the clock'\n\n\nclass Always(unittest.TestCase):\n    def test_one(self):\n        pass\n",
         "test_reads": "READS = ['docs']\n\n\nclass Reads(unittest.TestCase):\n    def test_one(self):\n        pass\n",
         "test_asks": "import helper\nfrom pathlib import Path\n\n\nclass Asks(unittest.TestCase):\n    def test_one(self):\n"
                      "        self.assertFalse(Path(helper.__file__).with_name('phone').exists())\n",
         "test_fails": "class Fails(unittest.TestCase):\n    def test_one(self):\n        self.fail('always')\n"}
BUILDS = ["test_runs.Runs", "test_uses.Uses", "test_wrong.Wrong"]
EACH_TIME = ["test_always.Always", "test_fails.Fails", "test_skips.Skips.test_there"]


class KeptClasses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name).resolve() / "repository"
        cls.environment = {**os.environ, "BTRC_KEPT_ROOT": str(cls.root), "BTRC_KEPT_CLASSES": str(cls.root.parent / "kept"),
                           "PYTHONPATH": f"{cls.root}:{cls.root / 'tests'}:{cls.root / 'engine/python'}"}
        cls.environment.pop("BTRC_KEPT_STATE", None)
        library = {"Core": [], "A": ["Library.Core"], "B": ["Library.Core", "Library.A"], "C": ["Library.Core"]}
        for name, uses in library.items():
            cls.write(f"stdlib/{name}/btrc.toml", f'[package]\nname = "Library.{name}"\nstdlib = {uses}\n'.replace("'", '"'))
            cls.write(f"stdlib/{name}/{name}.btrc", f"class {name} {{}}\n")
        for name in ("binder", "declarations", "declaration-readers", "formatter", "packages", "shader-writer", "tool-requests"):
            cls.write(f"tools/{name}/btrc.toml", '[package]\nname = "Tool"\nstdlib = ["Library.Core"]\n')
        for path, text in {"engine/python/btrc/__init__.py": "", "engine/python/btrc/build.py": LANGUAGE, "engine/python/btrc/cli.py": "TOOLS = {}\n",
                           "spec/language.btrd": "keywords\n", "docs/page.txt": "a page\n", "tests/helper.py": "import second\nWORD = second.WORD\n",
                           "tests/second.py": "WORD = 'word'\n", "tests/__init__.py": "", "tests/app/Main.btrc": "void main() {}\n",
                           **{f"tests/{name}.py": f"import unittest\n{text}" for name, text in TESTS.items()}}.items():
            cls.write(path, text)
        cls.run_all()

    @classmethod
    def write(cls, path: str, text: str) -> None:
        (cls.root / path).parent.mkdir(parents=True, exist_ok=True)
        (cls.root / path).write_text(text)

    @classmethod
    def tool(cls, *arguments: str, **environment: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", TOOL, *arguments], cwd=cls.root, env={**cls.environment, **environment}, capture_output=True,
                              text=True, timeout=60)

    @classmethod
    def listed(cls, times: str = "", **environment: str) -> list[str]:
        cls.write("../times", times)
        return sorted(line.split()[0] for line in cls.tool("list", "../times", **environment).stdout.splitlines())

    @classmethod
    def run_all(cls) -> None:
        for name in cls.listed():
            cls.tool("run", f"tests.{name}")

    def changed(self, path: str) -> list[str]:
        """What runs again after a change of one file, but for what runs each time. Then the file is as it was."""
        before = (self.root / path).read_text()
        self.write(path, before + "\n")
        try:
            return [each for each in self.listed() if each not in EACH_TIME]
        finally:
            self.write(path, before)

    def test_nothing_has_changed(self):
        self.assertEqual(self.listed(), EACH_TIME)

    def test_a_helper_of_a_helper(self):
        self.assertEqual(self.changed("tests/second.py"), ["test_asks.Asks", "test_words.Words"])

    def test_the_file_of_the_tests(self):
        self.assertEqual(self.changed("tests/test_words.py"), ["test_words.Words"])

    def test_a_module_that_a_build_has_read(self):
        # The class ran as a whole, so its record has what both of its tests read.
        self.assertEqual(self.changed("stdlib/B/B.btrc"), BUILDS)
        self.assertEqual(self.changed("tests/app/Main.btrc"), ["test_uses.Uses", "test_wrong.Wrong"])

    def test_a_module_that_a_build_only_opened(self):
        # A build that names no module that it has read, since it stopped early, needs them all.
        self.assertEqual(self.changed("stdlib/C/C.btrc"), ["test_wrong.Wrong"])

    def test_a_manifest_that_each_build_reads_for_its_name(self):
        self.assertEqual(self.changed("stdlib/C/btrc.toml"), BUILDS)

    def test_a_package_that_another_one_uses(self):
        self.assertEqual(self.changed("stdlib/A/A.btrc"), BUILDS)

    def test_a_line_of_the_language_and_one_of_the_engine(self):
        self.assertEqual(self.changed("spec/language.btrd"), BUILDS)
        self.assertEqual(self.changed("engine/python/btrc/cli.py"), BUILDS)

    def test_a_tool_that_the_engine_runs(self):
        self.assertEqual(self.changed("tools/formatter/btrc.toml"), ["test_runs.Runs", "test_tool.Tool"])
        self.assertEqual(self.changed("tools/binder/btrc.toml"), ["test_runs.Runs"])

    def test_what_a_line_names_that_nothing_sees(self):
        self.assertEqual(self.changed("docs/page.txt"), ["test_reads.Reads"])

    def test_a_new_file_counts_and_one_as_it_was_does_not(self):
        self.write("stdlib/A/More.btrc", "class More {}\n")
        self.assertEqual([each for each in self.listed() if each not in EACH_TIME], BUILDS)
        (self.root / "stdlib/A/More.btrc").unlink()
        os.utime(self.root / "stdlib/A/A.btrc")
        self.assertEqual(self.listed(), EACH_TIME)

    def test_a_file_that_was_not_there(self):
        self.write("tests/phone", "")
        self.addCleanup((self.root / "tests/phone").unlink)
        self.assertEqual([each for each in self.listed() if each not in EACH_TIME], ["test_asks.Asks"])

    def test_another_compiler_or_a_wish(self):
        everything = sorted(f"{name}.{re.search(r'class (\w+)', text)[1]}" for name, text in TESTS.items())
        self.assertEqual(self.listed(BTRC_CC="another"), everything)
        self.assertEqual(self.listed(BTRC_FORGET="1"), everything)

    def test_a_reason_for_a_part_that_did_not_run_is_said_again(self):
        self.assertIn("skipped 'no Metal here'", self.tool("list", "../times").stderr)

    def test_a_class_that_took_long_is_divided(self):
        self.assertIn("test_uses.Uses", self.listed("test_uses.Uses 59\n", BTRC_FORGET="1"))
        divided = self.listed("test_uses.Uses 61\n", BTRC_FORGET="1")
        self.assertEqual([each for each in divided if "Uses" in each], ["test_uses.Uses.test_a", "test_uses.Uses.test_b"])

    def test_a_test_alone_has_a_record_of_what_it_reads(self):
        kept = {"BTRC_KEPT_CLASSES": str(self.root.parent / "single")}
        for name in ("test_a", "test_b"):
            self.assertEqual(self.tool("run", f"tests.test_uses.Uses.{name}", **kept).returncode, 0)
        self.assertNotIn("test_uses.Uses", self.listed(**kept))
        self.write("stdlib/B/B.btrc", "class Another {}\n")
        self.addCleanup(self.write, "stdlib/B/B.btrc", "class B {}\n")
        self.assertEqual([each for each in self.listed(**kept) if "Uses" in each], ["test_uses.Uses.test_b"])

    def test_a_file_that_changes_while_the_tests_run(self):
        state = str(self.root.parent / "state")
        kept = {"BTRC_KEPT_CLASSES": str(self.root.parent / "other"), "BTRC_KEPT_STATE": state}
        self.listed(**kept)
        self.write("tests/second.py", "WORD = 'another'\n")
        self.addCleanup(self.write, "tests/second.py", "WORD = 'word'\n")
        done = self.tool("run", "tests.test_words.Words", **kept)
        self.assertIn("runs again the next time, since tests/second.py has changed since the tests began", done.stderr)
        self.assertIn("test_words.Words", self.listed(**kept))


if __name__ == "__main__":
    unittest.main()
