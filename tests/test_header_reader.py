"""The declarations that a tool is built from: tools/header-reader can't read them for itself, so its answer is a file.

    python3 -m unittest tests.test_header_reader
"""

import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import real_headers  # noqa: E402
import shared_tools  # noqa: E402, F401

from btrc import bind_gen, bind_headers, conventions, loader, tools  # noqa: E402

OWN = ROOT / "tools" / "tool-requests"


class FinishedAnswers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.language = loader.load(ROOT / "spec")
        cls.posix, cls.windows = (replace(conventions.load_conventions(cls.language)[name], store=os.environ["BTRC_TOOL_STORE"])
                                  for name in ("posix", "windows"))

    def read(self, files: list[tuple[str, bool, str]], names: set[str], convention=None) -> conventions.RawUnit:
        return bind_headers.read_files(convention or self.posix, files, names, set(), [], conventions.load_surface(self.language).ranges,
                                       "bool")[1]

    def shapes(self, unit: conventions.RawUnit, names: list[str]) -> dict[str, list[str]]:
        """The types of some functions: the names of parameters are up to each system."""
        return {name: [unit.functions[name].result.raw, *(each.type.raw for each in unit.functions[name].params)] for name in names}

    def test_each_file_has_what_the_tool_answers(self):
        self.assertEqual(["posix.toml", "windows.toml"], sorted(each.name for each in OWN.glob("*.toml") if each.name != "btrc.toml"))
        for name in ("posix", "windows"):
            text = bind_headers.Source(self.posix, bind_headers.includes(self.posix, [(f"{name}.toml", False, str(OWN / f"{name}.toml"))]))
            asked = bind_headers.request(self.posix, conventions.load_surface(self.language).ranges, "bool", header="", stated=False, divided=False)
            _, functions, *others = tools.ask(self.posix.store, "header-reader", asked, text.text)
            self.assertEqual((OWN / f"{name}.rows").read_bytes(), functions, f"{name}.rows has to be this text")
            self.assertFalse(any(others), name)

    def test_a_tool_that_is_built_takes_the_file(self):
        files = [("posix.toml", False, str(OWN / "posix.toml"))]
        read = self.read(files, {"read", "write"})
        with mock.patch.dict(os.environ, {"BTRC_TOOL": "header-reader"}), mock.patch.object(
                tools, "ask", side_effect=AssertionError("asks a tool")):
            taken = self.read(files, {"read", "write"})
        for each in (read, taken):
            self.assertEqual(["read", "write"], [*each.functions])
        self.assertEqual(dict(read.functions.items()), dict(taken.functions.items()))
        self.assertEqual(read.macros, taken.macros)

    @unittest.skipIf(sys.platform == "win32", "has no unistd.h")
    def test_the_declarations_are_those_of_this_system(self):
        written = self.read([("posix.toml", False, str(OWN / "posix.toml"))], {"read", "write"})
        self.assertEqual(self.shapes(self.read([("unistd.h", True, "")], {"read", "write"}), ["read", "write"]),
                         self.shapes(written, ["read", "write"]))

    def test_the_declarations_are_those_of_windows(self):
        names = ["_read", "_write", "_setmode"]
        written = self.read([("windows.toml", False, str(OWN / "windows.toml"))], set(names))
        with real_headers.system("windows", self):
            convention = self.windows.compiled_for(self.language.targets, "windows", [])
            convention = replace(convention, command=(*convention.command, *bind_headers.sdk_flags(convention, ["cc"])))
            self.assertEqual(self.shapes(self.read([("io.h", True, "")], set(names), convention), names), self.shapes(written, names))


if __name__ == "__main__":
    unittest.main()
