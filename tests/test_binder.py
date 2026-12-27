"""The module that the binder itself is built with: it can't write that one when nothing has built it yet, so it's a file.

    python3 -m unittest tests.test_binder
"""

import json
import os
import shutil
import sys
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import real_headers  # noqa: E402
import shared_tools  # noqa: E402, F401
from test_interop_safety import ONE, Interop  # noqa: E402

import declared  # noqa: E402
from btrc import bind_gen, bind_headers, conventions, loader, tools  # noqa: E402
from declared import RawUnit  # noqa: E402

OWN = ROOT / "tools" / "tool-requests"
SYMBOLS = {"posix": ["read", "write"], "windows": ["_read", "_write", "_setmode"]}  # by the name of the file


class FinishedModules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.language = loader.load(ROOT / "spec")
        cls.posix, cls.windows = (replace(conventions.load_conventions(cls.language)[name], store=os.environ["BTRC_TOOL_STORE"])
                                  for name in ("posix", "windows"))

    def read(self, files: list[tuple[str, bool, str]], names: set[str], convention=None) -> RawUnit:
        return declared.read(*bind_headers.read_files(convention or self.posix, conventions.load_surface(self.language), files, names, set(), []))

    def shapes(self, unit: RawUnit, names: list[str]) -> dict[str, list[str]]:
        """The types of some functions: the names of parameters are up to each system."""
        return {name: [unit.functions[name].result.raw, *(each.type.raw for each in unit.functions[name].params)] for name in names}

    def made(self, name: str) -> str:
        """The module that a build has for one of the files, without what differs from one processor to another."""
        made = json.loads(bind_gen.run_bind_job({
            "module": "ToolRequests.Raw", "conventions": "posix", "target": name.replace("posix", "linux"), "processor": "", "flags": [],
            "other": "", "native": False, "language": str(ROOT / "spec"), "identity": "", "cc": ["cc"], "overrides": {},
            "files": [(f"{name}.toml", False, str(OWN / f"{name}.toml"))], "symbols": SYMBOLS[name], "quote_dirs": [], "search_dirs": [],
            "extras": {}, "store": os.environ["BTRC_TOOL_STORE"]}))
        self.assertEqual([], made["diagnostics"])
        self.assertEqual(([], {}), (made["link_flags"], made["classes"]))
        return "".join(line for line in made["source"].splitlines(True) if not line.startswith(("//!", "@externProcessor")))

    def test_each_file_has_what_the_binder_writes(self):
        entries = tomllib.loads((OWN / "btrc.toml").read_text())["native"]["bindings"]
        self.assertEqual({f"{name}.toml": symbols for name, symbols in SYMBOLS.items()},
                         {each["declarations"][0]: each["symbols"] for each in entries})
        for name in SYMBOLS:
            text = (OWN / f"{name}.binding").read_text()
            self.assertEqual("".join(line for line in text.splitlines(True) if not line.startswith("//!")), self.made(name),
                             f"{name}.binding has to be this text, behind the lines that say why it's there")

    def test_a_tool_that_is_built_takes_the_file(self):
        with mock.patch.dict(os.environ, {"BTRC_TOOL": "binder"}), mock.patch.object(tools, "ask", side_effect=AssertionError("asks a tool")):
            taken = {name: self.made(name) for name in SYMBOLS}
        self.assertEqual({name: self.made(name) for name in SYMBOLS}, taken)

    @unittest.skipIf(sys.platform == "win32", "has no unistd.h")
    def test_the_declarations_are_those_of_this_system(self):
        written = self.read([("posix.toml", False, str(OWN / "posix.toml"))], {"read", "write"})
        self.assertEqual(self.shapes(self.read([("unistd.h", True, "")], {"read", "write"}), ["read", "write"]),
                         self.shapes(written, ["read", "write"]))

    def test_the_declarations_are_those_of_windows(self):
        names = SYMBOLS["windows"]
        written = self.read([("windows.toml", False, str(OWN / "windows.toml"))], set(names))
        with real_headers.system("windows", self):
            convention = self.windows.compiled_for(self.language.targets, "windows", [])
            convention = replace(convention, command=(*convention.command, *bind_headers.sdk_flags(convention, ["cc"])))
            self.assertEqual(self.shapes(self.read([("io.h", True, "")], set(names), convention), names), self.shapes(written, names))


class FinishedBindings(Interop):
    def test_a_build_with_the_binding_in_the_store_starts_no_tool(self):
        program = "void main() {\n\tConsole.print(one() + %d);\n}\n"
        self.prints(["2"], 'symbols = ["one"]\n', ONE, program % 1)
        shutil.rmtree(self.folder / "App")  # so that nothing is left but the store
        with mock.patch.object(tools, "ask", side_effect=AssertionError("asks a tool")), mock.patch.object(
                tools, "tool", side_effect=AssertionError("builds a tool")), mock.patch.object(
                bind_headers, "Source", side_effect=AssertionError("reads a header")):
            self.prints(["3"], 'symbols = ["one"]\n', ONE, program % 2)


if __name__ == "__main__":
    unittest.main()
