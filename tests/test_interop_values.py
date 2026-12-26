"""Constants, global variables and output of C: a safe binding gives them as the C compiler does."""

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import real_headers
from test_interop_safety import BOX_RULES, IN_ORDER, ONE, PRINTED, Interop
from test_bindings_tags import Bindings


class AnotherCompiler(Interop):
    def test_it_prints_much_before_it_reads_and_never_reads_from_a_pipe(self):
        """With many open pipes on a computer, macOS says that a pipe can take more when it can't. Then the build waits
        for the compiler to read, and the compiler waits for the build. A test that opens so many would do that to
        every other program on the computer, so this one asks where the input comes from."""
        cc = self.folder / "cc"
        cc.write_text('#!/bin/sh\ncase "$*" in *-dI*)\n'
                      '\tif [ -p /dev/stdin ]; then echo "error: the headers come through a pipe" >&2; exit 1; fi\n'
                      '\thead -c 300000 /dev/zero | tr "\\0" "\\n" >&2;;\nesac\n'
                      f'exec {shutil.which("cc")} -I{self.folder} "$@"\n')
        cc.chmod(0o755)
        with mock.patch.dict(os.environ, BTRC_CC=str(cc)):
            self.prints(["1"], 'symbols = ["one"]\n', "static inline int one(void) { return 1; }\n",
                        "void main() {\n\tConsole.print(one());\n}\n")

    def test_another_compiler_at_the_same_path_reads_the_headers_again(self):
        """An update replaces a compiler where it is, and it can have other macros. The headers are still as they were."""
        cc, header = self.folder / "cc", "static inline WIDTH one(void) { return 1; }\n"
        for width in ("int", "short"):
            cc.write_text(f'#!/bin/sh\nexec {shutil.which("cc")} -DWIDTH={width} -I{self.folder} "$@"\n')
            cc.chmod(0o755)
            with self.subTest(width=width), mock.patch.dict(os.environ, BTRC_CC=str(cc)):
                self.assertEqual([], self.package('symbols = ["one"]\n', header, "void main() {\n\tConsole.print(one());\n}\n").diagnostics)


SIZES = """
#include <stddef.h>
typedef __UINTPTR_TYPE__ uintptr_t;
struct sizes { size_t length; long count; ptrdiff_t gap; uintptr_t at; int last; };
struct block { const char *name; size_t size; long count; const char *more; int last; };
#define NO_SIZE ((size_t)-1)
#define NO_COUNT ((unsigned long)-1)
static inline struct sizes sizes_make(void) { return (struct sizes){ 1, -2, -3, 4, 5 }; }
static inline int sizes_right(struct sizes s) { return s.length == 1 && s.count == -2 && s.gap == -3 && s.at == 4 && s.last == 5; }
static inline const struct block *block_take(void) {
	static const struct block made = { "one", 6, -7, "two", 8 };
	return &made;
}
static inline int bits(void) { return (int)(sizeof(size_t) * 1000 + sizeof(long)) * 8; }
"""


class HeadersThatArentStrict(Interop):
    """btrc asks the compiler for more than C does, for its own C only."""

    def test_a_header_with_what_only_compilers_know_and_without_a_last_newline(self):
        self.prints(["3 1 1"], 'symbols = ["next", "less", "one"]\n', (
            "static inline int one();\nstatic inline int one() { return 1; }\n"
            "static inline int next(int n) { return ({ int more = n + 1; more; }); }\n"
            "static inline int less(int a, unsigned b) { return a < b; }\n  "),
            'void main() {\n\tConsole.print(f"{next(2)} {less(1, 2)} {one()}");\n}\n')


class WidthsOfATarget(Interop):
    """An address and a `long` have 32 bits for some targets, and 64 for others."""

    # The bits of `size_t` and of `long`. The C compiler of the target says them too, as 1000 times the one and the other.
    BITS = {"linux": (64, 64), "macos": (64, 64), "windows": (64, 32), "android": (64, 64), "web": (32, 32)}

    def test_a_struct_with_a_pointer_a_size_and_a_long_is_as_in_c_for_every_target(self):
        symbols = "sizes_make", "sizes_right", "block_take", "bits", "NO_SIZE", "NO_COUNT"
        program = (
            'string text(string? given) {\n\treturn given || "none";\n}\n\n'
            "void main() {\n\tsizes made = sizes_make();\n"
            '\tConsole.print(f"{made.length} {made.count} {made.gap} {made.at} {made.last} {sizes_right(made)}");\n'
            "\tblockView? block = block_take();\n\tif (block != null) {\n"
            '\t\tConsole.print(f"{text(block.name)} {block.size} {block.count} {text(block.more)} {block.last}");\n\t}\n'
            '\tConsole.print(f"{NO_SIZE()} {NO_COUNT()} {bits()}");\n}\n')
        host = {"darwin": "macos"}.get(sys.platform, sys.platform)
        for target, convention in ((host, "c"), ("windows", "c"), ("windows", "windows"), ("android", "posix"), ("web", "c"), ("web", "posix")):
            with self.subTest(target=target, convention=convention), (
                    contextlib.nullcontext() if target == host else
                    real_headers.system(target, self, "aarch64" if target == "android" else "x86_64")) as system:
                made = self.package(f"symbols = {json.dumps(symbols)}\n", SIZES, program,
                                    BOX_RULES.replace("@extends(c)", f"@extends({convention})"), target)
                self.assertEqual([], made.diagnostics)
                size, long = self.BITS[target]
                if system:
                    system.compiler.append(f"-I{self.folder / 'App'}")
                built = system.link(made.outputs, self.folder, f"sizes-{target}-{convention}") if system else made.executable
                ran = (real_headers.run_wasi(built) if target == "web" else
                       real_headers.run_windows(self, built, self.folder, 60) if target == "windows" and convention == "c" else
                       subprocess.run([built], capture_output=True, text=True, timeout=60) if target == host else None)
                if ran is not None:
                    self.assertEqual((ran.returncode, ran.stdout.splitlines()), (
                        0, ["1 -2 -3 4 5 1", "one 6 -7 two 8", f"{2 ** size - 1} {2 ** long - 1} {size * 1000 + long}"]), ran.stderr)


class Constants(Interop):
    SHOW = 'void main() {\n\tConsole.print(f"{CALL()} {PLAIN()} {CALL() == expected()}");\n}\n'

    def test_constant_with_the_size_of_a_record(self):
        self.prints(
            [f"{0xC0005502 + (24 << 16)} 3 true"], 'symbols = ["CALL", "PLAIN", "expected"]\n', (
                "#include <stdint.h>\nstruct transfer { unsigned int end; unsigned int length; void *data; void *more; };\n"
                "#define CODE(dir, type, nr, size) (((dir) << 30) | ((type) << 8) | (nr) | ((size) << 16))\n"
                "#define BOTH(type, nr, record) CODE(3U, (type), (nr), (sizeof(record)))\n"
                "#define CALL BOTH('U', 2, struct transfer)\n#define PLAIN 3\n"
                "static inline uint64_t expected(void) { return CALL; }\n"), self.SHOW)

    @unittest.skipUnless(sys.platform == "linux", "Linux's own headers")
    def test_constants_of_the_linux_headers(self):
        self.prints(
            [f"{0xC0185502} {0x90044802}"],
            'sdk-header = ["linux/ioctl.h", "linux/usbdevice_fs.h", "linux/hidraw.h"]\nsymbols = ["USBDEVFS_BULK", "HIDIOCGRDESC"]\n',
            "", 'void main() {\n\tConsole.print(f"{USBDEVFS_BULK()} {HIDIOCGRDESC()}");\n}\n')

    def test_constants_that_compare_and_choose(self):
        worth = {
            "(1 ? 4 : 0)": 4, "0 ? 4 : 1 ? 5 : 6": 5, "1 != 0": 1, "1 == 2": 0, "3 > 2": 1, "2 >= 3": 0, "1 < 1": 0,
            "1 <= 1": 1, "1 && 2": 1, "1 && 0": 0, "0 || 3": 1, "!0": 1, "!7": 0, "-1 < 0U": 0, "-1 < 0": 1,
            "-7 / 2": -3, "-7 % 2": -1, "1 | 2 == 2": 1, "4 >> 1 > 1": 1, "0 && 1 || 1": 1, "(1 ? 0 : 1U) - 1 > 0": 1,
            "VALUE(22, 0, 1, 0)": 0x20016}
        header = "#include <stdint.h>\n#define VALUE(n, t, i, a) (((n) & 0xffff) | ((t != 0) ? 0x10000 : 0)\\\n"
        header += "    | ((i != 0) ? 0x20000 : 0) | ((a != 0) ? 0x40000 : 0))\n"
        header += "".join(f"#define V{i} {text}\n" for i, text in enumerate(worth))
        header += "enum choice { " + ", ".join(f"C{i} = {text}" for i, text in enumerate(worth)) + " };\n"
        header += "".join(f'_Static_assert((V{i}) == {n} && C{i} == {n}, "V{i}");\n' for i, n in enumerate(worth.values()))
        names = [f"{kind}{i}" for kind in "VC" for i in range(len(worth))]
        shown = " ".join(f"{{{name}()}}" for name in names)
        self.prints([" ".join(map(str, [*worth.values()] * 2))], f"symbols = {json.dumps(names)}\n", header,
                    f'void main() {{\n\tConsole.print(f"{shown}");\n}}\n')
        known = Bindings().read("c", header.replace("#include <stdint.h>\n", "")).consts
        self.assertEqual([*map(str, worth.values())] * 2, [known[name].value for name in names])

    def test_an_operand_that_c_skips_has_no_say(self):
        # C divides only in the last two, which have no value.
        for text, value in (("0 && (1 / 0)", "0"), ("1 || (1 / 0)", "1"), ("1 ? 4 : (1 / 0)", "4"), ("1 / 0", None), ("1 % 0", None)):
            known = Bindings().read("c", f"#define V ({text})\nenum choice {{ C = V }};\n").consts
            self.assertEqual({name: value for name in ("V", "C") if value}, {name: each.value for name, each in known.items()}, text)

    def test_a_choice_that_depends_on_the_size_of_a_record(self):
        # The record has 16 bytes. The reader doesn't know that, so it takes the type of both branches and no value.
        header = (
            "struct record { int64_t first; int64_t second; };\n"
            "#define LARGE (sizeof(struct record) > 8)\n#define MINUS (LARGE ? -5 : 6)\n"
            "#define WIDE (LARGE ? 5 : 6ULL)\n#define TOP (LARGE ? 0xFFFFFFFFFFFFFFFFULL : 6)\n"
            "#define SECOND (!LARGE ? 5 : 7)\n")
        self.prints(["1 -5 5 18446744073709551615 7"],
                    'symbols = ["LARGE", "MINUS", "WIDE", "TOP", "SECOND"]\n', "#include <stdint.h>\n" + header,
                    'void main() {\n\ti64 minus = MINUS();\n\tu64 wide = WIDE();\n\tu64 top = TOP();\n'
                    '\tConsole.print(f"{LARGE()} {minus} {wide} {top} {SECOND()}");\n}\n')
        unit = Bindings().read("c", header + (
            "enum choice { FIRST = MINUS, NEXT };\n#define AGAIN (MINUS + 1)\n"
            "struct holder { char bytes[SECOND]; };\nint take(char bytes[SECOND]);\n"))
        self.assertEqual([], [name for name, const in unit.consts.items() if const.header == "<memory>"])
        self.assertTrue(unit.tags["choice"].eval_failed)
        self.assertEqual({"LARGE", "MINUS", "WIDE", "TOP", "SECOND", "AGAIN"}, set(unit.sized))
        self.assertEqual("(MINUS + 1)", unit.sized["AGAIN"].value)
        self.assertNotIn(1, [f.type.array_len for f in unit.tags["holder"].fields])
        self.assertNotIn(5, [f.type.array_len for f in unit.tags["holder"].fields])


class Globals(Interop):
    """A variable that C can change is read each time, and `"out"` holds where a header says _Nullable."""

    HEADER = (
        "#include <stdint.h>\n#ifdef __clang__\n#pragma clang diagnostic ignored \"-Wnullability-extension\"\n#else\n"
        "#define _Nullable\n#endif\nstruct time { int32_t seconds; };\n"
        "typedef uint32_t port_t;\nextern port_t own_port;\nport_t own_port = 7;\n"
        "static inline void change(struct time *_Nullable left) { own_port += 1; if (left) left->seconds = 5; }\n")

    def test_a_variable_is_read_each_time(self):
        self.prints(["7", "8"], 'symbols = ["own_port", "change"]\n[native.bindings.overrides.change]\n'
                    'parameters = { left = "null" }\n', self.HEADER,
                    "void main() {\n\tConsole.print(own_port());\n\tchange();\n\tConsole.print(own_port());\n}\n")

    def test_out_gives_a_record_that_c_need_not_fill(self):
        self.prints(["5"], 'symbols = ["change"]\n[native.bindings.overrides.change]\nparameters = { left = "out" }\n', self.HEADER,
                    "void main() {\n\tConsole.print(change().seconds);\n}\n")


class Output(Interop):
    def test_an_error_text_comes_after_what_was_printed_before(self):
        result = self.package('symbols = ["one"]\n', ONE, IN_ORDER)
        self.assertEqual([], result.diagnostics)
        ran = subprocess.run([str(result.executable)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.assertEqual(PRINTED, ran.stdout.decode())

    def test_a_failed_contract_comes_after_what_was_printed_before(self):
        wrong = {"halved(1)": "halved", "column(u32(9)).x": "matrix column index out of bounds"}
        for call, told in wrong.items():
            result = self.package('symbols = ["one"]\n', ONE, (
                "@requires(n % 2 == 0) i32 halved(i32 n) {\n\treturn n / 2;\n}\n"
                "f32x4 column(u32 at) {\n\tf32x4x4 m = f32x4x4(1.0);\n\treturn m[at];\n}\n"
                f'void main() {{\n\tConsole.print("before");\n\tConsole.print({call});\n}}\n'))
            self.assertEqual([], result.diagnostics)
            ran = subprocess.run([str(result.executable)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            first, then = ran.stdout.decode().splitlines()
            self.assertEqual((1, "before"), (ran.returncode, first))
            self.assertIn(told, then)


WINE = real_headers.wine() or ""


@unittest.skipUnless(WINE and real_headers.zig(), "needs Wine and zig, as a C compiler for Windows")
class OnWindows(Interop):
    """What a program for Windows gets from the system, and what it writes to a console, under Wine."""

    def setUp(self):
        super().setUp()
        compiler = self.folder / "cc"
        compiler.write_text(  # zig waits for its input when it is asked for -###
            '#!/bin/sh\ncase " $* " in *" -### "*) exit 1;; esac\n'
            f'exec {real_headers.zig()[0]} cc -target x86_64-windows-gnu "$@"\n')
        compiler.chmod(0o755)
        self.wine = {**os.environ, "WINEPREFIX": str(self.folder / "wine"), "WINEDEBUG": "-all", "DISPLAY": "",
                     "WINEDLLOVERRIDES": "mscoree,mshtml=", "LC_ALL": "C.UTF-8", "TERM": "xterm"}
        self.addCleanup(subprocess.run, [Path(WINE).with_name("wineserver"), "-k"], env=self.wine, timeout=60,
                        check=False)
        with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
            result = self.package('symbols = ["one"]\n', ONE, (
                "import Library.Core.Memory.Runtime;\n\n" + IN_ORDER[:-2] + "\tfor (i64 i = one(); i < Runtime.args().length; i++) {\n"
                "\t\tstring text = Runtime.arg(i);\n\t\tConsole.print(f\"{text.length} {text}\");\n\t}\n}\n"),
                target="windows")
        self.assertEqual([], result.diagnostics)
        self.program = str(result.executable)
        subprocess.run([WINE, "cmd", "/c", "exit"], capture_output=True, env=self.wine, timeout=300)  # sets Wine up

    def test_arguments_are_utf8(self):
        given = ["é", "日", "😀", "two words", "", "a\"b"]
        ran = subprocess.run([WINE, self.program, *given], capture_output=True, env=self.wine, timeout=300)
        self.assertEqual([f"{len(text.encode())} {text}" for text in given], ran.stdout.decode().splitlines()[4:])

    def test_a_pipe_and_a_file_get_the_bytes_in_order(self):
        program = Path(self.program)
        piped = subprocess.run([WINE, program], capture_output=True, env=self.wine, timeout=300)
        self.assertEqual(PRINTED.replace("fehler ü\n", ""), piped.stdout.decode())
        subprocess.run([WINE, "cmd", "/c", f"{program.name} > both.txt 2>&1"], capture_output=True, env=self.wine,
                       timeout=300, cwd=program.parent)
        self.assertEqual(PRINTED, (program.parent / "both.txt").read_bytes().decode())

    def test_the_last_error_of_a_function_from_any_header(self):
        """What the binder calls itself, GetLastError here, is declared if the package names a few headers only."""
        with mock.patch.dict(os.environ, {"BTRC_CC": str(self.folder / "cc")}):
            result = self.package(
                'symbols = ["fails"]\n', "#include <windef.h>\n#include <winuser.h>\n"
                "static inline BOOL fails(void) { SetLastErrorEx(5, 0); return FALSE; }\n",
                "void main() {\n\ttry {\n\t\tfails();\n\t} catch (PlatformError error) {\n\t\tConsole.print(error.code);\n\t}\n}\n",
                BOX_RULES.replace("@extends(c)", "@extends(windows)"), "windows")
        self.assertEqual([], result.diagnostics)
        ran = subprocess.run([WINE, str(result.executable)], capture_output=True, env=self.wine, timeout=300)
        self.assertEqual("5", ran.stdout.decode().strip())

    def test_a_console_shows_text_in_any_code_page(self):
        import pty

        shown, (reader, writer) = b"", pty.openpty()
        long = "日" * 1000
        with subprocess.Popen([WINE, "cmd", "/c", f"chcp 437 && {Path(self.program).name} é日 {long}"], stdin=writer,
                              stdout=writer, stderr=writer, env=self.wine, start_new_session=True,
                              cwd=Path(self.program).parent) as ran:
            os.close(writer)
            try:
                while part := os.read(reader, 65536):
                    shown += part
            except OSError:  # Linux ends a terminal that nobody has open any more with an error
                pass
            os.close(reader)
        self.assertEqual(0, ran.returncode)
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", shown.decode().replace("\x1b[1C", " "))  # Wine skips over a space
        self.assertRegex(text, r"(?s)zwei é.*3.*fehler ü.*true.*5 é日")
        self.assertNotIn("\ufffd", text)
        self.assertGreaterEqual(text.count("日"), 1001)  # Wine draws a line again where it wraps


if __name__ == "__main__":
    unittest.main()
