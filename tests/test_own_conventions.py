"""A package's own file of conventions is checked as the language's files are, also once the store has the language."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from test_interop_safety import Interop  # noqa: E402

HEAD = "@extends(c) @reader(c)\nconvention box;\n\n"


class OwnConventions(Interop):
    def test_what_is_wrong_in_the_file_of_a_package(self):
        for message, rules in (
                ("there's no annotation @nothing", "@nothing @extends(c) @reader(c)\nconvention box;\n"),
                ("@extends on a convention names one parent convention", '@extends("c") @reader(c)\nconvention box;\n'),
                ("@reader has no word `pascal`", "@extends(c) @reader(pascal)\nconvention box;\n"),
                ("a syntax needs @syntax", HEAD + "syntax word;\n"),
                ("@syntax values must be strings", HEAD + '@syntax("one", 2)\nsyntax word;\n'),
                ("@map goes on `typeMap` or `handle` or `rule`, not on `syntax`", HEAD + '@map(kind = "a")\nsyntax word;\n'),
                ("a typeMap, a handle and a rule have one @map each", HEAD + "handle lamp;\n"),
                ("local convention cannot declare `runtime_prelude`",
                 HEAD + '@map(kind = "runtime_prelude", role = "gate")\nrule own;\n'),
                ("unexpected `target` in convention file", HEAD + '@separator("_")\ntarget other;\n'),
                ("convention files declare no features", HEAD + '@irreducible("lamp")\nStatement lamp();\n')):
            with self.subTest(message):
                result = self.package('symbols = ["one"]\n', "static inline int one(void) { return 1; }\n",
                                      "void main() {}\n", rules, check_only=True)
                self.assertIn(message, "\n".join(result.diagnostics))


if __name__ == "__main__":
    unittest.main()
