"""`btrc-build build --as static|shared` makes a library that a C program uses through the header beside it.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import real_headers
from btrc import cli, toolchain
from btrc.build import build
from btrc.store import Store
from manifests import manifest

SHARED = "libDsp.dylib" if sys.platform == "darwin" else "libDsp.so"
GAIN = """alias Level = f64;

@exported("dsp_gain") public @noThrow Level gain(Level level, f32 factor) {
	return scaled(level, factor);
}

@exported("dsp_loud") public @noThrow bool loud(f64 level) {
	return level > 1.0;
}

@exported("dsp_nothing") public @noThrow void nothing() {
}

@exported("dsp_half") public i64 half(i64 dividend) {
	if (dividend % 2 != 0) {
		throw Error("odd");
	}
	return dividend / 2;
}

@exported("dsp_reset") public void reset(bool fails) {
	if (fails) {
		throw Error("no reset");
	}
}

public string named(i64 value) {
	return f"{value}";
}
"""
SCALED = """@noThrow f64 scaled(f64 value, f32 factor) {
	return value * f64(factor);
}
"""
USES = """#include <stdio.h>
#include "Dsp.h"
int main(void) {
	int64_t half = 7;
	dsp_nothing();
	printf("%.1f %d %d\\n", dsp_gain(3.0, 0.5f), dsp_loud(2.0), dsp_loud(0.5));
	int32_t status = dsp_half(8, &half);
	printf("%d %d [%s]\\n", (int)status, (int)half, Dsp_error());
	status = dsp_half(3, &half);
	printf("%d %d [%s]\\n", (int)status, (int)half, Dsp_error());
	status = dsp_reset(true);
	printf("%d [%s]\\n", (int)status, Dsp_error());
	status = dsp_reset(false);
	printf("%d\\n", (int)status);
	return 0;
}
"""
# The result of a call that fails isn't written, and an error is in no output of the program.
SAID = "1.5 1 0\n0 4 []\n1 4 [odd]\n1 [no reset]\n0\n"
VALUE = "public i64 f(i64 value) {\n\treturn value;\n}\n"

OPENS = """[[native.libraries]]
load = ["libDsp.dylib", "libDsp.so"]
modules = ["Uses.RawDsp"]

[[native.bindings]]
module = "Uses.RawDsp"
conventions = "c"
header = ["Dsp.h"]
include-dirs = ["."]
declarations = ["dsp.toml"]
symbols = ["dsp_gain", "dsp_loud"]
"""
PROGRAM = """import Uses.RawDsp;

void main() {
	if (RawDspLibrary.isLoaded()) {
		Console.print(f"{dsp_gain(3.0, 0.5)} {dsp_loud(2.0)}");
	} else {
		Console.print("no library");
	}
}
"""


class LibraryOutput(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.package = self.root / "Dsp"
        self.package.mkdir()
        (self.package / "btrc.toml").write_text(manifest("Dsp", "Library.Core"))
        (self.package / "Gain.btrc").write_text("import Dsp.Scaled;\n\n" + GAIN)
        (self.package / "Scaled.btrc").write_text(SCALED)

    def build(self, *options: str) -> tuple[int, str]:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            status = cli.main(
                ["build", str(self.package), "--store", str(self.root / "store"), "--jobs", "1", *options])
        return status, said.getvalue()

    def library(self, kind: str) -> Path:
        self.assertEqual(self.build("--as", kind), (0, ""))
        [made] = (self.package / "build" / "lib").iterdir()
        return made

    def runs(self, made: Path, *flags: str) -> None:
        source = self.root / "uses.c"
        source.write_text(USES)
        program = self.root / "uses"
        subprocess.run([shutil.which("cc"), "-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror", f"-I{made}",
                        str(source), *flags, "-o", str(program)], check=True)
        done = subprocess.run([str(program)], capture_output=True, text=True, timeout=30, cwd="/")
        self.assertEqual((done.returncode, done.stderr, done.stdout), (0, "", SAID))

    def test_a_static_library(self):
        made = self.library("static")
        self.assertEqual(sorted(path.name for path in made.iterdir()), ["Dsp.h", "libDsp.a"])
        needs = (made / "Dsp.h").read_text().partition("The linker needs: ")[2].partition(" */")[0].split()
        self.assertIn("-lm", needs)
        self.runs(made, str(made / "libDsp.a"), *needs)

    @unittest.skipUnless(sys.platform == "linux", "reads files for Linux")
    def test_the_loader_finds_all_functions_at_the_start_and_then_nobody_can_change_them(self):
        # For glibc alone. A program for musl from zig is linked statically: it has no loader and no table of functions.
        libraries = self.package / "build" / "lib"
        with mock.patch.dict(os.environ, {"NIX_HARDENING_ENABLE": ""}):  # Nix gives its linker the options by itself
            for kind in ("static", "shared"):
                self.assertEqual(self.build("--as", kind), (0, ""))
            made = libraries / "linux-static"
            needs = (made / "Dsp.h").read_text().partition("The linker needs: ")[2].partition(" */")[0].split()
            self.runs(made, str(made / "libDsp.a"), *needs)
            (self.package / "Program.btrc").write_text('void main() {\n\tConsole.print("hello");\n}\n')
            self.assertEqual(self.build(), (0, ""))
        [program] = (each for each in (self.package / "build" / "bin").rglob("Dsp") if each.is_file())
        for made in (program, libraries / "linux-shared" / SHARED, self.root / "uses"):
            with self.subTest(made.name):
                said = subprocess.run(["readelf", "-dlW", made], capture_output=True, text=True, check=True).stdout
                self.assertIn("BIND_NOW", said)
                self.assertIn("GNU_RELRO", said)

    @unittest.skipUnless(real_headers.zig(), "needs zig, as a C compiler for Windows")
    def test_libraries_for_windows(self):
        compiler, source = self.root / "cc", self.root / "uses.c"
        compiler.write_text(f'#!/bin/sh\nexec {real_headers.zig()[0]} cc -target x86_64-windows-gnu "$@"\n')
        compiler.chmod(0o755)
        source.write_text(USES)
        for kind, name in (("static", "libDsp.a"), ("shared", "Dsp.dll")):
            with self.subTest(kind), mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
                self.assertEqual(self.build("--as", kind, "--target", "windows"), (0, ""))
                made = self.package / "build" / "lib" / f"windows-{kind}"
                # What only a btrc program needs, such as `wmain` as its start, isn't for the C program.
                needs = (made / "Dsp.h").read_text().partition("The linker needs: ")[2].partition(" */")[0].split()
                program = self.root / f"{kind}.exe"
                done = subprocess.run([str(compiler), f"-I{made}", str(source), str(made / name), *needs,
                                       "-o", str(program)], capture_output=True, text=True)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                # The program looks for a shared library by the name that the library has inside.
                self.assertEqual(b"Dsp.dll\0" in program.read_bytes(), kind == "shared")

    def test_a_shared_library(self):
        made = self.library("shared")
        self.assertEqual(sorted(path.name for path in made.iterdir()), ["Dsp.h", SHARED])
        self.runs(made, f"-L{made}", "-lDsp", f"-Wl,-rpath,{made}")

    @unittest.skipUnless(shutil.which("nm"), "needs nm")
    def test_a_shared_library_hides_what_it_does_not_export(self):
        dynamic = [] if sys.platform == "darwin" else ["-D", "--defined-only"]
        listed = subprocess.run(["nm", "-g", *dynamic, str(self.library("shared") / SHARED)], capture_output=True,
                                text=True, check=True).stdout
        names = {line.split()[-1].removeprefix("_") for line in listed.splitlines() if line.split()[-2:-1] != ["U"]}
        self.assertEqual({name for name in names if "dsp" in name.lower() or "btrc" in name},
                         {"dsp_gain", "dsp_loud", "dsp_nothing", "dsp_half", "dsp_reset", "Dsp_error"})

    def test_a_btrc_program_opens_a_library_that_btrc_built(self):
        made, uses = self.library("shared"), self.root / "Uses"
        uses.mkdir()
        shutil.copy(made / "Dsp.h", uses)
        for name, text in (("btrc.toml", OPENS + "\n" + manifest("Uses", "Library.Core")),
                           ("Program.btrc", PROGRAM)):
            (uses / name).write_text(text)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["bind", str(uses), "--store", str(self.root / "store")]), 0)
        result = build(str(uses), str(self.root / "store"), 1)
        self.assertEqual(result.diagnostics, [])
        place = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
        for folder, line in ((made, "1.5 true\n"), (uses, "no library\n")):
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=30,
                                  env={**os.environ, place: str(folder)})
            self.assertEqual((done.returncode, done.stderr, done.stdout), (0, "", line))

    def test_the_header_has_the_functions_that_are_marked(self):
        header = (self.library("static") / "Dsp.h").read_text()
        body = header[header.index('extern "C" {\n#endif\n\n') + 21:header.index("\n\n#ifdef __cplusplus\n}")]
        self.assertEqual(body.strip().splitlines(), [
            "double dsp_gain(double level, float factor);",
            "bool dsp_loud(double level);",
            "void dsp_nothing(void);",
            "int32_t dsp_half(int64_t dividend, int64_t *result);  /* 0, or 1 for an error */",
            "int32_t dsp_reset(bool fails);  /* 0, or 1 for an error */",
            "",
            "/* The text of the last error in this thread, until it calls the library again. */",
            "const char *Dsp_error(void);"])

    def test_a_library_without_a_marked_function_is_an_error(self):
        (self.package / "Gain.btrc").write_text(VALUE)
        self.assertEqual(self.build("--as", "shared"), (
            1, "error E0113: a library has functions for C, marked with '@exported', and this one has none\n"))

    def test_two_functions_with_one_name_are_an_error(self):
        (self.package / "Gain.btrc").write_text('@exported("f") ' + VALUE)
        (self.package / "Scaled.btrc").write_text('@exported("f") ' + VALUE.replace("f(", "g("))
        self.assertEqual(self.build("--as", "static"), (
            1, "error E0111: two functions have the name 'f' for C: Dsp.Gain.f and Dsp.Scaled.g\n"))
        (self.package / "Gain.btrc").write_text('@exported("Dsp_error") ' + VALUE)
        self.assertEqual(self.build("--as", "static"), (
            1, "error E0111: two functions have the name 'Dsp_error' for C: the one that gives the text of an "
               "error and Dsp.Gain.f\n"))

    def test_what_can_not_be_marked(self):
        kind = "'@exported' is for a function that other packages can use, without type parameters and not inline"
        types = "bool, i8, i16, i32, i64, u8, u16, u32, u64, f32, f64"
        for mark, declaration, message in (
                ("f", VALUE.removeprefix("public "), kind),
                ("f", "public T f<T>(T value) {\n\treturn value;\n}\n", kind),
                ("f", "public class F {\n}\n", kind),
                ("f", "@inline " + VALUE, kind),
                ("f", 'public string f() {\n\treturn "";\n}\n',
                 f"C can't have the type 'string' in a function of a library, only {types}"),
                ("f", VALUE.replace("value", "result"),
                 "this function can throw, so C gets its result through a parameter with the name 'result'"),
                ("int", VALUE, "'int' can't be the name of a function for C"),
                ("a__b", VALUE, "'a__b' can't be the name of a function for C"),
                ("a-b", VALUE, "'a-b' can't be the name of a function for C")):
            with self.subTest(mark=mark, declaration=declaration):
                (self.package / "Gain.btrc").write_text(f'@exported("{mark}") {declaration}')
                status, said = self.build("--as", "static")
                self.assertEqual(status, 1)
                self.assertRegex(said, r"^Gain\.btrc:1:\d+: error E0122: ")
                self.assertIn(message, said)

    def test_a_program_is_no_library(self):
        (self.package / "Program.btrc").write_text('void main() {\n\tConsole.print("hello");\n}\n')
        self.assertEqual(self.build("--as", "static"), (
            1, "error E0113: a library has no `main`, and Program.btrc has one\n"))
        self.assertEqual(self.build(), (0, ""))
        status, said = self.build("--as", "program")
        self.assertEqual(status, 1)
        self.assertRegex(said, r"^btrc-build: --as takes static or shared for \w+, not 'program'\n$")

    def test_a_package_without_a_program_is_compiled_as_a_whole(self):
        said = "btrc-build: Dsp has no `main`, so there's no program: all of its code compiles\n"
        self.assertEqual(self.build(), (0, said))
        made = {path.name for path in (self.package / "build").rglob("*.o")}
        self.assertLessEqual({"Dsp.Gain.o", "Dsp.Scaled.o"}, made)
        self.assertFalse((self.package / "build" / "bin").exists())
        self.assertEqual(self.build(), (0, said))  # and when nothing has changed
        (self.package / "Scaled.btrc").write_text(SCALED.replace("factor);", "factr);"))
        status, wrong = self.build()
        self.assertEqual(status, 1)
        self.assertRegex(wrong, r"^Scaled\.btrc:2:\d+: error E0101: ")

    def test_a_target_without_a_compiler_is_an_error_that_says_what_is_missing(self):
        # A compiler that knows only this system.
        status, said = self.build("--target", "windows")
        self.assertEqual(status, 1)
        self.assertRegex(said, r"^btrc-build: this C compiler makes no program for windows, only the C in .*"
                               r"/build/windows: .*error")
        self.assertIn('Zig has a compiler that does: BTRC_CC="zig cc -target x86_64-windows-gnu"', said)
        self.assertTrue(list((self.package / "build" / "windows").glob("*.c")))

    def test_a_compiler_that_somebody_ends_is_asked_again_by_the_next_build(self):
        compiler, mark = self.root / "cc", self.root / "ended"
        # Only a probe compiles for another system before there is C of the package.
        compiler.write_text(f"""#!/bin/sh
case "$*" in *-###*|*--version*) ;; *-c*) [ -e {mark} ] || {{ : > {mark}; kill -TERM $$; }};; esac
exec {shutil.which("cc")} "$@"
""")
        compiler.chmod(0o755)
        with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
            status, said = self.build("--target", "windows")
            self.assertEqual((status, mark.exists()), (1, True))
            self.assertIn(f"{compiler} was ended by signal 15, so try again", said)
            self.assertNotIn("makes no program", said)
            status, said = self.build("--target", "windows")
        self.assertRegex(said, "this C compiler makes no program for windows, only the C in .*: .*error")

    def test_a_program_that_takes_too_long_is_named_with_its_time(self):
        slow = self.root / "slow"
        slow.write_text("#!/bin/sh\nexec sleep 20\n")
        slow.chmod(0o755)
        job = {"cc": [str(slow)], "flags": [], "program": "int main(void) { return 0; }\n"}
        with mock.patch.object(toolchain, "SECONDS", 0.5):
            for asks in (lambda: toolchain.start([str(slow)]), lambda: toolchain.probe(job),
                         lambda: toolchain.ask([str(slow)], Store(self.root / "store"), None)):
                with self.assertRaisesRegex(toolchain.Stopped, f"^{slow} took longer than 0.5 seconds"):
                    asks()


if __name__ == "__main__":
    os.environ.pop("BTRC_CC", None)
    unittest.main()
