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

from btrc import cli
from btrc.build import build
from manifests import manifest

SHARED = "libDsp.dylib" if sys.platform == "darwin" else "libDsp.so"
GAIN = """public @noThrow f64 gain(f64 level, f32 factor) {
	return scaled(level, factor);
}

public @noThrow bool loud(f64 level) {
	return level > 1.0;
}

public @noThrow void nothing() {
}

public i64 half(i64 value) {
	if (value % 2 != 0) {
		throw Error("odd");
	}
	return value / 2;
}

public string named(i64 value) {
	return f"{value}";
}

public T same<T>(T value) {
	return value;
}
"""
SCALED = """@noThrow f64 scaled(f64 value, f32 factor) {
	return value * f64(factor);
}
"""
USES = """#include <stdio.h>
#include "Dsp.h"
int main(void) {
	Dsp__Gain__nothing();
	printf("%.1f %d %d\\n", Dsp__Gain__gain(3.0, 0.5f), Dsp__Gain__loud(2.0), Dsp__Gain__loud(0.5));
	return 0;
}
"""


OPENS = """[[native.libraries]]
load = ["libDsp.dylib", "libDsp.so"]
modules = ["Uses.RawDsp"]

[[native.bindings]]
module = "Uses.RawDsp"
conventions = "c"
header = ["names.h"]
include-dirs = ["."]
declarations = ["dsp.toml"]
symbols = ["gain", "loud"]
"""
# No name in btrc has two underscores in it, so a header gives the functions other names.
NAMES = """#include "Dsp.h"
#define gain Dsp__Gain__gain
#define loud Dsp__Gain__loud
"""
PROGRAM = """import Uses.RawDsp;

void main() {
	if (RawDspLibrary.isLoaded()) {
		Console.print(f"{gain(3.0, 0.5)} {loud(2.0)}");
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
        self.assertEqual((done.returncode, done.stderr, done.stdout), (0, "", "1.5 1 0\n"))

    def test_a_static_library(self):
        made = self.library("static")
        self.assertEqual(sorted(path.name for path in made.iterdir()), ["Dsp.h", "libDsp.a"])
        needs = (made / "Dsp.h").read_text().partition("The linker needs: ")[2].partition(" */")[0].split()
        self.assertIn("-lm", needs)
        self.runs(made, str(made / "libDsp.a"), *needs)

    @unittest.skipUnless(shutil.which("zig"), "needs zig, as a C compiler for Windows")
    def test_libraries_for_windows(self):
        compiler, source = self.root / "cc", self.root / "uses.c"
        compiler.write_text('#!/bin/sh\nexec zig cc -target x86_64-windows-gnu "$@"\n')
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

    def test_a_btrc_program_opens_a_library_that_btrc_built(self):
        made, uses = self.library("shared"), self.root / "Uses"
        uses.mkdir()
        shutil.copy(made / "Dsp.h", uses)
        for name, text in (("package.btrd", "package Uses;\n\ndependency Library.Core;\n"), ("btrc.toml", OPENS),
                           ("Program.btrc", PROGRAM), ("names.h", NAMES)):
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

    def test_the_header_says_what_it_leaves_out_and_why(self):
        header = (self.library("static") / "Dsp.h").read_text()
        body = header[header.index('extern "C" {\n#endif\n\n') + 21:header.index("\n\n#ifdef __cplusplus\n}")]
        self.assertEqual(body.strip().splitlines(), [
            "double Dsp__Gain__gain(double level, float factor);",
            "bool Dsp__Gain__loud(double level);",
            "void Dsp__Gain__nothing(void);",
            "/* Dsp.Gain.half isn't here: it isn't @noThrow */",
            "/* Dsp.Gain.named isn't here: C doesn't have its types */",
            "/* Dsp.Gain.same isn't here: it's generic */"])

    def test_a_program_is_no_library(self):
        (self.package / "Program.btrc").write_text('void main() {\n\tConsole.print("hello");\n}\n')
        self.assertEqual(self.build("--as", "static"), (
            1, "error E0113: a library has no `main`, and Program.btrc has one\n"))
        self.assertEqual(self.build(), (0, ""))
        status, said = self.build("--as", "program")
        self.assertEqual(status, 1)
        self.assertRegex(said, r"^btrc-build: --as takes static or shared for \w+, not 'program'\n$")

    def test_a_target_without_a_compiler_is_an_error_that_says_what_is_missing(self):
        # A compiler that knows only this system.
        status, said = self.build("--target", "windows")
        self.assertEqual(status, 1)
        self.assertRegex(said, r"^btrc-build: this C compiler makes no program for windows, only the C in .*"
                               r"/build/windows: .*error")
        self.assertIn("BTRC_CC names another compiler", said)
        self.assertTrue(list((self.package / "build" / "windows").glob("*.c")))


if __name__ == "__main__":
    os.environ.pop("BTRC_CC", None)
    unittest.main()
