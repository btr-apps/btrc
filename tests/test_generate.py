"""Tests for compile-time `.btrd` schema/table/join/render generation, stdlib resolution,
top-level-only `@prelude`, and Core `@native` `.btrd` intrinsics.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_generate.py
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


class TestGenerate(unittest.TestCase):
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

    def test_corpus_tables_and_incremental_cache(self):
        copy = self.tmp / "Tables"
        shutil.copytree(ROOT / "tests" / "corpus" / "Tables", copy)
        _write(copy, "package.btrd", f'package Tables;\n@path("{CORE}") dependency Library.Core;\n')
        first = build(copy, self.store, jobs=2)
        self.assertEqual(first.diagnostics, [])
        self.assertIsNotNone(first.executable)
        self.assertEqual(_run_exe(first.executable), "3\n")
        second = build(copy, self.store, jobs=2)
        self.assertEqual(second.diagnostics, [])
        self.assertEqual(second.files_read, 0)
        self.assertEqual(second.lookups, 0)
        # Edit the `.btrd` table and verify rebuild reflects new data.
        _write(copy, "tables/colors.btrd", (copy / "tables/colors.btrd").read_text().replace("code = 2", "code = 10"))
        third = build(copy, self.store, jobs=2)
        self.assertEqual(third.diagnostics, [])
        self.assertEqual(_run_exe(third.executable), "11\n")

    def test_parent_child_joins_complete_and_transforms(self):
        pkg = self._pkg("App")
        _write(pkg, "btrc.toml",
               '[[generate]]\nmodule = "App.Spec"\nschema = ["t/schema.btrd"]\n'
               'data = ["t/data.btrd"]\ntemplate = "t/emit.btrd"\n')
        _write(pkg, "t/schema.btrd",
               '@schema(fields = "code, tags, active", required = "code", types = "code:num, tags:list, active:flag")\n'
               'schema widget;\n'
               '@schema(fields = "label", required = "label", parent = "widget")\n'
               'schema prop;\n'
               '@schema(fields = "title", required = "title", join = "widget", complete)\n'
               'schema doc;\n')
        _write(pkg, "t/data.btrd",
               '@row("widget", code = 10, tags = "alpha, beta", active = "true")\nrow btn_ok;\n'
               '@row("widget", code = 2, tags = "gamma", active = "false")\nrow btn_cancel;\n'
               '@row("prop", parent = "btn_ok", label = "size")\nrow x;\n'
               '@row("prop", parent = "btn_cancel", label = "tint")\nrow x;\n'
               '@row("doc", title = "OK \\"btn\\"")\nrow btn_ok;\n'
               '@row("doc", title = "Cancel")\nrow btn_cancel;\n')
        _write(pkg, "t/emit.btrd",
               '@render("file", body = "public i64 total() {{\\n\\treturn {@sum};\\n}}\\n'
               'public string desc() {{\\n\\treturn \\"{@desc}\\";\\n}}\\n")\nrender file;\n'
               '@render("sum", each = "widget", sort = "code", sep = " + ", body = "{code:num}")\nrender sum;\n'
               '@render("desc", each = "widget", sort = "code", sep = "|", '
               'body = "{name:pascal}:{name:camel}:{name:upper}:{doc.title:escape}:{@act}:{@props}:{@tags}")\n'
               'render desc;\n'
               '@render("act", when = "active", body = "ON")\nrender actOn;\n'
               '@render("act", body = "OFF")\nrender actOff;\n'
               '@render("props", each = ".prop", sep = ",", empty = "none", body = "{name}={label}")\nrender props;\n'
               '@render("tags", each = "#tags", sep = "+", body = "{item:snake}")\nrender tags;\n')
        _write(pkg, "Main.btrc",
               'import App.Spec;\nvoid main() {\n\tConsole.print(total());\n\tConsole.print(desc());\n}\n')
        res = build(pkg, self.store, jobs=2)
        self.assertEqual(res.diagnostics, [])
        out = _run_exe(res.executable).splitlines()
        self.assertEqual(out[0], "12")
        # Numeric sort puts code=2 (btn_cancel) BEFORE code=10 (btn_ok)!
        self.assertEqual(out[1], 'BtnCancel:btnCancel:BTN_CANCEL:Cancel:OFF:x=tint:gamma|'
                                 'BtnOk:btnOk:BTN_OK:OK "btn":ON:x=size:alpha+beta')

    def test_complete_join_rejects_missing_and_extra_with_e0146(self):
        pkg = self._pkg("Comp")
        _write(pkg, "btrc.toml", '[[generate]]\nmodule = "Comp.T"\nschema = ["t/s.btrd"]\ntemplate = "t/e.btrd"\n')
        _write(pkg, "t/e.btrd", '@render("file", body = "public i64 ok() {{ return 1; }}\\n")\nrender file;\n')
        _write(pkg, "Main.btrc", 'import Comp.T;\nvoid main() { Console.print(ok()); }\n')
        # Missing row in complete join
        _write(pkg, "t/s.btrd",
               '@schema(fields = "k")\nschema base;\n'
               '@schema(fields = "v", join = "base", complete)\nschema ext;\n'
               '@row("base", k = "1")\nrow A;\n@row("base", k = "2")\nrow B;\n'
               '@row("ext", v = "1")\nrow A;\n')
        res = build(pkg, self.store)
        self.assertTrue(any("E0146" in d and "missing row" in d for d in res.diagnostics), res.diagnostics)
        # Extra row in complete join
        _write(pkg, "t/s.btrd",
               '@schema(fields = "k")\nschema base;\n'
               '@schema(fields = "v", join = "base", complete)\nschema ext;\n'
               '@row("base", k = "1")\nrow A;\n'
               '@row("ext", v = "1")\nrow A;\n@row("ext", v = "2")\nrow Extra;\n')
        res2 = build(pkg, self.store)
        self.assertTrue(any("E0146" in d and "extra row" in d for d in res2.diagnostics), res2.diagnostics)

    def test_validation_errors_filter_unique_and_from_targets(self):
        pkg = self._pkg("Meta")
        _write(pkg, "btrc.toml",
               '[[generate]]\nmodule = "Meta.Targets"\nschema = ["t/s.btrd"]\n'
               'template = "t/e.btrd"\nfrom-targets = ["c", "metal", "wgsl"]\n')
        _write(pkg, "t/s.btrd",
               '@schema(fields = "grp, k", types = "k:ident")\nschema item;\n'
               '@row("item", grp = "a", k = "one")\nrow r1;\n'
               '@row("item", grp = "a", k = "two")\nrow r2;\n'
               '@row("item", grp = "b", k = "three")\nrow r3;\n')
        _write(pkg, "t/e.btrd",
               '@render("file", body = "public string info() {{\\n\\treturn \\"{@tgts}|{@grps}\\";\\n}}\\n")\nrender file;\n'
               '@render("tgts", each = "target", sort = "name", sep = ",", body = "{name}:{extension}:{is_default}")\n'
               'render tgts;\n'
               '@render("grps", each = "item", filter = "grp!=z", unique = "grp", sort = "-grp", sep = ",", '
               'body = "{grp}:{k|none}")\nrender grps;\n')
        _write(pkg, "Main.btrc", 'import Meta.Targets;\nvoid main() { Console.print(info()); }\n')
        res = build(pkg, self.store)
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(_run_exe(res.executable).strip(), "c:c:yes,metal:metal:no,wgsl:wgsl:no|b:three,a:one")
        # Invalid ident column fails with E0144
        _write(pkg, "t/s.btrd",
               '@schema(fields = "k", types = "k:ident")\nschema item;\n@row("item", k = "123bad")\nrow r1;\n')
        bad = build(pkg, self.store)
        self.assertTrue(any("E0144" in d and "expects ident" in d for d in bad.diagnostics), bad.diagnostics)

    def test_cross_package_ref_escape_rejection_and_absent_creation(self):
        base_pkg = self._pkg("Base")
        _write(base_pkg, "tables/base.btrd",
               '@schema(fields = "v", types = "v:num")\nschema num;\n@row("num", v = 41)\nrow answer;\n')
        _write(base_pkg, "Stub.btrc", "public i64 stub() { return 0; }\n")
        app = self._pkg("Consumer", extra_deps=f'@path("{base_pkg}") dependency Base;\n')
        _write(app, "btrc.toml",
               '[[generate]]\nmodule = "Consumer.Gen"\nschema = ["@Base:tables/base.btrd"]\n'
               'data = ["tables/extra.btrd"]\ntemplate = "tables/emit.btrd"\n')
        _write(app, "tables/emit.btrd",
               '@render("file", body = "public i64 val() {{ return {@sum}; }}\\n")\nrender file;\n'
               '@render("sum", each = "num", sep = " + ", body = "{v}")\nrender sum;\n')
        _write(app, "Main.btrc", 'import Consumer.Gen;\nvoid main() { Console.print(val()); }\n')
        # First build fails because tables/extra.btrd is absent.
        miss = build(app, self.store)
        self.assertTrue(any("E0144" in d and "missing generate input" in d for d in miss.diagnostics), miss.diagnostics)
        # Creating the previously absent file invalidates Salsa and succeeds!
        _write(app, "tables/extra.btrd", '@row("num", v = 1)\nrow bonus;\n')
        ok = build(app, self.store)
        self.assertEqual(ok.diagnostics, [])
        self.assertEqual(_run_exe(ok.executable).strip(), "42")
        # Path traversal outside dependency root is rejected.
        _write(app, "btrc.toml",
               '[[generate]]\nmodule = "Consumer.Gen"\nschema = ["@Base:../Consumer/package.btrd"]\n'
               'template = "tables/emit.btrd"\n')
        esc = build(app, self.store)
        self.assertTrue(any("E0144" in d and "escapes package root" in d for d in esc.diagnostics), esc.diagnostics)

    def test_generated_module_forbids_extern_e0123(self):
        pkg = self._pkg("UnsafeGen")
        _write(pkg, "btrc.toml", '[[generate]]\nmodule = "UnsafeGen.Bad"\nschema = ["s.btrd"]\ntemplate = "e.btrd"\n')
        _write(pkg, "s.btrd", '@schema(fields = "x")\nschema s;\n')
        _write(pkg, "e.btrd", '@render("file", body = "@externHeader(\\"stdlib.h\\");\\n")\nrender file;\n')
        _write(pkg, "Main.btrc", 'import UnsafeGen.Bad;\nvoid main() { Console.print(0); }\n')
        res = build(pkg, self.store)
        self.assertTrue(any("E0123" in d for d in res.diagnostics), res.diagnostics)

    def test_stdlib_auto_resolution_and_top_level_only_prelude(self):
        # 1. Dependency on Interop.Web without @path resolves automatically from stdlib/
        pkg = self._pkg("StdUse", extra_deps="dependency Interop.Web;\n")
        _write(pkg, "Main.btrc",
               'import Interop.Web.WebPlatform;\nvoid main() {\n'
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
\tConsole.print(hashOf(Plain.Item(5)) == 0);
\tAddress<u64>? a = Memory.allocateZeroed<u64>(2);
\tif (a != null) {
\t\tAddress<u8> b = @reinterpretAddress<u8>(a);
\t\tConsole.print(@addressInt(a) == @addressInt(b));
\t\tMemory.free(a);
\t}
}
""")
        res = build(nat, self.store)
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(_run_exe(res.executable).splitlines(),
                         ["true", "true", "8", "true", "true", "true", "true", "true", "true", "true", "true"])
        # Outside a @native package, @floatBits / @sizeOf / @tryAs / @hashBits fail with E0123.
        usr = self._pkg("UsrPkg", native=False)
        _write(usr, "Main.btrc", "void main() { Console.print(@sizeOf<i64>()); }\n")
        bad = build(usr, self.store)
        self.assertTrue(any("E0123" in d for d in bad.diagnostics), bad.diagnostics)

    def test_lazy_dependency_generate_skips_unused_tables(self):
        dep = self._pkg("BigDep")
        _write(dep, "btrc.toml",
               '[[generate]]\nmodule = "BigDep.Used"\nschema = ["t/used.btrd"]\ntemplate = "t/e.btrd"\n'
               '[[generate]]\nmodule = "BigDep.Unused"\nschema = ["t/missing.btrd"]\ntemplate = "t/e.btrd"\n')
        _write(dep, "t/used.btrd", '@schema(fields = "v", types = "v:num")\nschema s;\n@row("s", v = 7)\nrow a;\n')
        _write(dep, "t/e.btrd",
               '@render("file", body = "public i64 num() {{ return {@v}; }}\\n")\nrender file;\n'
               '@render("v", each = "s", body = "{v}")\nrender v;\n')
        _write(dep, "Plain.btrc", "public i64 plain() { return 1; }\n")
        app = self._pkg("LazyApp", extra_deps=f'@path("{dep}") dependency BigDep;\n')
        _write(app, "Main.btrc", "import BigDep.Plain;\nvoid main() { Console.print(plain()); }\n")
        # Neither Used nor Unused is imported -> zero generate steps run!
        r0 = build(app, self.store)
        self.assertEqual(r0.diagnostics, [])
        self.assertFalse(any(s.startswith("generate ") for s in r0.ran()), r0.ran())
        # Importing BigDep.Used generates ONLY BigDep.Used and succeeds!
        _write(app, "Main.btrc", "import BigDep.Used;\nvoid main() { Console.print(num()); }\n")
        r1 = build(app, self.store)
        self.assertEqual(r1.diagnostics, [])
        self.assertEqual(_run_exe(r1.executable).strip(), "7")
        # Importing BigDep.Unused triggers its E0144 error cleanly without losing other modules or stale exe cleanup!
        _write(app, "Main.btrc", "import BigDep.Unused;\nvoid main() { Console.print(num()); }\n")
        _write(app, "Other.btrc", "public i64 badOther() { return \"nope\"; }\n")
        r2 = build(app, self.store)
        self.assertIsNone(r2.executable)
        self.assertTrue(any("E0144" in d and "missing generate input" in d for d in r2.diagnostics), r2.diagnostics)
        self.assertTrue(any("Other.btrc" in d and "E0103" in d for d in r2.diagnostics), r2.diagnostics)
        self.assertFalse(any("error E0144:" in d and d.count("error E0144:") > 1 for d in r2.diagnostics), r2.diagnostics)
        self.assertFalse(Path(r1.executable).exists(), "stale executable must be deleted on lazy generate failure")
        # Non-compiling target (metal) must also report failing lazy [[generate]] in a @prelude dependency,
        # both during full target build and check_only mode (never silently drop E0144).
        pre_dep = self._pkg("PreGenDep")
        _write(pre_dep, "package.btrd", "@prelude\npackage PreGenDep;\n")
        _write(pre_dep, "btrc.toml",
               '[[generate]]\nmodule = "PreGenDep.Broken"\nschema = ["missing.btrd"]\ntemplate = "missing_t.btrd"\n')
        _write(pre_dep, "Ok.btrc", "public i64 okVal() { return 1; }\n")
        gpu_app = self._pkg("GpuUsesPre", extra_deps=f'@path("{pre_dep}") dependency PreGenDep;\n')
        _write(gpu_app, "Main.btrc", "import PreGenDep.Broken;\npublic i64 k() { return 0; }\n")
        r_metal = build(gpu_app, self.store, target="metal")
        self.assertTrue(any("E0144" in d and "missing generate input" in d for d in r_metal.diagnostics),
                        r_metal.diagnostics)
        r_metal_chk = build(gpu_app, self.store, target="metal", check_only=True)
        self.assertTrue(any("E0144" in d and "missing generate input" in d for d in r_metal_chk.diagnostics),
                        r_metal_chk.diagnostics)
        # IdeWorkspace must not crash with unhandled GenError on failing lazy dependency generate.
        from btrc.ide import IdeWorkspace
        ws = IdeWorkspace(app, self.store)
        try:
            self.assertIsInstance(ws.diagnostics(app / "Main.btrc"), list)
        finally:
            ws.shutdown()

    def test_meta_validation_parent_scoping_and_cache_labels(self):
        # Parented child_a/child_b must NEVER leak rows across distinct parents in _resolve_col.
        pkg = self._pkg("ParentScope")
        _write(pkg, "btrc.toml",
               '[[generate]]\nmodule = "ParentScope.Out"\nschema = ["t/s.btrd"]\ntemplate = "t/e.btrd"\n')
        _write(pkg, "t/s.btrd",
               '@schema(fields = "k")\nschema p;\n'
               '@schema(fields = "v", parent = "p")\nschema child_a;\n'
               '@schema(fields = "note", parent = "p")\nschema child_b;\n'
               '@row("p", k = "1")\nrow p1;\n@row("p", k = "2")\nrow p2;\n'
               '@row("child_a", parent = "p1", v = "a")\nrow x;\n'
               '@row("child_b", parent = "p2", note = "FROM_P2")\nrow x;\n')
        _write(pkg, "t/e.btrd",
               '@render("file", body = "public string val() {{ return \\"{@rows}\\"; }}\\n")\nrender file;\n'
               '@render("rows", each = "child_a", body = "{parent}:{name}:{child_b.note|NONE}")\nrender rows;\n')
        _write(pkg, "Main.btrc", "import ParentScope.Out;\nvoid main() { Console.print(val()); }\n")
        res = build(pkg, self.store)
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(_run_exe(res.executable).strip(), "p1:x:NONE")

        # Duplicate from-targets must be refused.
        dup = self._pkg("DupTargets")
        _write(dup, "btrc.toml",
               '[[generate]]\nmodule = "DupTargets.Out"\nschema = ["t/s.btrd"]\ntemplate = "t/e.btrd"\n'
               'from-targets = ["c", "c"]\n')
        _write(dup, "t/s.btrd", '@schema(fields = "v")\nschema s;\n')
        _write(dup, "t/e.btrd", '@render("file", body = "public i64 x() {{ return 0; }}\\n")\nrender file;\n')
        _write(dup, "Main.btrc", "import DupTargets.Out;\nvoid main() { Console.print(x()); }\n")
        r_dup = build(dup, self.store)
        self.assertTrue(any("duplicate from-targets" in d for d in r_dup.diagnostics), r_dup.diagnostics)

        # Renaming a failing .btrd file must report the new filename (cache key includes relative labels).
        ren = self._pkg("RenameLbl")
        _write(ren, "btrc.toml",
               '[[generate]]\nmodule = "RenameLbl.Out"\nschema = ["t/old.btrd"]\ntemplate = "t/e.btrd"\n')
        _write(ren, "t/old.btrd", '@totallyBogus\n@schema(fields = "v")\nschema s;\n')
        _write(ren, "t/e.btrd", '@render("file", body = "")\nrender file;\n')
        _write(ren, "Main.btrc", "void main() {}\n")
        r_old = build(ren, self.store)
        self.assertTrue(any("t/old.btrd" in d and "totallyBogus" in d for d in r_old.diagnostics), r_old.diagnostics)
        (ren / "t/old.btrd").rename(ren / "t/new.btrd")
        _write(ren, "btrc.toml",
               '[[generate]]\nmodule = "RenameLbl.Out"\nschema = ["t/new.btrd"]\ntemplate = "t/e.btrd"\n')
        r_new = build(ren, self.store)
        self.assertTrue(any("t/new.btrd" in d and "totallyBogus" in d for d in r_new.diagnostics), r_new.diagnostics)

    def test_reusable_binary_codec_schema_cross_package(self):
        pkg = self._pkg("BinCodecApp", extra_deps="dependency Library.Core;\n")
        _write(pkg, "btrc.toml",
               '[[generate]]\nmodule = "BinCodecApp.Packets"\n'
               'schema = ["@Library.Core:tables/binary_codec.btrd", "t/packets.btrd"]\n'
               'template = "@Library.Core:tables/binary_codec_emit.btrd"\n')
        _write(pkg, "t/packets.btrd",
               '@row("packet", size = 16, doc = "Sample RIFF-like binary frame")\n'
               'row SampleHeader;\n'
               '@row("field", parent = "SampleHeader", offset = 0, type = "u32", endian = "be", check = "0x52494646")\n'
               'row magic;\n'
               '@row("field", parent = "SampleHeader", offset = 4, type = "u32", endian = "le")\n'
               'row payloadSize;\n'
               '@row("field", parent = "SampleHeader", offset = 8, type = "u16", endian = "le")\n'
               'row channels;\n'
               '@row("field", parent = "SampleHeader", offset = 10, type = "u16", endian = "be")\n'
               'row flags;\n'
               '@row("field", parent = "SampleHeader", offset = 12, type = "f32", endian = "le")\n'
               'row gain;\n')
        _write(pkg, "Main.btrc",
               "import BinCodecApp.Packets;\n"
               "import Library.Core.Math;\n"
               "void main() {\n"
               "\tSampleHeader h = SampleHeader(0x52494646, 1024, 2, 0x0102, 0.75);\n"
               "\tMemoryRange<u8> raw = h.encode();\n"
               "\tSampleHeader d = SampleHeader.decode(raw);\n"
               "\tbool ok = SampleHeader.byteSize() == 16 && raw.length == 16 && d.magic == 0x52494646\n"
               "\t\t&& d.payloadSize == 1024 && d.channels == 2 && d.flags == 0x0102\n"
               "\t\t&& Math.absFloat(f64(d.gain) - 0.75) < 1e-6;\n"
               "\tbool badMagic = false;\n"
               "\traw[0] = 0;\n"
               "\ttry { SampleHeader.decode(raw); } catch (FormatError e) { badMagic = true; }\n"
               "\tbool badTrunc = false;\n"
               "\ttry { SampleHeader.decode(raw.slice(0, 12)); } catch (FormatError e) { badTrunc = true; }\n"
               "\tConsole.print(ok && badMagic && badTrunc);\n"
               "}\n")
        res = build(pkg, self.store)
        self.assertEqual(res.diagnostics, [], res.diagnostics)
        self.assertEqual(_run_exe(res.executable).strip(), "true")

    def test_reusable_core_command_schema_cross_package(self):
        pkg = self._pkg("CliCmdApp")
        _write(pkg, "btrc.toml",
               '[[generate]]\nmodule = "CliCmdApp.Commands"\n'
               'schema = ["@Library.Core:tables/command_schema.btrd", "t/commands.btrd"]\n'
               'template = "@Library.Core:tables/command_emit.btrd"\n')
        _write(pkg, "t/commands.btrd",
               '@row("command_catalog", doc = "CLI catalog")\n'
               'row CliCatalog;\n'
               '@row("app_command", parent = "CliCatalog", code = 1, cmd_id = "doc.set_title", category = "Edit", '
               'label = "Set Title", doc = "Sets document title", shortcut = "Primary+T", menu_path = "Edit/Title", '
               'undoable = "true", destructive = "false", confirm = "false", coalesce_key = "", qa_edge = "set_title")\n'
               'row SetTitle;\n'
               '@row("app_command_param", parent = "SetTitle", order = 1, ptype = "string", required = "true", doc = "New title")\n'
               'row title;\n'
               '@row("app_command", parent = "CliCatalog", code = 2, cmd_id = "doc.purge", category = "File", '
               'label = "Purge", doc = "Purges state", shortcut = "", menu_path = "", '
               'undoable = "false", destructive = "true", confirm = "true", coalesce_key = "", qa_edge = "purge")\n'
               'row Purge;\n')
        _write(pkg, "Main.btrc",
               "import CliCmdApp.Commands;\n"
               "import Library.Core.Commands.Commands;\n"
               "import Library.Core.Data.JSON;\n"
               "class Box { public string title = \"init\"; public Box() {} }\n"
               "void main() {\n"
               "\tBox b = Box();\n"
               "\tCommandDispatcher disp = CommandDispatcher();\n"
               "\tdisp.register(CliCatalog.describe(CliCatalogKind.SetTitle), (JSONValue p) => {\n"
               "\t\tMap<string, JSONValue>? pf = JSON.asObject(p);\n"
               "\t\tstring prev = b.title;\n"
               "\t\tJSONValue? tv = pf != null ? pf[\"title\"] : null;\n"
               "\t\tstring nxt = tv != null ? (JSON.asString(tv) || prev) : prev;\n"
               "\t\tb.title = nxt;\n"
               "\t\treturn CommandOutcome(JSONValue.Text(nxt), () => { b.title = prev; }, () => { b.title = nxt; });\n"
               "\t});\n"
               "\tdisp.register(CliCatalog.describe(CliCatalogKind.Purge), (JSONValue p) => {\n"
               "\t\tb.title = \"\";\n"
               "\t\treturn CommandOutcome(JSONValue.Bool(true));\n"
               "\t});\n"
               "\tCommandSpec? found = CliCatalog.find(\"doc.set_title\");\n"
               "\tbool schemaDirect = found != null && JSON.asObject(found.paramsSchema) != null;\n"
               "\tstring listResp = disp.handleMcpJSON(\"{\\\"jsonrpc\\\": \\\"2.0\\\", \\\"id\\\": 1, \\\"method\\\": \\\"tools/list\\\"}\");\n"
               "\tstring badReq = disp.handleMcpJSON(\"{\\\"jsonrpc\\\": \\\"2.0\\\", \\\"id\\\": 2, \\\"method\\\": \\\"tools/call\\\", \\\"params\\\": {\\\"name\\\": \\\"doc.set_title\\\", \\\"arguments\\\": {}}}\");\n"
               "\tstring okSet = disp.handleMcpJSON(\"{\\\"jsonrpc\\\": \\\"2.0\\\", \\\"id\\\": 3, \\\"method\\\": \\\"tools/call\\\", \\\"params\\\": {\\\"name\\\": \\\"doc.set_title\\\", \\\"arguments\\\": {\\\"title\\\": \\\"alpha\\\"}}}\");\n"
               "\tstring chResp = disp.handleMcpJSON(\"{\\\"jsonrpc\\\": \\\"2.0\\\", \\\"id\\\": 4, \\\"method\\\": \\\"tools/call\\\", \\\"params\\\": {\\\"name\\\": \\\"doc.purge\\\", \\\"arguments\\\": {}}}\");\n"
               "\tMap<string, JSONValue>? chObj = JSON.asObject(JSON.parse(chResp));\n"
               "\tJSONValue? chResVal = chObj != null ? chObj[\"result\"] : null;\n"
               "\tMap<string, JSONValue>? chRes = chResVal != null ? JSON.asObject(chResVal) : null;\n"
               "\tJSONValue? tokVal = chRes != null ? chRes[\"confirmationToken\"] : null;\n"
               "\tstring tok = tokVal != null ? (JSON.asString(tokVal) || \"\") : \"\";\n"
               "\tMap<string, JSONValue> pArgs = {\"name\": JSONValue.Text(\"doc.purge\"), \"arguments\": JSONValue.Object(Map<string, JSONValue>()), \"confirmation\": JSONValue.Text(tok)};\n"
               "\tMap<string, JSONValue> pReq = {\"jsonrpc\": JSONValue.Text(\"2.0\"), \"id\": JSONValue.Int(5), \"method\": JSONValue.Text(\"tools/call\"), \"params\": JSONValue.Object(pArgs)};\n"
               "\tstring purgeOk = disp.handleMcpJSON(JSON.stringify(JSONValue.Object(pReq)));\n"
               "\tConsole.print(schemaDirect && CliCatalog.all().length == 2 && CliCatalog.qaEdges().length == 2\n"
               "\t\t&& CliCatalog.cliHelpText().contains(\"doc.set_title\") && CliCatalog.mcpToolsListJSON().contains(\"doc.purge\")\n"
               "\t\t&& listResp.contains(\"\\\"jsonrpc\\\": \\\"2.0\\\"\") && badReq.contains(\"-32602\")\n"
               "\t\t&& okSet.contains(\"\\\"result\\\": \\\"alpha\\\"\") && purgeOk.contains(\"\\\"result\\\": true\")\n"
               "\t\t&& b.title.isEmpty && disp.undoBarriers == 1 && !disp.history.canUndo && disp.revision == 2);\n"
               "}\n")
        res = build(pkg, self.store)
        self.assertEqual(res.diagnostics, [], res.diagnostics)
        self.assertEqual(_run_exe(res.executable).strip(), "true")


if __name__ == "__main__":
    unittest.main()
