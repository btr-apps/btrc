"""What a safe binding must never let C or btrc do: close a handle twice, call into freed memory,
or read past the end of memory that C owns.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402

BINDING = (
    '[[native.bindings]]\nmodule = "App.Raw"\nconventions = "box"\nconventions-file = "box.btrd"\n'
    'header = ["box.h"]\n')
BOX_RULES = (
    "//! Box rules.\n\n@extends(c) @reader(c)\nconvention box;\n\n"
    '@map(pattern = "^Box\\\\s*\\\\*$", name = "BoxHandle", ownership = "unique", release = "box_close")\n'
    "handle box_handle;\n")
BOX = (
    "#include <stdio.h>\n#include <stdlib.h>\n#include <stdint.h>\n"
    "typedef struct Box Box;\nstruct Box { int32_t value; };\n"
    "static inline Box *box_open(int32_t value) {\n"
    "    Box *box = malloc(sizeof *box);\n    if (box) box->value = value;\n    return box;\n}\n"
    'static inline void box_close(Box *box) { printf("close %d\\n", (int)box->value); fflush(stdout); }\n')


class Interop(unittest.TestCase):
    """Builds one package that binds one header, and runs it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-interop-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def package(self, manifest: str, header: str, program: str, rules: str = BOX_RULES) -> build.Result:
        package = self.folder / "App"
        package.mkdir(exist_ok=True)
        (package / "package.btrd").write_text(
            f'package App;\n@path("{ROOT / "stdlib" / "Core"}") dependency Library.Core;\n')
        files = {"btrc.toml": BINDING + manifest, "box.h": header, "box.btrd": rules,
                 "Program.btrc": "import App.Raw;\n\n" + program}
        for name, text in files.items():
            (package / name).write_text(text)
        return build.build(package, self.folder / "store", language=ROOT / "spec")

    def prints(self, lines: list[str], manifest: str, header: str, program: str, rules: str = BOX_RULES,
               **environment: str) -> None:
        result = self.package(manifest, header, program, rules)
        self.assertEqual([], result.diagnostics)
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=60,
                             env={**os.environ, **environment})
        self.assertEqual((0, lines), (ran.returncode, ran.stdout.splitlines()), ran.stderr)

    def refuses(self, message: str, manifest: str, header: str, program: str = "void main() {}\n") -> None:
        result = self.package(manifest, header, program)
        self.assertIn(message, "\n".join(result.diagnostics))


class ReleaseOnce(Interop):
    # Today: "close 7", "closed by hand", "close 7". Only a declaration that says so consumes its handle.
    @unittest.expectedFailure
    def test_release_by_hand_closes_once(self):
        self.prints(
            ["close 7", "closed by hand", "close 8"], 'symbols = ["box_open", "box_close"]\n', BOX,
            "void main() {\n\tBoxHandle? box = box_open(7);\n\tif (box != null) {\n\t\tbox_close(box);\n"
            '\t\tConsole.print("closed by hand");\n\t}\n\tBoxHandle? kept = box_open(8);\n}\n')

    # Today it binds, and the record's destructor ends the same state a second time.
    @unittest.expectedFailure
    def test_end_of_an_owned_record_is_not_bound(self):
        self.refuses(
            "cannot consume handle 'State'",
            'symbols = ["state_end"]\n[[native.bindings.records]]\nname = "State"\nc-type = "state_t"\n'
            'destroy = "state_end"\n',
            "typedef struct { int value; } state_t;\nstatic inline void state_end(state_t *state) { state->value = 0; }\n")


if __name__ == "__main__":
    unittest.main()
