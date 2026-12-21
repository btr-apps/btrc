"""Multi-target engine, target selection, `@default`, `@unary(..., cast)`, `{enclosing}`,
`@when` specificity, and Step 12 `.btrd` declarations.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_language_files_targets.py
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_build import ROOT

import sys

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.__main__ import main as cli_main  # noqa: E402
from btrc.build import build  # noqa: E402


MINI_LANG = """@root(Declaration)
language mini;

node Declaration;
node Parameter;
node Statement;

@is(number, floating) @range(-3.4e38, 3.4e38) @precision(24)
type f32;

@is(number, floating) @range(-1.7e308, 1.7e308) @precision(53)
type f64;

@irreducible("name")
Type<T> typeRef<T>(TypeName<T> name);

@irreducible("type name")
Parameter param<T>(Type<T> type, @declares Variable<T> name);

@irreducible("fn name(params, ...) -> result { body ... }")
Declaration func<R>(@declares Function<R> name, Parameter params, Type<R> result, @body Statement body);

@irreducible("return value;") @terminates
Statement ret<T>(@result T value);

@irreducible("name")
T readVar<T>(Variable<T> name);

@irreducible("a + b", precedence = 12)
T add<T : floating>(T a, T b);

@irreducible("(a)")
T group<T>(T a);

@irreducible("-a", precedence = 14)
T neg<T : floating>(T a);

@irreducible("function(arguments, ...)", precedence = 15)
R call<R>(Function<R> function, Arguments arguments);
"""

MINI_IR = """@default
@separator("_q")
@binary("+", precedence = 4, family = "add")
@unary("-", precedence = 2)
@file("; {module}\\n{bindings:\\n}\\n\\n{definitions:\\n\\n}\\n", extension = "ir")
target ir;

@emit("float32")
type f32;

@emit("float64")
type f64;

@emit("{name}: {type}", bind = "bind {enclosing}_qb{n}: {type}")
irreducible param;

@emit("fn {name}({params:, }) -> {result} {{\\n\\t{body:\\n}\\n}}", bindings = "{params.bind:\\n}")
irreducible func;

@emit("ret {value}")
irreducible ret;

@emit("{name}")
irreducible readVar;

@when(T, floating)
@emit("add_flt({a}, {b})")
irreducible add;

@emit("add_any({a}, {b})")
irreducible add;

@emit("{a}")
irreducible group;

@emit("-{a}")
irreducible neg;

@emit("{function}({arguments:, })")
irreducible call;
"""

MINI_IR_COMPANION = """@when(T, f32)
@emit("add_f32({a}, {b})")
irreducible add;
"""

MINI_ALT = """@separator("_k")
@binary("+", precedence = 4, family = "add")
@unary("-", cast, precedence = 2)
@file("// {module}\\n{definitions:\\n\\n}\\n", extension = "alt")
target alt;

@emit("f32")
type f32;

@emit("f64")
type f64;

@emit("{type} {name}")
irreducible param;

@emit("{result} {name}({params:, }) {{ {body: } }}")
irreducible func;

@emit("return {value};")
irreducible ret;

@emit("{name}")
irreducible readVar;

@emit("({T})({a} + {b})")
irreducible add;

@emit("{a}")
irreducible group;

@emit("-{a}")
irreducible neg;

@emit("{function}({arguments:, })")
irreducible call;
"""


class MultiTargetEngine(unittest.TestCase):
    def make_mini(self) -> tuple[Path, Path, Path]:
        tmp = tempfile.TemporaryDirectory(prefix="btrc-target-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        lang, pkg, store = root / "lang", root / "Demo", root / "store"
        (lang / "ir").mkdir(parents=True)
        (lang / "mini.btrd").write_text(MINI_LANG)
        (lang / "ir.btrd").write_text(MINI_IR)
        (lang / "ir" / "spec.btrd").write_text(MINI_IR_COMPANION)
        (lang / "alt.btrd").write_text(MINI_ALT)
        pkg.mkdir()
        (pkg / "package.btrd").write_text("package Demo;\n")
        (pkg / "Math.mini").write_text(
            "fn sum32(f32 a, f32 b) -> f32 {\n\treturn a + b;\n}\n\n"
            "fn sum64(f64 a, f64 b) -> f64 {\n\treturn a + b;\n}\n"
        )
        return lang, pkg, store

    def test_multi_target_coexistence_enclosing_specificity_and_no_cc_needed(self):
        lang, pkg, store = self.make_mini()
        # Building non-C targets needs neither `cc` on PATH nor a `main` entry point.
        with mock.patch.dict(os.environ, {"PATH": ""}):
            r_ir = build(pkg, store, language=lang)
            r_alt = build(pkg, store, language=lang, target="alt")
        self.assertEqual(r_ir.diagnostics, [])
        self.assertEqual(r_alt.diagnostics, [])
        self.assertIsNone(r_ir.executable)
        self.assertEqual(len(r_ir.outputs), 1)
        self.assertEqual(len(r_alt.outputs), 1)
        ir_text = Path(r_ir.outputs[0]).read_text()
        alt_text = Path(r_alt.outputs[0]).read_text()
        # {enclosing} names each enclosing function's symbol in parameter templates.
        self.assertIn("bind Demo_qMath_qsum32_qb0: float32", ir_text)
        self.assertIn("bind Demo_qMath_qsum32_qb1: float32", ir_text)
        self.assertIn("bind Demo_qMath_qsum64_qb0: float64", ir_text)
        # Exact-type @when(T, f32) in companion file beats category @when(T, floating).
        self.assertIn("ret add_f32(a, b)", ir_text)
        self.assertIn("ret add_flt(a, b)", ir_text)
        # Second target has its own output, separator, and cast precedence.
        self.assertIn("f32 Demo_kMath_ksum32(f32 a, f32 b)", alt_text)
        self.assertIn("return (f32)(a + b);", alt_text)
        # Both outputs coexist and no-op rebuilds read zero files for each target.
        r_ir2 = build(pkg, store, language=lang)
        r_alt2 = build(pkg, store, language=lang, target="alt")
        self.assertEqual((r_ir2.files_read, r_ir2.lookups, r_ir2.ran()), (0, 0, []))
        self.assertEqual((r_alt2.files_read, r_alt2.lookups, r_alt2.ran()), (0, 0, []))
        self.assertEqual(r_ir2.outputs, r_ir.outputs)
        self.assertEqual(r_alt2.outputs, r_alt.outputs)
        # Editing one function body re-checks only that function for each target.
        (pkg / "Math.mini").write_text(
            "fn sum32(f32 a, f32 b) -> f32 {\n\treturn b + a;\n}\n\n"
            "fn sum64(f64 a, f64 b) -> f64 {\n\treturn a + b;\n}\n"
        )
        r_ir3 = build(pkg, store, language=lang)
        self.assertEqual(r_ir3.ran(), ["parse Demo.Math", "check Demo.Math.sum32"])
        self.assertIn("ret add_f32(b, a)", Path(r_ir3.outputs[0]).read_text())
        # CLI --target works cleanly.
        rc = cli_main(["build", str(pkg), "--store", str(store), "--language", str(lang), "--target", "alt"])
        self.assertEqual(rc, 0)
        self.assertIn("return (f32)(b + a);", Path(r_alt.outputs[0]).read_text())

    def test_target_separator_validation_is_per_target(self):
        lang, pkg, store = self.make_mini()
        # `a_kb` violates `alt`'s `_k` separator, while `ir` (`_q`) accepts it!
        (pkg / "Math.mini").write_text("fn sum32(f32 a_kb, f32 b) -> f32 {\n\treturn a_kb + b;\n}\n")
        self.assertEqual(build(pkg, store, language=lang, target="ir").diagnostics, [])
        self.assertEqual(build(pkg, store, language=lang, target="alt").diagnostics, [
            "Math.mini:1:14: error E0001: a name can't contain `_k` or end with `_`",
            "Math.mini:2:9: error E0001: a name can't contain `_k` or end with `_`",
        ])

    def test_include_without_header_is_refused(self):
        lang, pkg, store = self.make_mini()
        (lang / "alt.btrd").write_text(MINI_ALT.replace('@emit("f32")\ntype f32;', '@emit("f32") @include("x.h")\ntype f32;'))
        res = build(pkg, store, language=lang, target="alt")
        self.assertEqual(len(res.diagnostics), 1)
        self.assertIn("alt uses @include without @header", res.diagnostics[0])

    def test_unary_without_cast_does_not_force_cast_parentheses(self):
        lang, pkg, store = self.make_mini()
        # `@tag(0) {value}` in a target without `cast` on `@unary` should not parenthesize `{a} + {b}` as a cast operand.
        (lang / "ir.btrd").write_text(MINI_IR.replace('@emit("ret {value}")', '@emit("@ret(0) {value}")'))
        res = build(pkg, store, language=lang, target="ir")
        self.assertEqual(res.diagnostics, [])
        self.assertIn("@ret(0) add_f32(a, b)", Path(res.outputs[0]).read_text())

    def test_alias_arity_and_components_misuse_is_refused(self):
        for bad, expected in (
                ('@alias("Missing") type bad;\n', "@alias target 'Missing' isn't a valid declared type"),
                ('@alias("f32") @is(value) type bad;\n', "@alias on a type takes one type string"),
                ('@components(0) type Bad<T>;\n', "@components on a type takes one positive whole number"),
                ('@components(2) type Bad;\n', "@components on a type takes one positive whole number"),
                ('@irreducible("mk(x)") @arity(x, 2)\nf32 mk(f32 x);\n', "@arity names a repeating parameter"),
                ('@irreducible("mk(x, ...)") @arity(x, 0)\nf32 mk(f32 x);\n', "@arity names a repeating parameter"),
                ('@irreducible("get v.f") @components("xy", "rgb")\nf32 getLane(f32 v, @memberOf(v) Field<f32> f, @components Number i);\n',
                 "@components takes equal-length component alphabets"),
                ('@irreducible("get v.f")\nf32 getLane(f32 v, @memberOf(v) Field<f32> f, @components Number i);\n',
                 "@components on a parameter goes on a @components feature")):
            with self.subTest(expected):
                lang, pkg, store = self.make_mini()
                (lang / "mini.btrd").write_text(MINI_LANG + "\n" + bad)
                res = build(pkg, store, language=lang, target="ir")
                self.assertEqual(len(res.diagnostics), 1)
                self.assertIn(expected, res.diagnostics[0])

    def test_partial_target_allows_missing_templates_and_reports_e0143(self):
        lang, pkg, store = self.make_mini()
        partial_t = MINI_ALT.replace('@separator("_k")', '@partial\n@separator("_k")').replace(
            '@emit("f64")\ntype f64;\n', "")
        (lang / "alt.btrd").write_text(partial_t)
        # Using f64 fails cleanly at the exact source token with E0143; removing sum64 builds cleanly.
        bad = build(pkg, store, language=lang, target="alt")
        self.assertEqual(len(bad.diagnostics), 1)
        self.assertIn("error E0143: target 'alt' doesn't support type 'f64'", bad.diagnostics[0])
        (pkg / "Math.mini").write_text("fn sum32(f32 a, f32 b) -> f32 {\n\treturn a + b;\n}\n")
        ok = build(pkg, store, language=lang, target="alt")
        self.assertEqual(ok.diagnostics, [])
        self.assertIn("f32 Demo_kMath_ksum32(f32 a, f32 b)", Path(ok.outputs[0]).read_text())

    def test_custom_binary_targets_drive_encoder_in_words_and_bitstream_modes(self):
        # A tiny standalone non-btrc binary target works in both `words` and `bitstream` modes with zero Python changes.
        lang, pkg, store = self.make_mini()
        (pkg / "Math.mini").write_text("fn sum32(f32 a, f32 b) -> f32 {\n\treturn a + b;\n}\n")
        (lang / "binw.btrd").write_text(
            '@partial\n@format(words)\n@separator("_q")\n'
            '@file("(cfg (word_header 16 1) (id_base 1) (sec_const 2) (term 11 12) '
            '(tpl fn_begin (ins 13 $ret $fn 0 $fnt)) (tpl fn_param (ins 14 $pt $pn)) (tpl fn_end (ins 15)) '
            '(tpl label (ins 6 $lbl)) (tpl ret_void (ins 11)) (tpl ret_val (ins 12 $val)))\\n'
            '(raw 0xCAFEBABE $bound)\\n(once t_f32 1 (ins 20 %t_f32))\\n{definitions:\\n}\\n", extension = "wbin")\n'
            'target binw;\n'
            '@emit("%t_f32") type f32;\n'
            '@emit("(%t_f32 %p_{name})") irreducible param;\n'
            '@emit("(proc 3 %t_f32 %fn_{name} %ft ({params: }) {body:\\n})") irreducible func;\n'
            '@emit("(retv {value})") irreducible ret;\n'
            '@emit("%p_{name}") irreducible readVar;\n'
            '@emit("(res 30 %t_f32 {a} {b})") irreducible add;\n'
            '@emit("{a}") irreducible group;\n'
            '@emit("(res 31 %t_f32 {a})") irreducible neg;\n'
            '@emit("(res 16 %t_f32 %fn_{function} {arguments: })") irreducible call;\n'
        )
        (lang / "binb.btrd").write_text(
            '@partial\n@format(bitstream)\n@separator("_q")\n'
            '@file("(cfg (bit_cfg 2 1 0 3 8 4 6))\\n{definitions:\\n}\\n'
            '(container (word_tag \\"TINY\\") (word 1) (word_total) (word_parts) (part_offsets) '
            '(part \\"DATA\\" (raw 0x11223344) (sub 8 3 (emit_sec 1))))\\n", extension = "bbin")\n'
            'target binb;\n'
            '@emit("1") type f32;\n'
            '@emit("1") irreducible param;\n'
            '@emit("(sec 1 (rec 5 ascii:\\"{name}\\"))") irreducible func;\n'
            '@emit("") irreducible ret;\n'
            '@emit("") irreducible readVar;\n'
            '@emit("") irreducible add;\n'
            '@emit("") irreducible group;\n'
            '@emit("") irreducible neg;\n'
            '@emit("") irreducible call;\n'
        )
        rw = build(pkg, store, language=lang, target="binw")
        rb = build(pkg, store, language=lang, target="binb")
        self.assertEqual(rw.diagnostics, [])
        self.assertEqual(rb.diagnostics, [])
        wbytes, bbytes = Path(rw.outputs[0]).read_bytes(), Path(rb.outputs[0]).read_bytes()
        self.assertEqual(int.from_bytes(wbytes[:4], "little"), 0xCAFEBABE)
        self.assertEqual(bbytes[:4], b"TINY")
        self.assertIn(b"DATA", bbytes)
        # Malformed S-expression, trailing garbage, and short forms report E0900 cleanly instead of crashing.
        for broken, substr in (("(res 30", "unclosed '('"), ('(res 30 %t_f32 {a} {b}) \\"', "unexpected token"),
                               ("(proc)", "encoder failed")):
            with self.subTest(broken=broken):
                lang_b, pkg_b, store_b = self.make_mini()
                (pkg_b / "Math.mini").write_text("fn sum32(f32 a, f32 b) -> f32 {\n\treturn a + b;\n}\n")
                tpl = (
                    '@partial\n@format(words)\n@separator("_q")\n'
                    '@file("(cfg (word_header 16 1) (id_base 1) (sec_const 2) (term 11 12) '
                    '(tpl fn_begin (ins 13 $ret $fn 0 $fnt)) (tpl fn_param (ins 14 $pt $pn)) (tpl fn_end (ins 15)) '
                    '(tpl label (ins 6 $lbl)) (tpl ret_void (ins 11)) (tpl ret_val (ins 12 $val)))\\n'
                    '(raw 0xCAFEBABE $bound)\\n(once t_f32 1 (ins 20 %t_f32))\\n{definitions:\\n}\\n", extension = "wbin")\n'
                    'target binw;\n@emit("%t_f32") type f32;\n@emit("(%t_f32 %p_{name})") irreducible param;\n'
                    '@emit("(proc 3 %t_f32 %fn_{name} %ft ({params: }) {body:\\n})") irreducible func;\n'
                    '@emit("(retv {value})") irreducible ret;\n@emit("%p_{name}") irreducible readVar;\n'
                    '@emit("(res 30 %t_f32 {a} {b})") irreducible add;\n@emit("{a}") irreducible group;\n'
                    '@emit("(res 31 %t_f32 {a})") irreducible neg;\n'
                    '@emit("(res 16 %t_f32 %fn_{function} {arguments: })") irreducible call;\n'
                )
                (lang_b / "binw.btrd").write_text(
                    tpl.replace("(proc 3 %t_f32 %fn_{name} %ft ({params: }) {body:\\n})", "(proc)")
                    if broken == "(proc)" else tpl.replace("(res 30 %t_f32 {a} {b})", broken)
                )
                bad = build(pkg_b, store_b, language=lang_b, target="binw")
                self.assertEqual(len(bad.diagnostics), 1)
                self.assertIn(substr, bad.diagnostics[0])

    def test_default_target_switch_preserves_prior_outputs_and_loads_target_once(self):
        from btrc import jobs, templates
        lang, pkg, store = self.make_mini()
        calls = []
        orig_load = templates.load
        with mock.patch.object(templates, "load", side_effect=lambda l, n="": (calls.append(n), orig_load(l, n))[1]):
            r1 = build(pkg, store, jobs=1, language=lang)
        self.assertEqual(r1.diagnostics, [])
        self.assertEqual(len(calls), 1, f"templates.load ran {calls!r} instead of once")
        old_out = Path(r1.outputs[0])
        self.assertTrue(old_out.exists())
        # Moving @default from ir to alt must NOT delete build/ir outputs.
        (lang / "ir.btrd").write_text(MINI_IR.replace("@default\n", ""))
        (lang / "alt.btrd").write_text("@default\n" + MINI_ALT)
        r2 = build(pkg, store, jobs=1, language=lang)
        self.assertEqual(r2.diagnostics, [])
        self.assertTrue(old_out.exists(), "switching @default deleted previous target's output")
        self.assertTrue(Path(r2.outputs[0]).exists())

    def test_non_c_dependency_error_and_root_helper_dedup_and_format_string_misuse(self):
        lang, pkg, store = self.make_mini()
        # Non-C build with string @format("words") reports clean E0003 instead of StopIteration.
        (lang / "badstr.btrd").write_text(
            '@partial\n@format("words")\n@separator("_q")\n@file("{definitions:\\n}", extension = "x")\n'
            'target badstr;\n@emit("1") type f32;\n'
        )
        r_fmt = build(pkg, store, language=lang, target="badstr")
        self.assertEqual(len(r_fmt.diagnostics), 1)
        self.assertIn("@format takes 'words' or 'bitstream'", r_fmt.diagnostics[0])
        # Non-C build with syntax error in an imported non-prelude dependency package reports the error (not silent OK).
        root = pkg.parent
        dep = root / "Dep"
        dep.mkdir()
        (dep / "package.btrd").write_text("package Dep;\n")
        (dep / "Bad.btrc").write_text("public f32 broken( { }\n")
        shader = root / "App"
        shader.mkdir()
        (shader / "package.btrd").write_text(f'package App;\n@path("{dep}")\ndependency Dep;\n')
        (shader / "Main.btrc").write_text("import Dep.Bad;\n@gpu(compute) public void k() {}\n")
        r_dep = build(shader, store, target="metal")
        self.assertGreaterEqual(len(r_dep.diagnostics), 1)
        self.assertTrue(any("Bad.btrc" in d for d in r_dep.diagnostics), r_dep.diagnostics)
        # Error in a root helper called by another root module is reported once (no duplicates).
        (dep / "Bad.btrc").write_text("public f32 ok(f32 x) { return x; }\n")
        (shader / "Helper.btrc").write_text("public f32 bad(f32 x) { return missing; }\n")
        (shader / "Main.btrc").write_text(
            "import App.Helper;\n@gpu(compute) public void k(f32 x) { f32 y = bad(x); }\n")
        r_dup = build(shader, store, target="metal")
        self.assertEqual(len(r_dup.diagnostics), len(set(r_dup.diagnostics)), r_dup.diagnostics)
        self.assertGreaterEqual(len(r_dup.diagnostics), 1)
        # @prelude syntax error and unknown import on non-C builds report clean diagnostics (no TypeError / silent drop).
        pre = root / "BadPre"
        pre.mkdir()
        (pre / "package.btrd").write_text("@prelude\npackage BadPre;\n")
        (pre / "Broken.btrc").write_text("public f32 bad( { }\n")
        app2 = root / "App2"
        app2.mkdir()
        (app2 / "package.btrd").write_text(f'package App2;\n@path("{pre}")\ndependency BadPre;\n')
        (app2 / "Main.btrc").write_text("@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = 1.0; }\n")
        r_psyn = build(app2, store, target="metal")
        self.assertGreaterEqual(len(r_psyn.diagnostics), 1)
        self.assertTrue(any("Broken.btrc" in d for d in r_psyn.diagnostics), r_psyn.diagnostics)
        (pre / "Broken.btrc").write_text("import Missing.Pkg;\npublic f32 helper(f32 x) { return x; }\n")
        (app2 / "Main.btrc").write_text("@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = helper(1.0); }\n")
        r_pimp = build(app2, store, target="metal")
        self.assertEqual(r_pimp.outputs, ())
        self.assertTrue(any("error E0112" in d and "Missing.Pkg" in d for d in r_pimp.diagnostics), r_pimp.diagnostics)

    def test_default_and_explicit_target_share_cache_and_run_rejects_non_executable(self):
        lang, pkg, store = self.make_mini()
        r1 = build(pkg, store, language=lang)
        r2 = build(pkg, store, language=lang, target="ir")
        self.assertEqual(r1.diagnostics, [])
        self.assertEqual(r2.diagnostics, [])
        self.assertEqual((r2.files_read, r2.lookups, r2.ran()), (0, 0, []))
        # `btrc run` on a non-executable target fails cleanly with exit code 1.
        rc = cli_main(["run", str(pkg), "--store", str(store), "--language", str(lang), "--target", "ir"])
        self.assertEqual(rc, 1)

    def test_format_probe_conflict_and_nested_alias_misuse_refused(self):
        lang, pkg, store = self.make_mini()
        (lang / "badfmt.btrd").write_text(
            '@partial\n@format(words)\n@probe("int main(){return 0;}")\n@separator("_q")\n'
            '@file("{definitions:\\n}", extension = "x")\ntarget badfmt;\n@emit("1") type f32;\n'
        )
        res = build(pkg, store, language=lang, target="badfmt")
        self.assertEqual(len(res.diagnostics), 1)
        self.assertIn("can't combine @format with @probe", res.diagnostics[0])
        lang2, pkg2, store2 = self.make_mini()
        (lang2 / "mini.btrd").write_text(MINI_LANG + '\n@alias("f32") type a1;\n@alias("a1") type a2;\n')
        res2 = build(pkg2, store2, language=lang2, target="ir")
        self.assertEqual(len(res2.diagnostics), 1)
        self.assertIn("@alias target 'a1' isn't a valid declared type", res2.diagnostics[0])
        # @when on a plain non-generic @partial scalar type is rejected cleanly.
        (lang / "badwhen.btrd").write_text(
            '@partial\n@separator("_q")\n@file("{definitions:\\n}", extension = "x")\n'
            'target badwhen;\n@when(T, f32) @partial type f32;\n'
        )
        res3 = build(pkg, store, language=lang, target="badwhen")
        self.assertEqual(len(res3.diagnostics), 1)
        self.assertIn("@when goes on a template of an irreducible feature or of a generic type", res3.diagnostics[0])


if __name__ == "__main__":
    unittest.main()
