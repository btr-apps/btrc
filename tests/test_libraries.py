"""A program is linked with the libraries that its package's `btrc.toml` names, and with C that the package has.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import real_headers
import linux_programs
from btrc import cli, conventions, loader, templates
from btrc.build import build
from manifests import manifest, tables

ROOT = Path(__file__).resolve().parent.parent
MAC = sys.platform == "darwin"
SHARED = "libshapes.dylib" if MAC else "libshapes.so.2"
NAMED = f"-Wl,-install_name,@rpath/{SHARED}" if MAC else f"-Wl,-soname,{SHARED}"
HEADER = "int shape_area(int side);\nint shape_count(void);\n"
SOURCE = """#include <math.h>
#ifdef SHAPES  /* a DLL that doesn't say what it exports has all in it, also what it got of the C runtime */
SHAPES int shape_area(int side);
SHAPES int shape_count(void);
#endif
#include "shapes.h"
#include "inner/scale.h"
static int count;
int shape_area(int side) { count++; return (int)sqrt((double)side * side * side * side) * SCALE; }
int shape_count(void) { return count; }
"""
PROGRAM = """import Shapes.Raw;

void main() {
	Console.print(f"{shape_area(3)} {shape_area(4)} {shape_count()}");
}
"""
BINDING = """[[native.bindings]]
module = "Shapes.Raw"
conventions = "c"
header = ["native/shapes.h"]
symbols = ["shape_area", "shape_count"]

[[native.libraries]]
"""
ZIG = str((real_headers.zig() or [""])[0])


class Libraries(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.package = self.root / "Shapes"
        self.write("btrc.toml", manifest("Shapes", "Library.Core", native=True))
        self.write("Program.btrc", PROGRAM)
        self.write("native/shapes.h", HEADER)

    def write(self, name: str, text: str) -> Path:
        path = self.package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def sources(self) -> None:
        self.write("native/shapes.c", SOURCE)
        self.write("native/parts/inner/scale.h", "#ifndef SCALE\n#define SCALE 1\n#endif\n")

    def library(self, name: str, *flags: str, cc: str = shutil.which("cc"), ar=(shutil.which("ar"),)) -> Path:
        """Builds the library outside the package, as somebody else would have."""
        self.sources()
        made = self.root / "made"
        made.mkdir(exist_ok=True)
        native = self.package / "native"
        cc = [cc, "-fPIC", f"-I{native / 'parts'}"]
        if name.endswith(".a"):
            subprocess.run([*cc, "-c", str(native / "shapes.c"), "-o", str(made / "shapes.o")], check=True)
            subprocess.run([*ar, "rcs", str(made / name), str(made / "shapes.o")], check=True)
        else:
            subprocess.run([*cc, "-shared", str(native / "shapes.c"), "-lm", *flags, "-o", str(made / name)],
                           check=True)
        shutil.rmtree(native / "parts")
        (native / "shapes.c").unlink()
        return made / name

    def build(self, libraries: str, **options):
        tables(self.package, BINDING + libraries)
        return build(str(self.package), str(self.root / "store"), 1, **options)

    def prints(self, result, line: str, **environment) -> None:
        self.assertEqual(result.diagnostics, [])
        # From another folder, so that a library is found by where the program is and not by where it was started.
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=30, cwd="/",
                              env={**os.environ, **environment})
        self.assertEqual((done.returncode, done.stderr, done.stdout), (0, "", line + "\n"))

    def refuses(self, libraries: str, *messages: str) -> None:
        said = self.build(libraries).diagnostics
        self.assertEqual([each for each in said if each.startswith("btrc.toml:")], list(messages), said)

    def test_a_static_library_of_the_package(self):
        shutil.copy(self.library("libshapes.a"), self.package / "native")
        self.prints(self.build('file = "native/libshapes.a"\nmodules = ["Shapes.Raw"]\n'), "9 16 2")

    def test_a_shared_library_of_the_package_goes_with_the_program(self):
        shutil.copy(self.library(SHARED, NAMED), self.package / "native")
        result = self.build(f'file = "native/{SHARED}"\nmodules = ["Shapes.Raw"]\n')
        self.prints(result, "9 16 2")
        self.assertEqual([Path(path).name for path in result.outputs], [SHARED])
        # The program and its library run from any other folder too.
        moved = self.root / "moved"
        moved.mkdir()
        for path in (result.executable, *result.outputs):
            shutil.move(path, moved)
        result.executable = str(moved / Path(result.executable).name)
        self.prints(result, "9 16 2")
        # A program of another package gets the library if it uses the module, and not otherwise.
        (self.package / "Program.btrc").rename(self.root / "Program.btrc")
        other = self.root / "Other"
        other.mkdir()
        (other / "btrc.toml").write_text(manifest("Other", "Library.Core", folders={"Shapes": "../Shapes"}))
        for text, printed, outputs in (((self.root / "Program.btrc").read_text(), "9 16 2", [SHARED]),
                                       ('void main() {\n\tConsole.print("alone");\n}\n', "alone", [])):
            (other / "Program.btrc").write_text(text)
            result = build(str(other), str(self.root / "store"), 1)
            self.prints(result, printed)
            self.assertEqual([Path(path).name for path in result.outputs], outputs)
            self.assertEqual((Path(result.executable).parent / SHARED).exists(), bool(outputs))

    def test_a_packed_app_has_it_and_runs_in_any_folder(self):
        shutil.copy(self.library(SHARED, NAMED), self.package / "native")
        tables(self.package, f'[app]\nname = "My Shapes"\nidentifier = "org.example.shapes"\n\n{BINDING}file = "native/{SHARED}"\n')
        out, moved = self.root / "out", self.root / "moved"
        self.assertEqual(cli.main(["bundle", str(self.package), "--out", str(out), "--jobs", "1", "--store", str(self.root / "store")]), 0)
        moved.mkdir()
        if MAC:
            shutil.move(out / "My Shapes.app", moved)
            program = moved / "My Shapes.app/Contents/MacOS/Shapes"
            start = [program]
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(program.with_name(SHARED))], check=True)
        else:
            subprocess.run(["tar", "-xzf", str(out / "My Shapes.tar.gz"), "-C", str(moved), "--strip-components=1"], check=True)
            program = moved / "bin/Shapes"
            # Another app's library with that name. The folder is the same for the programs of all apps.
            (moved / "bin" / SHARED).write_bytes(b"of another app")
            [built] = (self.package / "build/bin").rglob("Shapes")
            built, packed = (linux_programs.read(each.read_bytes()) for each in (built, program))
            self.assertRegex(packed.loader, "^/lib")
            self.assertEqual(Path(packed.loader).name, Path(built.loader).name)
            self.assertEqual({each.partition("/")[0] for each in packed.folders}, {"$ORIGIN"})
            for file in (program, moved / "lib/Shapes" / SHARED):
                self.assertNotIn("/nix/store", str(linux_programs.read(file.read_bytes())))
            # NixOS has no loader where every other system has it, so this computer's own starts the program.
            start = [built.loader, "--library-path", str(Path(built.loader).parent), str(program)]
        shutil.rmtree(self.package)
        shutil.rmtree(out)
        done = subprocess.run(start, capture_output=True, text=True, timeout=30, cwd="/")
        self.assertEqual((done.returncode, done.stderr, done.stdout), (0, "", "9 16 2\n"))

    @unittest.skipUnless(ZIG, "needs zig, as a C compiler for other systems")
    def test_zig_links_it_for_other_systems(self):
        # Each linker looks for a library in its own way, so this machine's own says nothing about the others.
        for system, target, shared, flags in (
                ("x86_64-linux-gnu", "linux", "libshapes.so.2", ["-Wl,-soname,libshapes.so.2"]),
                ("x86_64-linux-musl", "linux", "libshapes.so.2", ["-Wl,-soname,libshapes.so.2"]),
                ("x86_64-windows-gnu", "windows", "shapes.dll", ["-DSHAPES=__declspec(dllexport)"])):
            compiler = self.root / system
            compiler.write_text(f'#!/bin/sh\nexec {ZIG} cc -target {system} "$@"\n')
            compiler.chmod(0o755)
            for name in ("libshapes.a", shared):
                with self.subTest(system=system, name=name), mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
                    made = self.library(name, *flags, cc=str(compiler), ar=(ZIG, "ar"))
                    shutil.copy(made, self.package / "native")
                    result = self.build(f'file = "native/{name}"\n', target=target)
                    self.assertEqual(result.diagnostics, [])
                    self.assertEqual([Path(path).name for path in result.outputs], [name] * (name == shared))
                    self.assertEqual(f"{shared}\0".encode() in Path(result.executable).read_bytes(), name == shared)
                    if (system, name, sys.platform, os.uname().machine) == (
                            "x86_64-linux-musl", "libshapes.a", "linux", "x86_64"):
                        self.prints(result, "9 16 2")  # it needs nothing from the system

    @unittest.skipUnless(ZIG, "needs zig, as a C compiler for other processors")
    def test_each_processor_has_a_library_of_its_own(self):
        processors, name = ("x86_64", "aarch64"), "libshapes.so.2"
        compilers, there, built = {}, {}, {}
        for each in processors:
            compilers[each] = self.write(f"../zig-{each}", f'#!/bin/sh\nexec {ZIG} cc -target {each}-linux-gnu "$@"\n')
            compilers[each].chmod(0o755)
            made = self.library(name, f"-Wl,-soname,{name}", cc=str(compilers[each]))
            there[each] = self.package / "native" / each / name
            there[each].parent.mkdir()
            shutil.copy(made, there[each])

        def make(compiler: str, processor: str):
            with mock.patch.dict(os.environ, {"BTRC_CC": str(compilers[compiler])}):
                return self.build(f'file = "native/{{processor}}/{name}"\n', target="linux", processor=processor)
        self.assertNotEqual(there["x86_64"].read_bytes(), there["aarch64"].read_bytes())
        for each in processors:
            for said in ("", each):  # what `--processor` says
                with self.subTest(each, said=said):
                    result = make(each, said)
                    self.assertEqual(result.diagnostics, [])
                    [built[each, said]] = map(Path, result.outputs)
                    self.assertEqual(built[each, said].name, name)
                    self.assertEqual(built[each, said].read_bytes(), there[each].read_bytes())
        # The second program with `--processor` has left the first one's library alone.
        self.assertEqual(built["x86_64", "x86_64"].read_bytes(), there["x86_64"].read_bytes())
        there["aarch64"].unlink()
        for said in ("", "aarch64"):
            with self.subTest("a library is missing", said=said):
                self.assertIn(f"there's no file 'native/aarch64/{name}'", "\n".join(make("aarch64", said).diagnostics))

    def test_two_shared_libraries_with_one_name(self):
        for folder in ("native", "native/other"):
            (self.package / folder).mkdir(exist_ok=True)
            shutil.copy(self.library(SHARED, NAMED), self.package / folder)
        said = self.build(f'file = "native/{SHARED}"\n\n[[native.libraries]]\nfile = "native/other/{SHARED}"\n')
        self.assertIsNone(said.executable)
        self.assertIn(f"{self.package}/native/{SHARED} and {self.package}/native/other/{SHARED} "
                      "can't both be beside the program", "\n".join(said.diagnostics))

    def test_c_sources_of_the_package(self):
        self.sources()
        entry = 'sources = ["native/shapes.c"]\ninclude-dirs = ["native/parts"]\n'
        self.prints(self.build(entry), "9 16 2")
        self.assertEqual(self.build(entry).ran(), [])
        # A header of the package is a part of what the source says.
        self.write("native/parts/inner/scale.h", "#ifndef SCALE\n#define SCALE 2\n#endif\n")
        result = self.build(entry)
        self.assertEqual(result.ran(), ["compile native/shapes.c", "link Shapes"])
        self.prints(result, "18 32 2")
        self.prints(self.build(entry + 'defines = { SCALE = "3" }\n'), "27 48 2")
        # C that reads a file which btrc doesn't know about could change without another build.
        outside = self.root / "outside.h"
        outside.write_text("#define SCALE 5\n")
        self.write("native/parts/inner/scale.h", f'#include "{outside}"\n')
        self.assertEqual(self.build(entry).diagnostics, [
            f"error E0900: compile native/shapes.c: it includes {outside}, which isn't a .h file of its package"])

    # The store has an object under the hash of its source, and every build of this machine takes it from there.
    def test_a_c_source_that_is_saved_while_the_compiler_runs(self):
        self.sources()
        entry = 'sources = ["native/shapes.c"]\ninclude-dirs = ["native/parts"]\n'
        scale, saved = self.package / "native/parts/inner/scale.h", self.root / "scale.h"
        first = scale.read_text()
        saved.write_text(first.replace("SCALE 1", "SCALE 2"))
        compiler = self.root / "cc"
        compiler.write_text(f'#!/bin/sh\ncase " $* " in *"/shapes.c "*) [ -e "{saved}" ] && mv "{saved}" "{scale}";; '
                            f'esac\nexec "{shutil.which("cc")}" "$@"\n')
        compiler.chmod(0o755)
        with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
            self.prints(self.build(entry), "18 32 2")
            scale.write_text(first)
            self.prints(self.build(entry), "9 16 2")

    def test_a_library_of_the_system(self):
        name = [] if MAC else [f"-Wl,-soname,{SHARED}"]
        made = self.library(SHARED, *name)
        if not MAC:
            (made.parent / "libshapes.so").symlink_to(made.name)
        place = {"DYLD_LIBRARY_PATH" if MAC else "LD_LIBRARY_PATH": str(made.parent)}
        with mock.patch.dict(os.environ, {"LIBRARY_PATH": str(made.parent)}):
            self.prints(self.build('system = "shapes"\n'), "9 16 2", **place)

    @unittest.skipUnless(MAC, "only Apple's systems have frameworks")
    def test_a_framework(self):
        self.write("native/shapes.h", "double CFAbsoluteTimeGetCurrent(void);\n")
        self.write("Program.btrc", "import Shapes.Raw;\n\nvoid main() {\n"
                                   "\tConsole.print(CFAbsoluteTimeGetCurrent() > 0.0);\n}\n")
        entry = BINDING.replace('"shape_area", "shape_count"', '"CFAbsoluteTimeGetCurrent"')
        tables(self.package, entry + 'framework = "CoreFoundation"\n')
        self.prints(build(str(self.package), str(self.root / "store"), 1), "true")

    def test_pkg_config_says_where_a_library_and_its_headers_are(self):
        made = self.library("libshapes.a")
        headers = self.root / "headers"
        headers.mkdir()
        shutil.move(self.package / "native" / "shapes.h", headers / "shapes.h")
        tools = self.root / "tools"
        tools.mkdir()
        (made.parent / "shapes-2.pc").write_text("")
        (tools / "pkg-config").write_text(
            '#!/bin/sh\nfor name; do :; done\n'
            '[ "$name" = shapes-2 ] || { echo "No package \'$name\' found" >&2; exit 1; }\n'
            f'case $1 in --variable=pcfiledir) echo {made.parent} ;;\n'
            f'*) echo "-I{headers} -L{made.parent} -lshapes" ;; esac\n')
        (tools / "pkg-config").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}):
            entry = BINDING.replace("native/shapes.h", "shapes.h").replace("header =", "sdk-header =")
            tables(self.package, entry + 'pkg-config = "shapes-2"\nmodules = ["Shapes.Raw"]\n')
            self.prints(build(str(self.package), str(self.root / "store"), 1), "9 16 2")
            self.refuses('pkg-config = "shapes-3"\n',
                         "btrc.toml: error E0144: Shapes.Raw: cannot locate header 'native/shapes.h'",
                         "btrc.toml:8:1: error E0144: pkg-config doesn't have 'shapes-3': No package 'shapes-3' found")

    @unittest.skipUnless(shutil.which("pkg-config") and not subprocess.run(
        ["pkg-config", "--exists", "sqlite3"], capture_output=True).returncode, "pkg-config doesn't have sqlite3 here")
    def test_sqlite(self):
        self.write("Program.btrc", "import Shapes.Raw;\n\nvoid main() {\n"
                                   "\tConsole.print(sqlite3_libversion_number() > 3000000);\n}\n")
        entry = BINDING.replace('"shape_area", "shape_count"', '"sqlite3_libversion_number"').replace(
            'header = ["native/shapes.h"]', 'sdk-header = ["sqlite3.h"]')
        tables(self.package, entry + 'pkg-config = "sqlite3"\nmodules = ["Shapes.Raw"]\n')
        self.prints(build(str(self.package), str(self.root / "store"), 1), "true")

    def test_what_cannot_be_linked_is_an_error_with_its_line(self):
        shutil.copy(self.library(SHARED), self.package / "native")
        self.write("native/libscript.a", "INPUT(/etc/passwd)\n")
        ways = "load, system, framework, pkg-config, file, sources"
        system = "macos" if MAC else "linux"
        for libraries, line, message in (
                ('file = "native/libgone.a"\n', 8, "there's no file 'native/libgone.a'"),
                ('file = "native/libscript.a"\n', 8, f"'native/libscript.a' isn't a library for {system}"),
                (f'file = "native/{SHARED}"\n', 8, f"'native/{SHARED}' doesn't have the name "
                 f"{'@rpath/' * MAC}{SHARED} in it, so a program wouldn't find it"),
                ('file = "../libshapes.a"\n', 8,
                 "'../libshapes.a' in 'native.libraries.file' isn't a path inside the package"),
                ('sources = [\n"native/gone.c"]\n', 8, "there's no file 'native/gone.c'"),
                ('system = "-Wl,x"\n', 8, "'-Wl,x' in 'native.libraries.system' isn't the name of a library"),
                ('modules = ["Shapes.Raw"]\n', 7, f"a library has one of {ways}, and this one has none for {system}"),
                ('system = "a"\nfile = "native/libscript.a"\n', 8,
                 f"a library has one of {ways}, and this one has system and file for {system}"),
                ('system = "a"\nmodules = ["Shapes.Away"]\n', 9,
                 "no [[native.bindings]] of this package makes 'Shapes.Away'"),
                *([] if MAC else [('framework = "Shapes"\n', 8, "linux has no framework")])):
            with self.subTest(libraries=libraries):
                self.refuses(libraries, f"btrc.toml:{line}:1: error E0144: {message}")

    def test_one_system_can_have_another_library(self):
        self.sources()
        here, there = ("macos", "linux") if MAC else ("linux", "macos")
        self.prints(self.build(f'system = "gone"\non.{here}.sources = ["native/shapes.c"]\n'
                               f'on.{here}.include-dirs = ["native/parts"]\non.{there}.file = "native/gone.a"\n'),
                    "9 16 2")


class Stdlib(unittest.TestCase):
    """A program that uses the stdlib is linked only with what its operating system has itself. It opens everything
    else when it runs, if it's there."""

    HAS = {"pthread", "dl", "m", "log", "objc"}
    ANDROID = {"aaudio"}
    WINDOWS = set(("m kernel32 ws2_32 winhttp bcrypt crypt32 ole32 shell32 user32 gdi32 dwmapi d3d12 dxgi iphlpapi "
                   "psapi hid setupapi winusb avrt uuid winmm uxtheme d2d1 dwrite advapi32 uiautomationcore oleaut32 "
                   "shlwapi shcore api-ms-win-core-winrt-l1-1-0 api-ms-win-core-winrt-string-l1-1-0").split())

    def holds(self, target: str, flags: list[str], source: Path | None = None) -> None:
        for before, flag in zip(["", *flags], flags):
            with self.subTest(target=target, source=source, flag=flag):
                if before == "-framework":
                    self.assertTrue(not MAC or target in ("ios", "ipados") or Path("/System/Library/Frameworks", f"{flag}.framework").exists())
                elif flag.startswith("-l"):
                    self.assertIn(flag[2:], self.WINDOWS if target == "windows" else self.HAS | self.ANDROID if target == "android" else self.HAS)
                else:
                    self.assertRegex(flag, "^-(framework|shared|rdynamic|municode|s|Wl,.*|m(macosx|iphoneos)-version-min=.*)$")

    def test_it_links_only_what_the_system_has(self):
        language = loader.load(ROOT / "spec")
        for name in language.targets:
            for profile in ("", "shared", "live"):
                self.holds(name, templates.load(language, name, True).flags_of("link", profile))
        manifests = {path: tomllib.loads(path.read_text()) for path in sorted((ROOT / "stdlib").rglob("btrc.toml"))}
        own = {path.parent / each["conventions-file"] for path, data in manifests.items()
               for each in data.get("native", {}).get("bindings", ()) if "conventions-file" in each}
        for file in (None, *sorted(own)):
            for name, convention in conventions.load_conventions(language, [file] if file else ()).items():
                for rule in convention.rules_of("link_flags"):
                    self.holds(name, rule["flags"].split(","), file)
        for path, data in manifests.items():
            for library in data.get("native", {}).get("libraries", ()):
                with self.subTest(str(path)):
                    for target, entry in [(None, library), *library.get("on", {}).items()]:
                        self.assertLessEqual(entry.keys(), {"modules", "os", "on", "load", "system", "framework"})
                        for system in [target] if target else library.get("os", []):
                            named = [f"-l{entry['system']}"] if "system" in entry else ["-framework", entry["framework"]] if "framework" in entry else []
                            self.holds(system, named, path)


if __name__ == "__main__":
    unittest.main()
