"""How the binder reads headers through the C compiler, for its own system and for one whose compiler isn't there."""

from __future__ import annotations

import dataclasses
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from header_text import MOST_TOKENS, TOKEN, HeaderReader, macros, tokens  # noqa: E402
from test_interop_safety import Interop  # noqa: E402

import declared  # noqa: E402
from bound import language  # noqa: E402
from btrc import bind_headers, conventions, loader  # noqa: E402

CLANG = shutil.which("clang") or ""
TRIPLES = {"linux": "x86_64-linux-gnu", "windows": "x86_64-windows-gnu", "android": "aarch64-linux-android29",
           "web": "wasm32-wasi", "linux aarch64": "aarch64-linux-gnu", "windows aarch64": "aarch64-windows-gnu",
           "android x86_64": "x86_64-linux-android29"}
if sys.platform == "darwin":
    TRIPLES.update(macos="arm64-apple-macosx", ios="arm64-apple-ios")  # the target's flags say which version
# What depends on the version of a compiler or on its flags, and isn't in the tables. Zig, the compiler for Windows,
# has other versions of Windows and its C library than clang.
FLAGS = re.compile(r"_WIN32_WINNT|__MSVCRT_VERSION__|__(NO_INLINE|NO_MATH_ERRNO|PIC|PIE|pic|pie|VERSION|(clang|wasm)_\w+)__|__GCC_HAVE_DWARF2_CFI_ASM")


def in_folders(convention, folders) -> conventions.Convention:
    """`convention` with a compiler that looks in these folders too."""
    return dataclasses.replace(convention, command=(
        *convention.command, *(part for each in folders for part in ("-isystem", str(each)))))


def find_header(name: str, convention: conventions.Convention) -> Path:
    """The file that is read for one of the headers in `$SDKROOT`."""
    convention = dataclasses.replace(convention, command=(*convention.command, *bind_headers.sdk_flags(convention, ["cc"])))
    text = bind_headers.Source(convention, bind_headers.includes(convention, [(name, True, "")])).text.decode()
    return Path(re.search(r'(?m)^# \d+ "(/[^"]*)" 1\b', text)[1]).resolve()


def read_c_headers(convention, headers: list[tuple[str, bool]], folders=(), type_ranges=None, symbols=()) -> declared.RawUnit:
    """What the binder's reader makes of headers, each with whether it is one of the SDK."""
    convention, files = in_folders(convention, folders), [(name, is_sdk, "") for name, is_sdk in headers]
    if "-nostdinc" in convention.command:  # it's for another system than this one
        convention = dataclasses.replace(convention, command=(*convention.command, *bind_headers.sdk_flags(convention, ["cc"])))
    source = bind_headers.Source(convention, bind_headers.includes(convention, files))
    # Probe the macro values without asking to link any function that has the same name.
    own = source.text.decode(errors="replace").partition(f'# 1 "{bind_headers.MANIFEST}"')[2]
    named = {name for name, (parameters, _) in macros(source).items() if parameters is None and f"#define {name}" in own}
    return declared.read(*bind_headers.read_files(dataclasses.replace(convention, store=os.environ["BTRC_TOOL_STORE"]), conventions.load_surface(
        language()), files, set(symbols), named, seen := []), seen)


@unittest.skipUnless(CLANG and "version 21." in subprocess.run([CLANG, "--version"], capture_output=True, text=True).stdout,
                     "the tables have what clang 21 defines")
class AnotherSystem(unittest.TestCase):
    """The compiler of this computer reads a header for another system as a compiler for that one does."""

    @classmethod
    def setUpClass(cls):
        cls.language = loader.load(ROOT / "spec")
        cls.conventions = conventions.load_conventions(cls.language)

    def source(self, target: str, text: str, folders=()) -> bind_headers.Source:
        system, _, processor = target.partition(" ")
        family = {"macos": "apple", "ios": "apple", "windows": "windows"}.get(system, "posix")
        convention = self.conventions[family].compiled_for(self.language.targets, system, [], processor=processor)
        if folders:
            convention = dataclasses.replace(convention, command=(*convention.command, "-iquote", str(folders[0])))
        return bind_headers.Source(in_folders(convention, folders), text)

    def clang(self, target: str, source: str, *flags: str) -> str:
        compiler, own = ("/usr/bin/clang", {}) if "apple" in TRIPLES[target] else (
            CLANG, {**os.environ, "NIX_HARDENING_ENABLE": ""})  # Apple's clang knows more than LLVM's
        version = [flag for each in self.language.targets[target.split()[0]].target.all("flags") for flag in each.texts()
                   if "-version-min=" in flag]
        return subprocess.run([compiler, "-target", TRIPLES[target], *version, "-std=c11", "-pedantic-errors", "-w", "-x", "c",
                               "-E", *flags, "-"], input=source, capture_output=True, encoding="utf-8", errors="replace",
                              check=True, env=own).stdout

    def test_the_macros_before_the_first_line_are_the_ones_of_the_target(self):
        spelled = {each for rule in self.conventions["posix"].rules_of("spelling") for each in rule["words"].split(",")}
        for target in TRIPLES:
            ours = {name: macro[:2] for name, macro in macros(self.source(target, "")).items()
                    if name not in spelled and macro[1] != name  # a word that stays in the text for the reader
                    and not name.startswith("__is_target_")}  # Apple's compiler answers these and doesn't list them
            theirs = {name: (parameters and parameters.split(","), body) for name, parameters, body in re.findall(
                r"(?m)^#define (\w+)(?:\(([^)]*)\))? ?(.*)$", self.clang(target, "", "-dM"))}
            named = ours.keys() if target in ("macos", "ios") else theirs.keys() | ours.keys()  # each Xcode has a few more
            differ = {name: (theirs.get(name), ours.get(name)) for name in named
                      if (theirs.get(name) or ("", None))[1] != (ours.get(name) or ("", None))[1]}
            self.assertEqual({}, {name: both for name, both in differ.items() if not FLAGS.fullmatch(name)}, target)

    @unittest.skipUnless("macos" in TRIPLES, "Apple's compiler alone has these calls")
    def test_what_a_header_asks_about_its_target(self):
        asked = ("os(macos)", "os(ios)", "os(linux)", "vendor(apple)", "vendor(pc)", "environment(simulator)")
        text = "".join(f"#if __is_target_{each}\nint yes{n};\n#else\nint no{n};\n#endif\n" for n, each in enumerate(asked))
        for target in ("macos", "ios"):
            self.assertEqual(TOKEN.findall(self.clang(target, text, "-P")), tokens(self.source(target, text)), target)

    def test_the_headers_that_come_with_a_compiler(self):
        basic = Path(subprocess.run(["cc", "-print-file-name=include"], capture_output=True, text=True).stdout.strip())
        text = ("#include <limits.h>\n#include <stddef.h>\n#include <stdint.h>\n#include <stdbool.h>\n"
                "enum { MOST = LONG_MAX, BIG = SIZE_MAX > 0xffffffff };\nwchar_t letter;\n")
        for target in TRIPLES:
            source = self.source(target, text, [basic])
            self.assertEqual("", source.error, target)
            says = self.clang(target, text, "-P", "-ffreestanding", "-nostdinc", "-isystem", str(basic))
            ours, theirs = tokens(source), TOKEN.findall(says)
            self.assertEqual(theirs[theirs.index("MOST"):], ours[ours.index("MOST"):], target)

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
                reader = self.source(target, source, folders)
                says = self.clang(target, source, "-P", "-iquote", folders[0], *(f"-I{each}" for each in folders))
                self.assertEqual(" ".join(TOKEN.findall(says)).replace(" ;", ";"),
                                 " ".join(tokens(reader)).replace(" ;", ";").replace(";;", ";"), target)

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
            reader = self.source(target, source)
            says = re.sub(r"(?m)^#.*$", "", self.clang(target, source, "-P"))
            self.assertEqual(" ".join(TOKEN.findall(says)), " ".join(tokens(reader)), target)

    def test_a_header_with_another_name_includes_the_next_one(self):
        with tempfile.TemporaryDirectory() as folder:
            folders = [Path(folder).resolve() / name for name in ("first", "second", "third")]
            for path, text in (("first/api.h", "int first;\n#include <sys/more.h>\n"), ("second/api.h", "int second;\n"),
                               ("second/sys/more.h", "int more;\n#include_next <api.h>\n"), ("third/api.h", "int third;\n")):
                (Path(folder) / path).parent.mkdir(exist_ok=True, parents=True)
                (Path(folder) / path).write_text(text)
            source = "#include <api.h>\n"
            says = TOKEN.findall(self.clang("linux", source, "-P", *(f"-I{each}" for each in folders)))
            self.assertEqual("int first ; int more ; int third ;", " ".join(says))
            self.assertEqual("int first ; int more ; int third ;",
                             " ".join(tokens(self.source("linux", source, folders))).replace("; ;", ";"))


@unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
class ThisSystem(unittest.TestCase):
    """What the compiler can't read is an error that has its words, with the header and the line."""

    @classmethod
    def setUpClass(cls):
        cls.conventions = conventions.load_conventions(loader.load(ROOT / "spec"))

    def fails(self, header: str) -> str:
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder).resolve() / "own.h").write_text(header)
            convention = in_folders(self.conventions["posix"], [Path(folder).resolve()])
            with self.assertRaises(conventions.BindingError) as caught:
                bind_headers.read_files(convention, conventions.load_surface(language()), [("own.h", True, "")], {"a"}, set(), [])
            return str(caught.exception)

    def test_a_condition_that_the_compiler_refuses(self):
        for condition in ("1 +", "UNKNOWN(1)", "1 / 0", '"text"', "1 && 1 / 0", "1 / 0 && 0", "0 ? 1 : 1 % 0", "__FILE__", "__DATE__"):
            self.assertRegex(self.fails(f"int a;\n#if {condition}\nint b;\n#endif\n"), r"own\.h:2:\d+: error: ", condition)

    def test_an_unfinished_macro_call_is_a_header_error_with_or_without_requested_values(self):
        for names in ([], ["LIMIT"]):
            source = bind_headers.Source(self.conventions["posix"], "#define LIMIT 1\n#define USE(x) x\nUSE(\n", names)
            self.assertIn("unterminated", source.error)

    def test_a_header_that_the_compiler_cannot_follow(self):
        for header, message in (
                ("int a;\n#include <no/such.h>\n", r"own\.h:2:\d+: fatal error: .*no/such\.h.*"),
                ("int a;\n#if 1\n#error for no one\n#endif\n", r"own\.h:3:\d+: error: .*for no one"),
                ('#include "own.h"\n', r"own\.h:1:\d+: error: (?:#include|'#include') nested (too deeply|depth .*)")):
            self.assertRegex(self.fails(header), message)
        source = bind_headers.Source(self.conventions["posix"], "#if 0\n#error for no one\n#include <no/such.h>\n#endif\nint a;\n")
        self.assertEqual((["int", "a", ";"], ""), (tokens(source)[:3], source.error))

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("SDKROOT"), "reads the headers of macOS")
    def test_a_header_of_objective_c_is_read_as_the_compiler_reads_it(self):
        """Its classes and the methods of each are there, and what C declares as well stays a declaration of C."""
        apple = self.conventions["apple"]
        for header in ("CoreMIDI/CoreMIDI.h", "AVFoundation/AVFoundation.h", "SceneKit/SceneKit.h"):
            text = subprocess.run(["cc", "-std=c11", "-w", "-E", "-P", "-xobjective-c", "-"], input=f"#import <{header}>\n",
                                  capture_output=True, encoding="utf-8", check=True).stdout
            found = {}
            for owner, block in re.findall(r"@(?:interface|protocol)\s+(\w+)(?!\w|\s*[,;])(.*?)@end", text, re.DOTALL):
                members = len(re.findall(r"@property\b|(?:^|[\s;])[-+]\s*\(", block))
                found[owner] = found.get(owner, 0) + members
            unit = read_c_headers(apple, [(header, True)], symbols=found)
            self.assertEqual({owner for owner, members in found.items() if members},
                             {each.owner for each in unit.functions.values() if each.owner}, header)
        unit = read_c_headers(apple, [("AudioToolbox/AudioToolbox.h", True), ("CoreMIDI/CoreMIDI.h", True)])
        self.assertIn(unit.functions["AudioQueueStart"].header_path, unit.c_included_paths)

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("SDKROOT"), "reads the headers of macOS")
    def test_the_macros_after_a_header_are_the_ones_the_compiler_has(self):
        for header in ("stdio.h", "sys/socket.h", "CoreFoundation/CoreFoundation.h", "Metal/Metal.h"):
            source = bind_headers.Source(self.conventions["posix"], f"#include <{header}>\n")
            says = subprocess.run(["cc", "-std=c11", "-w", "-E", "-dD", "-xc", "-"], input=f"#include <{header}>\n",
                                  capture_output=True, encoding="utf-8", errors="replace", check=True).stdout  # -dM ignores pragmas
            theirs = {}
            for change, name, parameters, body in re.findall(r"(?m)^#(define|undef) (\w+)((?:\([^)]*\))?) ?(.*)$", says):
                theirs[name] = (parameters, body) if change == "define" else None
            theirs = {name: macro for name, macro in theirs.items() if macro}
            ours = {name: ("" if parameters is None else f"({','.join(parameters)})", body)
                    for name, (parameters, body) in macros(source).items()}
            spelled = {each for rule in self.conventions["posix"].rules_of("spelling") for each in rule["words"].split(",")}
            self.assertEqual({}, {name: (theirs.get(name), ours.get(name)) for name in (theirs.keys() | ours.keys()) - spelled
                                  if theirs.get(name) != ours.get(name)}, header)


class WhatCAgreesWith(Interop):
    """The C compiler checks each number, constant, variable and function as the binder read it.

    The C file of a module includes stdint.h before the header, and the binder reads the header alone. So a header that
    asks for a macro of stdint.h is another one in the C file.
    """

    def differs(self, there: str, alone: str, symbol: str, message: str) -> None:
        with self.subTest(there=there, alone=alone):
            header = f"#ifdef UINT8_MAX\n{there}\n#else\n{alone}\n#endif\n#include <stdint.h>\nstatic inline int zero(void) {{ return 0; }}\n"
            self.refuses(f"{message}, and this C file has something else. It includes stdint.h",
                         f'symbols = ["zero", "{symbol}"]\n', header)

    def changed_sign(self, declaration: str, symbol: str, expected: str) -> None:
        self.differs("typedef unsigned char count;\n" + declaration, "typedef signed char count;\n" + declaration,
                     symbol, f"btrc read {symbol} as {expected}")

    def test_another_type(self):
        give = "static inline {} give(void) {{ return 1; }}".format
        self.differs(give("unsigned char"), give("unsigned long"), "give", "btrc read give as unsigned long (void)")
        take = "static inline int take({}) {{ return 1; }}".format
        self.changed_sign(give("count"), "give", "signed char (void)")
        self.changed_sign(take("count of"), "take", "int (signed char)")
        self.differs(take("float of"), take("int of"), "take", "btrc read take as int (int)")
        self.differs(take("int of, int more"), take("int of"), "take", "btrc read take as int (int)")
        self.differs(take("char *of"), take("const char *of"), "take", "btrc read take as int (const char *)")

    def test_another_value(self):
        for there, alone, said in (("1", "2", "2ULL"), ("4294967295U", "-1", "(-0LL - 1)"), ("-1", "4294967295U", "4294967295ULL"),
                                   ("0", "18446744073709551615ULL", "18446744073709551615ULL"),
                                   ("0", "(-9223372036854775807LL - 1)", "(-9223372036854775807LL - 1)")):
            self.differs(f"#define NUMBER {there}", f"#define NUMBER {alone}", "NUMBER", f"btrc read NUMBER as {said}")
            if "ULL" not in alone and "LL" not in alone:
                self.differs(f"enum {{ NUMBER = {'1' if there == '4294967295U' else there} }};", f"enum {{ NUMBER = {alone} }};",
                             "NUMBER", f"btrc read NUMBER as {said}")

    def test_another_variable(self):
        limit = "static const {} limit = 1;".format
        self.differs(limit("unsigned long"), limit("int"), "limit", "btrc read limit as a variable of the type int")
        self.changed_sign(limit("count"), "limit", "a variable of the type signed char")

    def test_the_same(self):
        self.prints(
            ["-9223372036854775808 18446744073709551615 -1 7 9 3", "it"],
            'symbols = ["LOWEST", "HIGHEST", "MINUS", "SEVEN", "nine", "name", "count"]\n', (
                "#include <stddef.h>\n#include <stdint.h>\n#define LOWEST INT64_MIN\n#define HIGHEST UINT64_MAX\n"
                "enum { MINUS = -1, SEVEN = 7 };\nstatic const int nine = 9;\nstatic const char *const name = \"it\";\n"
                "static inline size_t count(const char *text) { size_t n = 0; while (text[n]) n++; return n; }\n"),
            'void main() {\n\tConsole.print(f"{LOWEST()} {HIGHEST()} {MINUS()} {SEVEN()} {nine()} {count("abc")}");\n'
            '\tstring? given = name();\n\tif (given != null) {\n\t\tConsole.print(given);\n\t}\n}\n')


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
        return lambda: HeaderReader(convention, ranges)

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
        # Each expansion has twice as many tokens as the previous one, plus the operator.
        source, steps, tokens = "#define A0 1\n", 0, 1
        while tokens <= MOST_TOKENS:
            source += f"#define A{steps + 1} A{steps} | A{steps}\n"
            steps, tokens = steps + 1, 2 * tokens + 1
        fits, over = f"A{steps - 1}", f"A{steps}"
        reader.read_text(source, names=[fits, over])
        self.assertEqual(("1", ""), (reader.unit.consts[fits].value, reader.unit.consts[over].value))
        self.assertEqual(f"a macro has more than {MOST_TOKENS} tokens", reader.unit.consts[over].type_hint)

    def test_a_type_of_another_width(self):
        """glibc's `register_t` is an `int` with the width of a register."""
        reader = self.readers()()
        reader.read_text("typedef int word_t __attribute__ ((__mode__ (__word__)));\ntypedef unsigned int __attribute__((mode(HI))) half_t;\n"
                         "typedef float quarter_t __attribute__((mode(HF)));\nint next(int mode);\n")
        self.assertEqual({"word_t": "long", "half_t": "unsigned short", "quarter_t": "HF float"},
                         {name: each.target.raw if each.target else each.kind for name, each in reader.unit.types.items()})

    def test_a_value_lasts_until_a_macro_that_it_uses_changes(self):
        reader = self.readers()()
        reader.read_text(self.SOURCE + "const char *text = TEXT(HEX);\n")
        self.assertEqual({name: str(value) for name, value in self.WORTH.items()},
                         {name: each.value for name, each in reader.unit.consts.items() if name in self.WORTH})
        self.assertIn('"(0x10)"', tokens(reader.source))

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
