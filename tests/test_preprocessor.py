"""The binder's preprocessor against the real one: the lines of a header that count, and the macros after them."""

from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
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
OURS = ("__has_ext", "__has_declspec", "__building_module", "_Pragma", "__clang_minor__", "_WIN32_WINNT", "__MSVCRT_VERSION__")
# What depends on the flags or the exact version of a compiler, and isn't in the tables.
FLAGS = re.compile(r"__(NO_INLINE|NO_MATH_ERRNO|PIC|PIE|pic|pie|VERSION|(clang|wasm)_\w+)__|__GCC_HAVE_DWARF2_CFI_ASM")


def find_header(name: str, convention: conventions.Convention, folders=(), is_sdk: bool = True) -> Path:
    """The first place that has a header."""
    places = [path for path, _ in bind_scan.header_places(name, is_sdk, list(folders), None, convention, is_sdk=is_sdk)]
    return next(path.resolve() for path in places if path.is_file())


def read_c_headers(convention, headers: list[tuple[str, bool]], folders=(), type_ranges=None) -> conventions.RawUnit:
    """What the binder's reader makes of headers, each with whether it is one of the SDK."""
    reader = bind_c.CReader(convention, folders, type_ranges)
    for name, is_sdk in headers:
        reader.read_header(name, find_header(name, convention, folders, is_sdk), is_sdk)
    return reader.unit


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
            says.text("#define __FLT_EVAL_METHOD__ " + self.clang(target, "__FLT_EVAL_METHOD__", "-P"))  # -dM leaves it out
            found = self.macros(says)
            for name, macro in table.items():
                if macro[1] != [name] and not name.startswith(OURS):
                    self.assertEqual(found.get(name), macro, f"{name} for {target}")
            if target not in ("macos", "ios"):  # each Xcode has a few more
                self.assertEqual([], [name for name in found.keys() - table.keys() if not FLAGS.fullmatch(name)], target)

    def test_a_compiler_answers_what_the_lists_of_the_conventions_say(self):
        for target in TRIPLES:
            reader = self.reader(target)
            asks = [f"{ask}({name})" for ask in sorted(reader.conv.syntax_set("pp_asks"))
                    for name in reader.macros[ask][0].args[1]]
            asks += [f"__has_{ask}" for ask in ("attribute(__unused__)", "c_attribute(__gnu__::__cold__)", "extension(c_atomic)")]
            self.assertGreater(len(asks), 2400)
            source = "".join(f'"{i}" {ask}\n' for i, ask in enumerate(asks))
            others = ["__building_module(Darwin)", "__has_declspec_attribute(dllexport)"]
            source += "".join(f'#if {ask}\n"{i}" 1\n#else\n"{i}" 0\n#endif\n' for i, ask in enumerate(others, len(asks)))
            asks += others
            says = dict(re.findall(r'"(\d+)" +(\d+)', self.clang(target, source, "-P")))
            reader.text(source)
            found = dict(zip(reader.toks[::2], reader.toks[1::2]))
            self.assertEqual({}, {ask: (says.get(str(i)), found.get(f'"{i}"')) for i, ask in enumerate(asks)
                                  if says.get(str(i)) != found.get(f'"{i}"')}, target)

    def test_a_question_without_a_known_answer_is_an_error(self):
        reader = self.reader("linux")
        for ask in ("__has_attribute(no_such)", "__has_builtin(no_such)", "__has_c_attribute(gnu::no_such)", "__has_feature(no_such)",
                    '__has_warning("-Wno-such")', "__is_identifier(int)"):
            message = f"what the compiler says to {ask} isn't known"
            with self.assertRaisesRegex(conventions.BindingError, re.escape(f"cannot decide '#if {ask}': {message}")):
                reader.text(f"#if {ask}\n#endif\n")
            with self.assertRaisesRegex(conventions.BindingError, re.escape(message)):
                reader.text(f"#define KNOWS(x) x\nint a[KNOWS({ask})];\n")
            reader.text(f"#if 0 && {ask}\n#endif\n#if 0\n#if {ask}\n#endif\n#elif 1\n#elif {ask}\n#endif\n#define UNUSED {ask}\n")

    @unittest.mock.patch.dict(os.environ, SDKROOT="")  # a system's headers add to these, and clang skips them without a host
    def test_a_header_of_the_compiler_defines_what_the_conventions_say(self):
        for target in TRIPLES:
            reader = self.reader(target)
            reader.text(self.clang(target, "", "-dM", "-ffreestanding"))
            known = self.macros(reader).keys()  # the Mac's compiler has more than the table of its target
            for rule in reader.conv.rules_of("compiler_header"):
                for header in rule["header"].split(",") if rule["text"] else ():
                    reader, says, include = self.reader(target), self.reader(target), f"#include <{header}>\n"
                    before = self.macros(reader)
                    reader.text(include)
                    says.text(self.clang(target, include, "-dM", "-ffreestanding"))
                    ours, theirs = self.macros(reader), self.macros(says)
                    self.assertEqual({}, {name: (theirs.get(name), macro) for name, macro in ours.items()
                                          if name not in before and theirs.get(name) != macro}, f"{header} for {target}")
                    self.assertEqual([], [name for name in theirs.keys() - ours.keys() - known
                                          if not FLAGS.fullmatch(name) and not re.fullmatch(r"_\w+_H_*", name)], f"{header} for {target}")

    def test_the_lines_that_count_are_the_ones_the_compiler_reads(self):
        source = (
            '#define JOIN_(a, b) a ## b\n#define JOIN(a, b) JOIN_(a, b)\n#define TEXT(x) #x\n'
            '#define PICK(a, b, c, n, ...) n\n#define COUNT(...) PICK(__VA_ARGS__, 3, 2, 1)\n#define SELF (SELF + 1)\n'
            '#define REST(a, b...) (a, b)\n#define MORE(a, ...) (a, ## __VA_ARGS__)\nint more MORE(REST(1, 2), REST(3, 4, 5));\n'
            '#define IF_0(x)\n#define IF_1(x) x\n#define IF_HAS(what) JOIN(IF_, __has_attribute(what))(__attribute__((what)))\n'
            'IF_HAS(unused) int known;\nIF_HAS(optimize) int unknown;\n'
            '#define EMPTY\n#define NAMED(x) JOIN(x, _named) EMPTY\n#define LATER NAMED\n#define NEXT <next.h>\n'
            '#if defined JOIN && !defined(NOTHING) && COUNT(a, (b, c)) == 2\nint JOIN(a, 1) = SELF;\n#endif\n'
            '#if \'a\' == 97 && L\'\\xff\' == 255 && \'\\xff\' < 0\nint chars;\n#elif 1\nint other;\n#endif\n'
            '#if (-1 > 0u) && (1 ? -1 : 0u) > 0 && 0x7fffffffffffffff + 1u > 0 && ~0 == -1\nint wide;\n#endif\n'
            '#define SELDOM cold\n#if __has_attribute(SELDOM) && __has_c_attribute(gnu::SELDOM)\nint seldom;\n#endif\n#define cold hot_\n'
            '#ifdef NOTHING\n#elifdef JOIN\nint joins;\n#elifndef NOTHING\nint nothing;\n#endif\n'
            '#if 0\n#elifndef JOIN\nint nothing;\n#elifdef NOTHING\nint nothing;\n#else\nint joins;\n#endif\n'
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

    def test_a_macro_is_replaced_where_the_compiler_replaces_it(self):
        """C11 6.10.3: what is replaced again and what isn't, `#`, `##`, no argument, and any number of arguments."""
        source = (
            "#define NEXT(x) (x)\n#define LEVEL (LEVEL + 1)\n#define LOOP(a) LOOP(a) + NEXT\n#define SELF LOOP(SELF)\n"
            "int a = NEXT(LEVEL) * NEXT(NEXT(LEVEL)), b = LOOP(LOOP)(1)(2), c = NEXT(LOOP(LOOP(3))), d = LOOP (SELF)(4);\n"
            "#if NEXT(LEVEL) == 1 && NEXT(NEXT) == 0\nint painted;\n#endif\n"
            "#define base 2\n#define plus(n) by(base * (n))\n#undef base\n#define base 3\n#define by(n) plus(n)\n"
            "#define both base,1\n#define call(x) x(both)\n#define group (0,1)\n#define late plus\n#define none() int\n"
            "#define put(x) x\n#define join3(x,y,z) x##y##z\n#define text(x) # x\n#define deep(x) text(x)\n"
            "int e = plus(put(put(by)(0) + late)(1)) + by(by)(2), f = call(put)put(plus)group;\n"
            "none() g[] = { join3(1,,), join3(,2,), join3(,,3), join3(4,5,), join3(,,), join3(7,8,9) };\n"
            'char h[] = text(join3(a, b, c) "\\n" \'\\0\' @x) deep(join3(a, b, c)) text() deep(none() g) text((  a  ,b ));\n'
            "#define object left ## right ## 1\n#define leftright1 object\nint object, put(object);\n"
            '#define HAS_MORE(f, ...) f(__VA_ARGS__) __VA_OPT__(more(put(f), __VA_ARGS__) #__VA_ARGS__) end\n'
            "HAS_MORE(a); HAS_MORE(a,); HAS_MORE(a, 1); HAS_MORE(a, 1, put(2)); HAS_MORE(put, );\n"
            "#define many(...) #__VA_ARGS__\n#define SHOW(...) many(__VA_ARGS__) # __VA_ARGS__\nSHOW(first, put( second ) , 3); SHOW();\n"
            "#define FAST\n#define IS defined FAST && !defined(SLOW)\n#if IS\nint fast;\n#endif\n"
            '#define HERE __LINE__\n\n/* one\n#if 2\n*/ int i;\n#if __LINE__ == 44 && HERE == 44\nint line;\n#endif\n'
            '#pragma push_macro("base")\n#undef base\n#define base 8\nint j = plus(1);\n#pragma pop_macro("base")\n'
            'int k = plus(1);\n#pragma pop_macro("base")\n#pragma push_macro("gone")\n#define gone 1\n'
            '#pragma pop_macro("gone")\n#ifdef gone\nint stays;\n#endif\n#\n#/* empty */\n# 7 "other.h"\nint l = base;\n'
            "#if defined(ZERO) && (100 / ZERO) > 2\n#elif 1 ? 2 : (1 / 0)\nint unused;\n#endif\n"
            "#if 1 || 1 / 0 || 0x7fffffffffffffff + 1\n#if !(0 && (1 % 0)) && (0 ? 1 << 99 : 1)\nint skipped;\n#endif\n#endif\n"
            "#if defined(__FILE__) && defined __COUNTER__ && defined(__LINE__)\nint own;\n#endif\n")
        for target in TRIPLES:
            reader = self.reader(target)
            reader.text(source)
            says = re.sub(r"(?m)^#.*$", "", self.clang(target, source, "-P"))
            self.assertEqual(" ".join(bind_scan.C_TOKEN.findall(says)), " ".join(reader.toks), target)

    def test_a_header_with_another_name_includes_the_next_one(self):
        with tempfile.TemporaryDirectory() as folder:
            folders = [Path(folder).resolve() / name for name in ("first", "second", "third")]
            for path, text in (("first/api.h", "int first;\n#include <sys/more.h>\n"), ("second/api.h", "int second;\n"),
                               ("second/sys/more.h", "int more;\n#include_next <api.h>\n"), ("third/api.h", "int third;\n")):
                (Path(folder) / path).parent.mkdir(exist_ok=True, parents=True)
                (Path(folder) / path).write_text(text)
            reader, source = self.reader("linux", *folders), "#include <api.h>\n"
            reader.text(source)
            says = bind_scan.C_TOKEN.findall(self.clang("linux", source, "-P", *(f"-I{each}" for each in folders)))
            self.assertEqual("int first ; int more ; int third ;", " ".join(says))
            self.assertEqual("int first ; int more ; int third ;", " ".join(reader.toks).replace("; ;", ";"))

    def test_a_condition_that_cannot_be_decided_is_an_error(self):
        for condition in ("1 +", "UNKNOWN(1)", "1 / 0", '"text"', "1 && 1 / 0", "1 / 0 && 0", "0 ? 1 : 1 % 0", "__COUNTER__ == 0",
                          "__FILE__", "__DATE__", "__LINE__ == \\\n2"):
            with self.assertRaisesRegex(conventions.BindingError, re.escape(
                    f"cannot decide '#if {condition}'".replace("\\\n", ""))):
                self.reader("linux").text(f"#if {condition}\nint a;\n#endif\n")

    def test_what_the_reader_cannot_follow_is_an_error(self):
        """Never a guess: the lines after it would be another header's."""
        doubled = "#define A0 1\n" + "".join(f"#define A{i + 1} A{i} && A{i}\n" for i in range(12))
        for source, message in (
                (doubled + "#if A12\n#endif\n", "cannot decide '#if A12': a macro takes more than 4096 steps"),
                ("#include <no/such.h>\n", "there's no header for '#include <no/such.h>'"),
                ("#if 1\n#error for no one\n#endif\n", "the header stops at '#error for no one'"),
                ('#line 9 "a.h"\n#if __LINE__ == 9\n#endif\n', "cannot decide '#if __LINE__ == 9'")):
            with self.assertRaisesRegex(conventions.BindingError, re.escape(message)):
                self.reader("linux").text(source)
        self.reader("linux").text("#if 0\n#error for no one\n#include <no/such.h>\n#endif\n#include <arm_neon.h>\n")
        with tempfile.TemporaryDirectory() as folder:
            (path := Path(folder).resolve() / "again.h").write_text('#include "again.h"\n#include "again.h"\n')
            with self.assertRaisesRegex(conventions.BindingError, "again.h: more than 200 headers include one another"):
                self.reader("linux").read("again.h", path)

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("SDKROOT"), "reads the headers of macOS")
    def test_the_macros_after_a_header_are_the_ones_the_compiler_has(self):
        """Except for what depends on the compiler's own headers, which only the compiler has."""
        for header in ("stdio.h", "sys/socket.h", "CoreFoundation/CoreFoundation.h", "Metal/Metal.h"):
            reader, says = self.reader("macos"), self.reader("macos")
            reader.read(header, find_header(header, reader.conv))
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
        "#define TEXT_(x) #x\n#define TEXT(x) TEXT_(x)\n#define HEX (0x10)\nenum { SIXTEEN = HEX };\n"
        "#define SIZE 1\n#define COUNT SIZE\n#define LENGTH (COUNT)\n#define LESS_ (-COUNT - 1)\nenum { SHORT = LENGTH + LESS_ };\n"
        "#undef SIZE\n#define SIZE 5\nenum { LONG = LENGTH, LOWER = LESS_, ZERO = 0 && 1 / 0, ONE_ = 1 || (0x7fffffff + 1) };\n")
    WORTH = {"FIRST": 4, "SECOND": 12, "THIRD": 14, "FOURTH": 7, "WRAPS": 0, "AGAIN": 3, "BELOW": 1, "IS_FAR": 1,
             "LESS": -4, "WIDE": 1, "SUMS": 5, "SUMS_AGAIN": 5, "SIXTEEN": 16,
             "SHORT": -1, "LONG": 5, "LOWER": -6, "ZERO": 0, "ONE_": 1}

    @staticmethod
    def readers():
        """What makes a new reader."""
        language = loader.load(ROOT / "spec")
        ranges = {name: (each.lowest, each.highest) for name, each in language.types.items()
                  if type(each.lowest) is int and type(each.highest) is int}
        convention = conventions.load_conventions(language)["posix"]
        return lambda: bind_c.CReader(convention, (), ranges)

    @staticmethod
    def header(random_: random.Random, number: int) -> str:
        """Macros that use each other and change, and what they are worth in between."""
        lines, pick = [], random_.choice
        last = lambda below: pick([f"M{pick(range(below))}", f"F{number % 7}({pick(range(9))}, M{pick(range(below))})"]
                                  if below else ["3", "0", "(1)", "2u", "'a'"])
        bodies = ("{0}", "({0})", "({0} + {1})", "(-{0} - 1)", "{0} + {1}", "({0} * 2 > {1} ? {0} : {1})", "(({0}) & 7)",
                  "{0} && {1}", "({0} || {1})", "(1 ? {0} : 1 / 0)", "({0} - {1} * 1L)", "(M{2} + 1)")
        define = lambda i: f"#define M{i} " + pick(bodies[:11 + (i > 8)]).format(last(i), last(i), i)
        lines += [f"#define F{number % 7}(a, b) " + pick(("(a + b)", "(b)", "a - (b)", "(b ? a : -a)")), *map(define, range(12))]
        for use in range(14):
            if random_.random() < 0.6:
                lines += [f"#undef M{(changed := pick(range(12)))}", define(changed)]
            name, used = f"V{number}_{use}", pick(range(12))
            lines += [f"#if M{used} > {pick(range(4))}", f"enum {{ {name} = 1 }};", "#else", f"enum {{ {name} = 2 }};", "#endif"]
            if used < 9:  # the others have their own name left in them, which is no constant
                lines.append(f"enum {{ {name}_ = (M{used}) + 0 }};")
        return "\n".join((*lines, *(f"#undef M{i}" for i in range(12)), f"#undef F{number % 7}", ""))

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_the_compiler_agrees_on_random_headers(self):
        random_, all_of, checks, readers = random.Random(1), [], [], self.readers()
        for number in range(300):
            reader = readers()
            reader.read_text(source := self.header(random_, number))
            names = re.findall(rf"\bV{number}_\w+(?= =)", source)
            self.assertEqual([], [name for name in names if name not in reader.unit.consts], source)
            all_of.append(source)
            checks += [f'_Static_assert({name} == {reader.unit.consts[name].value}, "{name}");' for name in sorted(set(names))]
        ran = subprocess.run(["cc", "-std=c11", "-w", "-fsyntax-only", "-x", "c", "-"], capture_output=True, text=True,
                             input="\n".join((*all_of, *checks, "")))
        self.assertEqual((0, ""), (ran.returncode, ran.stderr[:2000]))
        self.assertGreater(len(checks), 5000)

    def test_a_constant_of_too_many_steps_says_so(self):
        reader = self.readers()()
        reader.read_text("#define A0 1\n" + "".join(f"#define A{i + 1} A{i} | A{i}\n" for i in range(12)))
        self.assertEqual(("1", ""), (reader.unit.consts["A8"].value, reader.unit.consts["A12"].value))
        self.assertEqual("a macro takes more than 4096 steps", reader.unit.consts["A12"].type_hint)

    def test_a_type_of_another_width(self):
        """glibc's `register_t` is an `int` with the width of a register."""
        reader = self.readers()()
        reader.read_text("typedef int word_t __attribute__ ((__mode__ (__word__)));\ntypedef unsigned int __attribute__((mode(HI))) half_t;\n"
                         "typedef float quarter_t __attribute__((mode(HF)));\nint next(int mode);\n")
        self.assertEqual({"word_t": "long", "half_t": "unsigned short", "quarter_t": "unbindable"},
                         {name: each.target.raw if each.target else each.kind for name, each in reader.unit.types.items()})

    def test_a_value_lasts_until_a_macro_that_it_uses_changes(self):
        reader = self.readers()()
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
        reader = self.readers()()
        reader.read_text(source)
        self.assertEqual([line.rstrip("; ") for line in says.splitlines() if line.strip()],
                         [reader.unit.consts[f"QUOTED_{i}"].value for i in range(len(quoted))])

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_a_macro_in_a_joined_name_or_a_text_is_expanded_first(self):
        """The name of a constant isn't its text, and a macro without a value still has one."""
        source = ("#define JOIN_(a, b) a##b\n#define JOIN(a, b) JOIN_(a, b)\n#define TEXT_(x) #x\n#define TEXT(x) TEXT_(x)\n"
                  "#define MAJOR 3\n#define MINOR (4)\n#define LIMIT_3 7\n#define LIMIT_MAJOR 100\n#define WHO \"a\"\n#define NAME (WHO)\n"
                  "#define WORTH_LIMIT JOIN(LIMIT_, MAJOR)\n#define WORTH_SUM (JOIN(LIMIT_, MAJOR) + MINOR)\n"
                  "#define QUOTED_NAME TEXT(NAME)\n#define QUOTED_VERSION TEXT(MAJOR) \".\" TEXT(MINOR)\n")
        reader = self.readers()()
        reader.read_text(source)
        values = {name: each.value for name, each in reader.unit.consts.items()}
        self.assertEqual(["7", "11"], [values["WORTH_LIMIT"], values["WORTH_SUM"]])
        checks = "".join(f'_Static_assert({name} == {values[name]}, "");\n' for name in ("WORTH_LIMIT", "WORTH_SUM"))
        checks += "".join(f"_Static_assert(!__builtin_strcmp({name}, {values[name]}), \"\");\n" for name in ("QUOTED_NAME", "QUOTED_VERSION"))
        ran = subprocess.run(["cc", "-std=c11", "-fsyntax-only", "-x", "c", "-"], input=source + checks, capture_output=True, text=True)
        self.assertEqual(0, ran.returncode, ran.stderr)

    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_the_compiler_has_the_same_values(self):
        checks = "".join(f'_Static_assert({name} == {value}, "");\n' for name, value in self.WORTH.items())
        ran = subprocess.run(["cc", "-std=c11", "-fsyntax-only", "-x", "c", "-"], input=self.SOURCE + checks,
                             capture_output=True, text=True)
        self.assertEqual(0, ran.returncode, ran.stderr)


if __name__ == "__main__":
    unittest.main()
