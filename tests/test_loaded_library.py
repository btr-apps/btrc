"""A library that a program opens when it runs. The program is built without the library and without its header, it
starts on a computer that doesn't have the library, and it can ask.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_build import build
from btrc import cli
from manifests import manifest, tables

HEADER = """typedef struct Shape Shape;
typedef void (*ShapeFunction)(void);
Shape *shape_new(double width, double height);
void shape_free(Shape *shape);
double shape_area_v2(const Shape *shape);
#define shape_area shape_area_v2
int shape_count(void);
int shape_level(void);
int shape_gone(int value);
extern int shape_total;
#define SHAPE_KIND "square"
#define SHAPE_LIMIT 12
/* Each shape has functions of its own, and a flat one doesn't have all of them. */
ShapeFunction shape_find(Shape *shape, const char *name);
int shape_sides(const Shape *shape, int scale);
int shape_quick(const Shape *shape);
void shape_turn(Shape *shape);
"""
LIBRARY = """#include <stdlib.h>
#include <string.h>
#include "shapes.h"
struct Shape { double width, height; };
static int count;
int shape_total;
Shape *shape_new(double width, double height) {
	Shape *made = malloc(sizeof *made);
	made->width = width;
	made->height = height;
	count++;
	return made;
}
void shape_free(Shape *shape) { free(shape); count--; }
double shape_area_v2(const Shape *shape) { return shape->width * shape->height; }
int shape_count(void) { return count; }
int shape_level(void) { return 5; }
static int sides_flat(const Shape *shape, int scale) { return 4 * scale + (int)shape->width; }
static int sides_tall(const Shape *shape, int scale) { return 8 * scale + (int)shape->width; }
static int quick(const Shape *shape) { return (int)shape->height; }
static void turn(Shape *shape) { shape->width = shape->height; shape->height = 1; }
ShapeFunction shape_find(Shape *shape, const char *name) {
	int tall = shape->height > shape->width;
	if (strcmp(name, "shape_sides") == 0) { return (ShapeFunction)(tall ? sides_tall : sides_flat); }
	if (strcmp(name, "shape_quick") == 0 && tall) { return (ShapeFunction)quick; }
	return strcmp(name, "shape_turn") == 0 && tall ? (ShapeFunction)turn : NULL;
}
"""
HANDLES = """@extends(c)
convention shapes;

@map(pattern = "^(const )?Shape\\\\s*\\\\*$", name = "Shape", ownership = "unique", release = "shape_free",
	rawType = "Address<u8>", cType = "Shape *")
handle shape;
"""
LOAD = """[[native.libraries]]
load = ["libshapes.so.9", "libshapes.so"]
modules = ["Shapes.RawShapes"]

"""
BINDING = """[[native.bindings]]
module = "Shapes.RawShapes"
conventions = "shapes"
conventions-file = "shapes.btrd"
include-dirs = ["include"]
sdk-header = ["shapes.h"]
declarations = ["shapes.toml"]
symbols = ["shape_new", "shape_area", "shape_count", "shape_level", "shape_gone", "SHAPE_KIND", "SHAPE_LIMIT"]

[native.bindings.overrides]
shape_level.realtime = true
shape_count.thread = "ui"
"""
SMALL = """[[native.bindings]]
module = "Shapes.RawShapes"
conventions = "c"
header = ["include/shapes.h"]
symbols = ["shape_count"]
"""
TABLE = """
[[native.bindings.tables]]
name = "ShapeCalls"
owner = "Shape"
lookup = "shape_find"
functions = ["shape_sides", "shape_quick", "shape_turn"]

[native.bindings.overrides.shape_quick]
realtime = true
"""
PROGRAM = """import Shapes.RawShapes;

@realtime i32 level() {
	return shape_level();
}

@ui i32 counted() {
	try {
		return shape_count();
	} catch (PlatformError error) {
		return -1;
	}
}

void asked(string name, Shape shape) {
	ShapeCalls calls = ShapeCalls(shape);
	bool turns = calls.has(ShapeCallsFunction.shape_turn);
	Console.print(f"{name}: {turns}, {calls.shape_sides(shape, 3)}, {calls.shape_quick(shape)}");
	calls.shape_turn(shape);
}

void main() {
	Console.print(f"{SHAPE_KIND()} {SHAPE_LIMIT()} {level()} {counted()}");
	try {
		Shape? shape = shape_new(3.0, 4.0);
		if (shape != null) {
			Console.print(f"area {shape_area(shape)}, level {level()}, {counted()} there");
			asked("tall", shape);
			asked("flat", shape);
		}
	} catch (PlatformError error) {
		Console.print(error.message());
	}
	bool gone = RawShapesLibrary.has(RawShapesFunction.shape_gone);
	Console.print(f"{RawShapesLibrary.isLoaded()} {RawShapesLibrary.has(RawShapesFunction.shape_area)} {gone}");
	try {
		Console.print(shape_gone(1));
	} catch (PlatformError error) {
		Console.print(error.message());
	}
}
"""


class LoadedLibrary(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.package, self.include = self.root / "Shapes", self.root / "Shapes" / "include"
        self.include.mkdir(parents=True)
        for name, text in (("btrc.toml", LOAD + BINDING + TABLE + "\n" + manifest("Shapes", "Library.Core")),
                           ("shapes.btrd", HANDLES), ("Program.btrc", PROGRAM),
                           ("include/shapes.h", HEADER)):
            (self.package / name).write_text(text)
        self.bind()

    def bind(self) -> None:
        self.assertEqual(cli.main(["bind", str(self.package), "--store", str(self.root / "store")]), 0)

    def build(self):
        return build(self.package, self.root / "store", jobs=1)

    def says(self, text: str) -> list[str]:
        """What the build says about a manifest."""
        tables(self.package, text)
        return [str(each) for each in self.build().diagnostics]

    def library(self, folder: str, text: str = LIBRARY) -> Path:
        """A folder with the library, which is built only now."""
        there = self.root / folder
        there.mkdir()
        (there / "shapes.h").write_text(HEADER)
        (there / "shapes.c").write_text(text)
        subprocess.run([shutil.which("cc"), "-shared", "-fPIC", "-o", str(there / "libshapes.so"),
                        str(there / "shapes.c")], check=True)
        return there

    def prints(self, program: str, folder: Path) -> list[str]:
        """What the program prints where the system looks for libraries in this folder too."""
        name = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
        done = subprocess.run([program], capture_output=True, text=True, timeout=30,
                              env={**os.environ, name: str(folder)})
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.splitlines()

    def test_a_program_asks_for_the_library_and_calls_it(self):
        shutil.rmtree(self.include)  # a build reads the package's own declarations
        result = self.build()
        self.assertEqual(result.diagnostics, [])
        # Code for the UI thread and realtime code never wait for a library to open.
        lacks = "this computer has no library with this function"
        alone = ["square 12 0 -1", f"shape_new: {lacks}", "false false false", f"shape_gone: {lacks}"]
        self.assertEqual(self.prints(result.executable, self.root), alone)
        self.assertEqual(self.prints(result.executable, self.library("there")), [
            "square 12 0 -1", "area 12, level 5, 1 there", "tall: true, 27, 4", "flat: false, 16, 0",
            "shape_turn: the library has no such function for this object", "true true false", f"shape_gone: {lacks}"])
        # Without the function that gives a shape back, it's another library.
        text = LIBRARY.replace("void shape_free(Shape *shape) {", "void shape_lost(Shape *shape) {")
        self.assertEqual(self.prints(result.executable, self.library("lacks", text)), alone)

    def test_realtime_code_cannot_open_the_library(self):
        (self.package / "Program.btrc").write_text("""import Shapes.RawShapes;

@realtime bool ready() {
	return RawShapesLibrary.isLoaded();
}

void main() {
	Console.print(ready());
}
""")
        said = "\n".join(map(str, self.build().diagnostics))
        for effect in ("allocates", "blocks"):
            self.assertIn(f"'ready' forbids '{effect}', reached '{effect}' via ready > ", said)

    def test_what_a_program_cannot_open(self):
        (self.package / "Program.btrc").write_text("void main() {\n}\n")
        for text, message in (
                (LOAD + BINDING.replace('"SHAPE_KIND"', '"shape_total"'),
                 "'shape_total' is a variable, and a program can open only the functions of a library"),
                (LOAD + BINDING + TABLE.replace('"Shape"', '"Circle"'),
                 "table 'ShapeCalls': no function of the module takes or gives a 'Circle'"),
                (LOAD + BINDING + TABLE.replace("shape_find", "shape_count"),
                 "table 'ShapeCalls': 'shape_count' has to be a function that takes an object and the name of a "),
                (LOAD + BINDING + TABLE.replace("shape_turn", "shape_away"),
                 "symbol 'shape_away' not found in declared headers/sources")):
            with self.subTest(message):
                tables(self.package, text)
                if "away" not in message:
                    self.bind()
                self.assertIn(message, "\n".join(self.says(text)))

    def test_what_is_wrong_with_a_library_is_an_error_with_its_line(self):
        wrong = [
            ('lod = ["libshapes.so"]\nmodules = ["Shapes.RawShapes"]', 1,
             "'native.libraries.lod' isn't one of its keys, which are os, modules, load, system, "),
            ('modules = ["Shapes.RawShapes"]\nload = "libshapes.so"', 2, "'native.libraries.load' has to be a list"),
            ('modules = ["Shapes.RawShapes"]\nload = [\n\t"libshapes.so",\n\t3]', 2,
             "'native.libraries.load' has to be a text"),
            ('load = ["../libshapes.so"]\nmodules = ["Shapes.RawShapes"]', 1,
             "'../libshapes.so' in 'native.libraries.load' isn't the name of a file"),
            ('load = ["libshapes.so"]\nmodules = ["Shapes.RawShapes"]\nos = ["linux", "beos"]', 3,
             "'beos' in 'native.libraries.os' isn't one of macos, linux, windows, "),
            ('modules = ["Shapes.RawShapes"]\non.beos.load = ["a.so"]', 2,
             "'native.libraries.on.beos' isn't one of its keys, which are macos, linux, windows, "),
            ('modules = ["Shapes.RawShapes"]\nos = ["linux"]\n[native.libraries.on.windows]\nload = ["a.dll"]', 3,
             "'native.libraries.on.windows' isn't one of its keys, which are linux"),
            ('modules = ["Shapes.RawShapes"]\non.windows.load = ["c:\\\\a.dll"]', 2, "isn't the name of a file"),
            ('modules = ["Shapes.RawShapes"]\n[native.libraries.on.windows]\nflags = "-la"', 3,
             "'native.libraries.on.windows.flags' isn't one of its keys, which are modules, load, system, "),
        ]
        lines, expected = SMALL.splitlines(), []
        for text, line, _ in wrong:
            lines.append("[[native.libraries]]")
            expected.append(len(lines) + line)
            lines += text.splitlines()
        # The program's import has an error too, since a manifest with errors makes no module.
        said = [each for each in self.says("\n".join(lines) + "\n") if not each.startswith("Program.btrc:")]
        self.assertEqual(len(said), len(wrong), said)
        for each, line, (text, _, message) in zip(said, expected, wrong):
            with self.subTest(text):
                self.assertTrue(each.startswith(f"btrc.toml:{line}:1: error E0144: "), each)
                self.assertIn(message, each)

    def test_each_opened_module_has_one_library(self):
        library = '[[native.libraries]]\nload = ["libshapes.so"]\nmodules = ["Shapes.RawShapes"]\n'
        (self.package / "Program.btrc").write_text("void main() {\n}\n")
        elsewhere = "windows" if sys.platform != "win32" else "web"
        self.assertEqual(self.says(SMALL + library), [])
        for more, message in (
                (library + library, "two libraries have the functions of 'Shapes.RawShapes'"),
                (library + library.replace("RawShapes", "Rav"),
                 "no [[native.bindings]] of this package makes 'Shapes.Rav'"),
                (library + f'[[native.libraries]]\non.{elsewhere}.load = ["a"]\nmodules = ["Shapes.Rav"]\n',
                 "no [[native.bindings]] of this package makes 'Shapes.Rav'")):
            with self.subTest(message):
                self.assertEqual(self.says(SMALL + more), [f"btrc.toml:11:1: error E0144: {message}"])
        [said] = self.says(SMALL + library.replace("load", f"on.{elsewhere}.load"))
        self.assertRegex(said, "^btrc.toml:6:1: error E0144: a library has one of load, .*, and this one has none for ")


if __name__ == "__main__":
    unittest.main()
