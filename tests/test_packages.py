"""Tests of how a package finds the standard library, of what a @prelude package imports, and of the features that
only a @native package can use.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_packages.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

CORE = ROOT / "stdlib" / "Core"


def _write(base: Path, rel: str, text: str) -> Path:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _run_exe(exe: str) -> str:
    return subprocess.run([exe], check=True, capture_output=True, text=True).stdout


class PackageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = self.tmp / "store"

    def tearDown(self):
        self._tmp.cleanup()

    def _pkg(self, name: str = "Demo", extra_deps: str = "", native: bool = False, prelude: bool = False) -> Path:
        root = self.tmp / name
        root.mkdir(parents=True, exist_ok=True)
        anns = "".join(a for a, on in (("@prelude ", prelude), ("@native ", native)) if on)
        _write(root, "package.btrd", f'{anns}package {name};\n@path("{CORE}") dependency Library.Core;\n{extra_deps}')
        return root

    def test_stdlib_auto_resolution_and_top_level_only_prelude(self):
        # 1. Dependency on Library.Interop.Web without @path resolves automatically from stdlib/
        pkg = self._pkg("StdUse", extra_deps="dependency Library.Interop.Web;\n")
        _write(pkg, "Main.btrc",
               'import Library.Interop.Web.WebPlatform;\nvoid main() {\n'
               '\tConsole.print(isSecureOrigin("https://example.com"));\n}\n')
        res = build(pkg, self.store)
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(_run_exe(res.executable).strip(), "true")
        # 2. Top-level-only @prelude: subfolder module is NOT auto-imported until explicitly imported.
        pre = self._pkg("MyPre", prelude=True)
        _write(pre, "Top.btrc", "public i64 topVal() { return 7; }\n")
        _write(pre, "Sub/Opt.btrc", "public i64 optVal() { return 35; }\n")
        use = self._pkg("PreUser", extra_deps=f'@path("{pre}") dependency MyPre;\n')
        _write(use, "Main.btrc", "void main() { Console.print(topVal() + optVal()); }\n")
        blocked = build(use, self.store)
        self.assertTrue(any("optVal" in d for d in blocked.diagnostics), blocked.diagnostics)
        _write(use, "Main.btrc", "import MyPre.Sub.Opt;\nvoid main() { Console.print(topVal() + optVal()); }\n")
        ok = build(use, self.store)
        self.assertEqual(ok.diagnostics, [])
        self.assertEqual(_run_exe(ok.executable).strip(), "42")

    def test_core_native_intrinsics_and_e0123_gate(self):
        # Inside a @native package (a copy of Core), all Core .btrd intrinsics compile, run, and work in defaulted fns.
        nat = self.tmp / "NatCore"
        shutil.copytree(CORE, nat)
        _write(nat, "Main.btrc", """import Library.Core.Memory;
enum Color : u8 { Red = 1, Blue = 2 }
interface IKey { u64 keyHash(); }
class Box implements IKey {
\tpublic u64 v;
\tBox(u64 v) { self.v = v; }
\tpublic u64 keyHash() { return self.v; }
}
enum Plain { Item(i64 x) }

u64 hashOf<T>(T value, u64 seed = 0) {
\tIKey? k = @tryAs<IKey>(value);
\tif (k != null) { return k.keyHash() + seed; }
\treturn @hashBits(value) + seed;
}

void main() {
\tu32 f32b = @f32Bits(f32(1.5));
\tf32 f32r = @fromF32Bits(f32b);
\tu64 f64b = @f64Bits(-2.25);
\tf64 f64r = @fromF64Bits(f64b);
\ti64 sz = @sizeOf<u64>();
\tConsole.print(f32r == f32(1.5));
\tConsole.print(f64r == -2.25);
\tConsole.print(sz);
\tConsole.print(hashOf(Box(99)) == 99);
\tConsole.print(hashOf(f64(0.0)) == hashOf(f64(-0.0)));
\tConsole.print(hashOf(f16(0.0)) == hashOf(f16(-0.0)));
\tConsole.print(hashOf(bf16(0.0)) == hashOf(bf16(-0.0)));
\tConsole.print(hashOf(true) != hashOf(false));
\tConsole.print(hashOf(Color.Red) != hashOf(Color.Blue));
\tConsole.print(hashOf(Plain.Item(5)) != hashOf(Plain.Item(6)));
\tAddress<u8> a = @bytes("some");
\tAddress<u64> b = @reinterpretAddress<u64>(a);
\tConsole.print(@addressInt(a) == @addressInt(b));
}
""")
        res = build(nat, self.store)
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(_run_exe(res.executable).splitlines(),
                         ["true", "true", "8", "true", "true", "true", "true", "true", "true", "true", "true"])
        # Outside a @native package, @f32Bits / @floatBits / @tryAs / @hashBits fail with E0123.
        usr = self._pkg("UsrPkg", native=False)
        _write(usr, "Main.btrc", "void main() { Console.print(@f64Bits(1.0)); }\n")
        bad = build(usr, self.store)
        self.assertTrue(any("E0123" in d for d in bad.diagnostics), bad.diagnostics)


if __name__ == "__main__":
    unittest.main()
