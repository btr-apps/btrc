"""C tag and typedef namespaces in native records, and the Windows header forms that name handles and 64-bit types.

A C tag (`struct pair_`) and an ordinary name (`pair_`) are separate (C11 6.2.3), so a record declared through a
typedef also stands for the tag that the typedef names, and never for an ordinary name spelled the same way.
"""

import tempfile
import unittest
from pathlib import Path

from tests.test_xplat_binder_round2 import _make_pkg, _run_pkg

PAIR = '{ name = "a", type = "i32", c-type = "int32_t" }, { name = "b", type = "i32", c-type = "int32_t" }'

THING = ('@extends(c) @reader(c)\nconvention thing;\n@map(pattern = "^thing_t\\\\s*\\\\*$", name = "Thing", '
         'ownership = "unique", release = "thing_free", closes = "true")\nhandle thing_handle;\n')


def _binding(module: str, symbols: list[str], conventions: str = "c", extra: str = "") -> str:
    names = ", ".join(f'"{s}"' for s in symbols)
    return (f'[[native.bindings]]\nmodule = "{module}"\nconventions = "{conventions}"\nheader = ["t.h"]\n'
            f"symbols = [{names}]\n{extra}")


class Bindings(unittest.TestCase):
    def bind(self, name: str, header: str, toml: str, main: str, check_only: bool = False):
        with tempfile.TemporaryDirectory(prefix="btrc-tags-") as td:
            tmp = Path(td)
            files = {"t.h": header, "btrc.toml": toml, "Main.btrc": f"import {name}.Raw;\n{main}"}
            if "thing.btrd" in toml:
                files["thing.btrd"] = THING
            pkg = _make_pkg(tmp, name, files)
            return _run_pkg(pkg, tmp / "store", check_only=check_only)

    def assert_prints(self, expected: str, *program):
        res, out = self.bind(*program)
        self.assertEqual(res.diagnostics, [], res.diagnostics)
        self.assertEqual(out.strip(), expected)
