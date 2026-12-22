"""Step 14 C11/ObjC declarator validator, macro invalidation, cast-graph O(N), and live SDK tests."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from btrc import bind_c, bind_classify, conventions, jobs as bjobs

ROOT = Path(__file__).resolve().parent.parent


class BindingCDeclAndPerfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = bjobs.language({"language": str(ROOT / "spec"), "identity": "bind-c-decl-test"})
        cls.surf = conventions.load_surface(loaded)
        cls.convs = conventions.load_conventions(loaded)
        cls.tr = {n: (t.lowest, t.highest) for n, t in loaded.types.items()
                  if t.lowest is not None and t.highest is not None and t.mantissa is None}
        cls.res = frozenset(loaded.keywords | set(loaded.types) | set(loaded.aliases)
                            | set(loaded.prelude) | set(loaded.generic))
        cls.byt = frozenset(n for n, (lo, hi) in cls.tr.items() if lo >= -128 and hi <= 255)
        cls.ints = frozenset(cls.tr)
        cls.sigs = frozenset(n for n, (lo, _) in cls.tr.items() if lo < 0)

    def _classify(self, conv_name: str, hdr: str, syms: list[str], fname: str = "t.h"):
        r = bind_c.CReader(self.convs[conv_name], type_ranges=self.tr)
        r.read_text(hdr)
        return r, bind_classify.Classifier(
            "Mod.T", self.convs[conv_name], self.surf, r.unit, self.res, {},
            self.byt, self.ints, self.sigs, self.tr).classify_all(syms, [(fname, False)])

    def test_shadowed_known_types_bare_qualifiers_and_c11_validator_soundness(self) -> None:
        for cn, hdr in (
            # Shadowed known scalar/handle types inside failed macro parens must be poisoned.
            ("windows", "typedef int MY_ATTR (*DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (const *DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (*DWORD)[4];\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (*DWORD)(void);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (DWORD)[4];\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ALIGN(16, DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (, DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (DWORD, );\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (const (DWORD) * const);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(const *DWORD));\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (16, _Atomic(DWORD));\nvoid f(DWORD x);\n"),
            ("apple", "typedef int MY_ATTR (*size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef int MY_ATTR (const *size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef int MY_ALIGN(16, size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef int MY_ATTR (*CFIndex);\nvoid f(CFIndex x);\n"),
            ("apple", "typedef const struct __CFString *CFStringRef;\ntypedef int MY_ATTR (*CFStringRef)(int);\nvoid f(CFStringRef x);\n"),
            ("windows", "typedef void *HANDLE;\ntypedef int MY_ATTR (*HANDLE)[4];\nvoid f(HANDLE x);\n"),
            # Bare ObjC qualifiers must not swallow following `(...)`.
            ("apple", "typedef void __strong (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __weak (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __unsafe_unretained (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __autoreleasing (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __kindof (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void NS_NOESCAPE (^CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            # C11 §6.7.2.4p3 `_Atomic`, duplicate specifiers, non-ObjC `<...>`, nested failed macros.
            ("windows", "typedef int MY_ATTR (_Atomic(int) int HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (struct Foo int HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(_Atomic(int)), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(const int), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(int [4]), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(int * const), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int, size_t < HANDLE >);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*MY_ATTR)(size_t < HANDLE >);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (a, HANDLE < b >);\nvoid f(HANDLE h);\n"),
            ("apple", "typedef int MY_ATTR (int, size_t < CFBadRef >);\nvoid f(CFBadRef p);\n"),
            ("windows", "typedef int MY_ATTR (16, MY_WRAP(int, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (MY_WRAP(void *, HANDLE));\nvoid f(HANDLE h);\n"),
        ):
            with self.assertRaises(conventions.BindingError, msg=f"{cn}: {hdr}"):
                self._classify(cn, hdr, ["f"])
        # Bare qualifier before parenthesized typedef / pointer out-param / fnptr param.
        r_str = bind_c.CReader(self.convs["apple"], type_ranges=self.tr)
        r_str.read_text("typedef int __strong (CFBadRef);\n")
        self.assertEqual((r_str.unit.types["CFBadRef"].kind, r_str.unit.types["CFBadRef"].target.raw),
                         ("type_alias", "int"))
        r_out = bind_c.CReader(self.convs["apple"], type_ranges=self.tr)
        r_out.read_text(
            "void f(NSString * __autoreleasing (*outError));\n"
            "void foo(NS_NOESCAPE (void (^cb)(int)));\n"
            "void bar(NSString * __strong (*cb)(void));\n"
        )
        self.assertEqual(r_out.unit.functions["f"].params[0].type.pointers, 2)
        self.assertEqual(len(r_out.unit.functions["foo"].params), 1)
        self.assertIsNotNone(r_out.unit.functions["bar"].params[0].type.fn_ptr)
        # Valid C11 parenthesized declarators and nested ObjC `>>` generics must not poison siblings.
        for hdr in (
            "typedef void MY_ATTR MyCb(int (a), HANDLE h);\nvoid f(HANDLE h);\n",
            "typedef void MY_ATTR MyCb(int (a)[4], HANDLE h);\nvoid f(HANDLE h);\n",
            "typedef void MY_ATTR MyCb(void (*(int))(int), HANDLE h);\nvoid f(HANDLE h);\n",
        ):
            self._classify("windows", hdr, ["f"])
        r_gg = bind_c.CReader(self.convs["apple"], type_ranges=self.tr)
        r_gg.read_text(
            "@class NSArray, NSString;\n"
            "typedef void MyArrHandler(NSArray<NSString *> *items);\n"
            "typedef void (^Block)(NSDictionary<NSString *, id<NSSecureCoding>> *dict, NSError *error);\n"
        )
        self.assertEqual(r_gg.unit.types["MyArrHandler"].kind, "callable_sig")
        self.assertEqual(r_gg.unit.types["Block"].kind, "callable_sig")
        for nm in ("NSArray", "NSString", "NSDictionary", "NSError"):
            self.assertNotIn(nm, r_gg.unit.types)

    def test_macro_invalidation_downstream_replay_and_scalar_to_unknown_purge(self) -> None:
        for src in (
            "#define K (DWORD)-1\ntypedef int MY_ATTR (*DWORD);\nenum E { EV = K };\n",
            "typedef uint8_t MY_T;\ntypedef MY_T DWORD;\n#define K (DWORD)-1\ntypedef int MY_ATTR (*MY_T);\nenum E { EV = K };\n",
            "#define K (LONG)-1\n#undef K\ntypedef uint8_t LONG;\nenum E { EV = K };\n",
            "#define K (LONG)-1\n#define K(x) ((x)+1)\ntypedef uint8_t LONG;\nenum E { EV = K };\n",
            "#define K (LONG)-1\n#define K\ntypedef uint8_t LONG;\nenum E { EV = K };\n",
            "#define A (LONG)-1\n#define K (A + 1)\n#undef A\ntypedef uint8_t LONG;\nenum E { EV = K };\n",
            "#define K1 (LONG)-1\n#define K (K1 + 1)\n#define K1 SOME_CALL()\ntypedef int *LONG;\nenum E { EV = K };\n",
            "typedef uint8_t MY_T;\ntypedef HANDLE MY_T;\n#define K (MY_T)-1\nenum E { EV = K };\n",
            "typedef uint8_t MY_T;\ntypedef MY_T DWORD;\n#define K (DWORD)-1\ntypedef HANDLE MY_T;\nenum E { EV = K };\n",
            "typedef uint32_t MY_T;\ntypedef MY_T DWORD;\n#define K (DWORD)-1\ntypedef HANDLE MY_T;\nenum E { EV = K };\n",
        ):
            r = bind_c.CReader(self.convs["windows"], type_ranges=self.tr)
            r.read_text(src)
            self.assertNotIn("K", r.unit.consts, src)
            self.assertTrue(r.unit.tags["E"].eval_failed, src)
        for src, kname, exp in (
            ("#define K1 (LONG)-1\nstatic const int K1 = 7;\ntypedef uint8_t LONG;\n", "K1", "7"),
            ("#define K1 (LONG)-1\n#define K2 (K1 + 1)\n#define K1 42\ntypedef uint8_t LONG;\nenum E { EV = K2 };\n", "EV", "43"),
            ("#define K3 (K2 + 1)\n#define K2 (K1 + 1)\n#define K1 (LONG)-1\n#define K2 10\ntypedef uint8_t LONG;\nenum E { EV = K3 };\n", "EV", "11"),
        ):
            r = bind_c.CReader(self.convs["windows"], type_ranges=self.tr)
            r.read_text(src)
            self.assertEqual(r.unit.consts[kname].value, exp, src)

    def test_recursion_guards_linear_scaling_and_live_macos_sdks(self) -> None:
        # Deeply nested inputs must never trigger RecursionError / E0900.
        for src in (
            "typedef int " + "(" * 1500 + "x" + ")" * 1500 + ";\n",
            "typedef void (*f)(" + "NSArray<" * 600 + "int" + " >" * 600 + " *x);\n",
            "typedef void f(" + "_Atomic(" * 1200 + "int" + ")" * 1200 + ");\n",
            "typedef void f(int " + "(*" * 1200 + "p" + ")" * 1200 + ");\n",
            "typedef int MY_ATTR " + "(" * 1200 + "16" + ")" * 1200 + ";\n",
            "void f(" + "void (*a)(" * 1200 + "int x" + ")" * 1200 + ");\n",
            "#if " + "(" * 1500 + "1" + ")" * 1500 + "\nint x;\n#endif\n",
            "#if " + "!" * 1500 + "1\nint x;\n#endif\n",
        ):
            r = bind_c.CReader(self.convs["apple"], type_ranges=self.tr)
            r.read_text(src)
        # Adversarial O(N) scaling guards (no cubic/quadratic blowup).
        nested = "16"
        for k in range(200):
            nested = f"int a, int (*p{k})({nested})"
        for label, src in (
            ("unk_chain_500", "\n".join(f"typedef T_{i+1} T_{i};" for i in range(500)) + "\ntypedef int *T_500;\n"),
            ("ptr_chain_800", "\n".join(f"typedef P_{i+1} *P_{i};" for i in range(800)) + "\n"),
            ("nested_fail_200", f"typedef void MY_ATTR ({nested});\n"),
            ("wide_params_8000", "typedef void f(" + ", ".join(["int"] * 8000) + ");\n"),
            ("proto_2000", "#define A (LONG)-1\n" + "\n".join(f"typedef int T_{i};" for i in range(2000))
             + "\n" + "\n".join(f"int f_{i}(int x);" for i in range(2000)) + "\n"),
        ):
            t0 = time.monotonic()
            r = bind_c.CReader(self.convs["windows"], type_ranges=self.tr)
            r.read_text(src)
            self.assertLess(time.monotonic() - t0, 0.5, label)
        # Live macOS SDK cleanliness: dispatch, NSException, Metal, AppKit, CoreGraphics.
        if sys.platform == "darwin" and os.environ.get("SDKROOT"):
            with tempfile.TemporaryDirectory() as td:
                for nm, hdr, syms, clean in (
                    ("disp", "#include <dispatch/dispatch.h>\nstatic inline size_t my_buf_fn(const uint8_t *buffer, size_t size) { return size; }\n",
                     ["my_buf_fn"], ("buffer", "size", "offset", "region")),
                    ("nsex", "#include <Foundation/NSException.h>\n",
                     ["NSException.reason"], ("NSException", "exception")),
                    ("metal", "#include <Metal/Metal.h>\n",
                     ["MTLBinaryArchive.addComputePipelineFunctionsWithDescriptor:error:"],
                     ("NSError", "MTLRenderPipelineState", "MTLComputePipelineState")),
                    ("appkit", "#include <AppKit/NSCollectionViewCompositionalLayout.h>\n",
                     [], ("NSArray",)),
                    ("cg", "#include <CoreGraphics/CGPattern.h>\n", [], ("info", "context")),
                ):
                    hp = Path(td) / f"{nm}.h"
                    hp.write_text(hdr)
                    r = bind_c.CReader(self.convs["apple"], [Path(td)], type_ranges=self.tr)
                    r.read_header(f"{nm}.h", hp, 2, False)
                    for fb in clean:
                        self.assertFalse(fb in r.unit.types and r.unit.types[fb].kind == "unbindable", (nm, fb))
                    if syms:
                        bind_classify.Classifier(
                            f"M.{nm}", self.convs["apple"], self.surf, r.unit, self.res, {},
                            self.byt, self.ints, self.sigs, self.tr).classify_all(syms, [(f"{nm}.h", False)])


if __name__ == "__main__":
    unittest.main()
