"""The binder's preprocessor against the real one: the lines of a header that count, and the macros after them."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import bind_c, bind_pp, bind_scan, conventions, loader  # noqa: E402

CLANG = shutil.which("clang") or ""
TRIPLES = {"linux": "x86_64-linux-gnu", "windows": "x86_64-windows-gnu", "android": "aarch64-linux-android28",
           "web": "wasm32-wasi"}
if sys.platform == "darwin":
    TRIPLES.update(macos="arm64-apple-macosx14.0", ios="arm64-apple-ios17.0")
# What the tables have for the reader's own use or, the last two, from zig, the compiler for Windows.
OURS = ("__is_target_", "__has_ext", "_Pragma", "__clang_minor__", "_WIN32_WINNT", "__MSVCRT_VERSION__")
# What depends on the flags or the exact version of a compiler, and isn't in the tables.
FLAGS = re.compile(r"__(NO_INLINE|NO_MATH_ERRNO|PIC|PIE|pic|pie|VERSION|(clang|wasm)_\w+)__|__GCC_HAVE_DWARF2_CFI_ASM")


@unittest.skipUnless(CLANG and "version 21." in subprocess.run([CLANG, "--version"], capture_output=True, text=True).stdout,
                     "the tables have what clang 21 defines and answers")
class Preprocessor(unittest.TestCase):
    """The binder decides a condition without a C compiler and as one does."""

    @classmethod
    def setUpClass(cls):
        cls.language = loader.load(ROOT / "spec")
        cls.conventions = conventions.load_conventions(cls.language)

    def reader(self, target: str, *folders: Path) -> bind_pp.Preprocessor:
        family = {"macos": "apple", "ios": "apple", "windows": "windows"}.get(target, "posix")
        return bind_pp.Preprocessor(
            self.conventions[family].compiled_for(self.language.targets[target].target, []), folders, folders)

    def clang(self, target: str, source: str, *flags: str) -> str:
        compiler, own = ("/usr/bin/clang", {}) if "apple" in TRIPLES[target] else (
            CLANG, {**os.environ, "NIX_HARDENING_ENABLE": ""})  # Apple's clang knows more than LLVM's
        return subprocess.run([compiler, "-target", TRIPLES[target], "-std=c11", "-pedantic-errors", "-w", "-x", "c",
                               "-E", *flags, "-"], input=source, capture_output=True, encoding="utf-8", errors="replace",
                              check=True, env=own).stdout

    def macros(self, reader: bind_pp.Preprocessor) -> dict[str, tuple]:
        return {name: (parameters, body) for name, (parameters, body, *_) in reader.macros.items() if not callable(parameters)}

    def test_a_compiler_defines_what_the_table_of_its_target_says(self):
        for target in TRIPLES:
            table, says = self.macros(self.reader(target)), self.reader(target)
            says.macros.clear()
            says.text(self.clang(target, "", "-dM"))
            found = self.macros(says)
            for name, macro in table.items():
                if macro[1] != [name] and not name.startswith(OURS):
                    self.assertEqual(found.get(name), macro, f"{name} for {target}")
            if target not in ("macos", "ios"):  # each Xcode has a few more
                self.assertEqual([], [name for name in found.keys() - table.keys() if not FLAGS.fullmatch(name)], target)

    def test_a_compiler_answers_what_the_lists_of_the_conventions_say(self):
        for target in TRIPLES:
            reader = self.reader(target)
            asks = [f"{ask}({name})" for ask in ("__has_attribute", "__has_builtin", "__has_feature")
                    for name in (*reader.conv.syntax[ask.strip("_")], "no_such_name")]
            asks += [f"__is_target_{ask}" for ask in ("os(macos)", "os(ios)", "vendor(apple)")]
            source = "".join(f"#if {ask}\nyes({i})\n#endif\n" for i, ask in enumerate(asks))
            says = {int(number) for number in re.findall(r"yes\((\d+)\)", self.clang(target, source, "-P"))}
            reader.text(source)
            found = {int(tok) for tok in reader.toks if tok.isdigit()}
            self.assertEqual([], [asks[i] for i in sorted(says ^ found)], target)

    def test_the_lines_that_count_are_the_ones_the_compiler_reads(self):
        source = (
            '#define JOIN_(a, b) a ## b\n#define JOIN(a, b) JOIN_(a, b)\n#define TEXT(x) #x\n'
            '#define PICK(a, b, c, n, ...) n\n#define COUNT(...) PICK(__VA_ARGS__, 3, 2, 1)\n#define SELF (SELF + 1)\n'
            '#define REST(a, b...) (a, b)\n#define MORE(a, ...) (a, ## __VA_ARGS__)\nint more MORE(REST(1, 2), REST(3, 4, 5));\n'
            '#define IF_0(x)\n#define IF_1(x) x\n#define IF_HAS(what) JOIN(IF_, __has_attribute(what))(__attribute__((what)))\n'
            'IF_HAS(unused) int known;\nIF_HAS(no_such_name) int unknown;\n'
            '#define EMPTY\n#define NAMED(x) JOIN(x, _named) EMPTY\n#define LATER NAMED\n#define NEXT <next.h>\n'
            '#if defined JOIN && !defined(NOTHING) && COUNT(a, (b, c)) == 2\nint JOIN(a, 1) = SELF;\n#endif\n'
            '#if \'a\' == 97 && L\'\\xff\' == 255 && \'\\xff\' < 0\nint chars;\n#elif 1\nint other;\n#endif\n'
            '#if (-1 > 0u) && (1 ? -1 : 0u) > 0 && 0x7fffffffffffffff + 1u > 0 && ~0 == -1\nint wide;\n#endif\n'
            '#if 0\n#if 1 / 0\nint never;\n#endif\n#else\nconst char *text = TEXT(a "b\\n" c);\n#endif\n'
            'int LATER (one)\n, NAMED\n(two), LATER;\n#undef COUNT\n#ifdef COUNT\nint counted;\n#endif\n'
            '#include "once.h"\n#include "once.h"\n#include NEXT\n'
            '#if __has_include("once.h") && !__has_include(<none.h>)\nint has;\n#endif\n')
        with tempfile.TemporaryDirectory() as folder:
            first, second = folders = [Path(folder).resolve() / name for name in ("first", "second")]
            for path, text in ((first / "once.h", "#pragma once\nint once;\n"), (second / "next.h", "int second;\n"),
                               (first / "next.h", "int first;\n#if __has_include_next(<next.h>)\n#include_next <next.h>\n#endif\n")):
                path.parent.mkdir(exist_ok=True)
                path.write_text(text)
            for target in TRIPLES:
                reader = self.reader(target, *folders)
                reader.text(source)
                says = self.clang(target, source, "-P", "-iquote", folders[0], *(f"-I{each}" for each in folders))
                self.assertEqual(" ".join(bind_scan.C_TOKEN.findall(says)).replace(" ;", ";"),
                                 " ".join(reader.toks).replace(" ;", ";").replace(";;", ";"), target)

    def test_a_condition_that_cannot_be_decided_is_an_error(self):
        for condition in ("1 +", "UNKNOWN(1)", "1 / 0", '"text"'):
            with self.assertRaisesRegex(conventions.BindingError, re.escape(f"cannot decide '#if {condition}'")):
                self.reader("linux").text(f"#if {condition}\nint a;\n#endif\n")

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("SDKROOT"), "reads the headers of macOS")
    def test_the_macros_after_a_header_are_the_ones_the_compiler_has(self):
        """Except for what depends on the compiler's own headers, which only the compiler has."""
        for header in ("stdio.h", "sys/socket.h", "CoreFoundation/CoreFoundation.h", "Metal/Metal.h"):
            reader, says = self.reader("macos"), self.reader("macos")
            reader.read(header, bind_scan.resolve_header(header, True, [], conv=reader.conv))
            lines, own = self.clang("macos", f"#include <{header}>\n", "-dD", "-isysroot", os.environ["SDKROOT"]), True
            brought = {name for name, macro in reader.macros.items()
                       if macro[2] in ("ptrcheck.h", "stddef.h", "float.h")} | {
                "__ptrauth_cf_objc_isa_pointer", "__array_decay_dicards_count_in_parameters", "__unsafe_late_const"}
            for line in lines.splitlines():
                if line.startswith("# "):
                    own = "/lib/clang/" in line or '"/' not in line
                elif line.startswith(("#define ", "#undef ")):
                    says.text(line)
                    brought |= {re.findall(r"\w+", line)[1]} if own else set()
            found, says = self.macros(reader), self.macros(says)
            self.assertEqual({}, {name: (says.get(name), found.get(name)) for name in (says.keys() | found.keys()) - brought
                                  if says.get(name) != found.get(name)}, header)


class ValuesOfMacros(unittest.TestCase):
    """A macro that is a constant is worked out once, and that changes nothing."""

    SOURCE = (
        "#define ONE 1\n#define TWO (ONE + 1)\n#define FOUR (TWO * 2)\nenum { FIRST = FOUR };\n"
        "#undef ONE\n#define ONE 5\nenum { SECOND = FOUR };\n#define TWO_ TWO\n#undef TWO\n#define TWO (7)\n"
        "enum { THIRD = FOUR, FOURTH = TWO_ };\n"
        "#define LARGEST (0xffffffff)\n#define NEXT (LARGEST + 1)\n#define LOWEST (-2147483647 - 1)\n#define FAR (1LL)\n"
        "enum { WRAPS = NEXT, AGAIN = NEXT + 3, BELOW = LOWEST < 0, IS_FAR = (FAR << 40) > 0, LESS = (TWO - 9) * 2 };\n"
        "#if NEXT\nenum { WIDE = 1 };\n#endif\n"  # a condition works with 64 bits
        "#define SUM (1) + (2)\nenum { SUMS = SUM * 2, SUMS_AGAIN = SUM * 2 };\n"
        "#define TEXT_(x) #x\n#define TEXT(x) TEXT_(x)\n#define HEX (0x10)\nenum { SIXTEEN = HEX };\n")
    WORTH = {"FIRST": 4, "SECOND": 12, "THIRD": 14, "FOURTH": 7, "WRAPS": 0, "AGAIN": 3, "BELOW": 1, "IS_FAR": 1,
             "LESS": -4, "WIDE": 1, "SUMS": 5, "SUMS_AGAIN": 5, "SIXTEEN": 16}

    def test_a_value_lasts_until_a_macro_that_it_uses_changes(self):
        reader = bind_c.CReader(conventions.load_conventions(loader.load(ROOT / "spec"))["posix"])
        reader.read_text(self.SOURCE)
        self.assertEqual({name: str(value) for name, value in self.WORTH.items()},
                         {name: each.value for name, each in reader.unit.consts.items() if name in self.WORTH})
        reader.pp.text("const char *text = TEXT(HEX);\n")
        self.assertIn('"(0x10)"', reader.pp.toks)

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_a_quoted_argument_has_a_space_where_the_header_has_one(self):
        source = ("#define TEXT_(x) #x\n#define TEXT(x) TEXT_(x)\n#define VERSION 1.2\n#define NOTHING\n"
                  "#define JOIN(a, b) a##b\n#define SAME(x) x\n#define FILE_(x) TEXT(lib/x)\n")
        quoted = ("TEXT(a.b)", "TEXT( a . b )", "TEXT(lib VERSION.so)", "FILE_( a)", "FILE_(VERSION)", "TEXT(x JOIN( a,b)c)",
                  "TEXT_(a  \"b\\n\"   c)", "TEXT(NOTHING a NOTHING.b)", "TEXT(a/**/b)", "TEXT(1-SAME(2) SAME( 3)SAME(4))")
        source += "".join(f"#define QUOTED_{i} {text}\n" for i, text in enumerate(quoted))
        uses = "".join(f"QUOTED_{i};\n" for i in range(len(quoted)))
        says = subprocess.run(["cc", "-E", "-P", "-x", "c", "-"], input=source + uses, capture_output=True, text=True,
                              check=True).stdout
        reader = bind_c.CReader(conventions.load_conventions(loader.load(ROOT / "spec"))["posix"])
        reader.read_text(source)
        self.assertEqual([line.rstrip("; ") for line in says.splitlines() if line.strip()],
                         [reader.unit.consts[f"QUOTED_{i}"].value for i in range(len(quoted))])

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_the_compiler_has_the_same_values(self):
        checks = "".join(f'_Static_assert({name} == {value}, "");\n' for name, value in self.WORTH.items())
        ran = subprocess.run(["cc", "-std=c11", "-fsyntax-only", "-x", "c", "-"], input=self.SOURCE + checks,
                             capture_output=True, text=True)
        self.assertEqual(0, ran.returncode, ran.stderr)


if __name__ == "__main__":
    unittest.main()
