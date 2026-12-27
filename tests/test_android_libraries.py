"""An app for Android has the shared libraries in its APK that its package names with `file`, and those that they need.

It runs the app on Android 16 and 10 in Google's emulator, which only runs on Linux. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_android_libraries
"""

import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from manifests import manifest, tables
from tests.android_app import packed
from tests.devices import device, run_on

SIDES = "int side_of(int side);\n"
SHAPES = "int shape_area(int side);\n"
PROGRAM = """import Library.Core.Text.ConsoleOutput;
import Shapes.{Raw, RawActivity};

/// Its function has this object too, so both stay after `main` has returned. Only then does Android give the program its activity.
class Shown {
	private ShapesActivity? life = null;

	Shown() {}

	void begin() {
		self.life = ShapesActivity((activity, _state) => {
			if (activity != null && self.life != null) {
				try {
					Console.print(f"> {shape_area(3)} {shape_area(4)}");
					ConsoleOutput.flush();
					Activity_finishAndRemoveTask(activity);
				} catch (IError ignored) {}
			}
		});
	}
}

void main() {
	Shown().begin();
}
"""
TABLES = """[app]
name = "Shapes"
identifier = "btrc.shapes"

[[native.bindings]]
module = "Shapes.Raw"
conventions = "c"
header = ["native/shapes.h"]
symbols = ["shape_area"]

[[native.bindings]]
module = "Shapes.RawActivity"
os = ["android"]
sdk-jar = ["platforms/android-36/android.jar"]
symbols = ["android/app/Activity.finishAndRemoveTask"]

[native.bindings.resources]
Activity = { types = ["Landroid/app/Activity;"] }

[[native.bindings.delegates]]
name = "ShapesActivity"
made-by = "system"
thread = "caller"
super = "android/app/Activity"
methods = [{ name = "created", selector = "onCreate", super = "first" }]
"""


class AndroidLibraries(unittest.TestCase):
    def setUp(self):
        self.phone = device("android")
        if why := self.phone.missing():
            self.skipTest(f"no android here: {why}")
        folder = tempfile.TemporaryDirectory(prefix="btrc-android-libraries-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def package(self, shapes: str) -> Path:
        """An app with a library that is called `shapes`, and with libsides.so, which that one needs."""
        package = self.root / shapes / "Shapes"
        native = package / "native"
        native.mkdir(parents=True)
        (package / "btrc.toml").write_text(manifest("Shapes", "Library.Core", native=True))
        tables(package, TABLES + "".join(f'\n[[native.libraries]]\nfile = "native/{name}"\n' for name in (shapes, "libsides.so")))
        (package / "Main.btrc").write_text(PROGRAM)
        (native / "shapes.h").write_text(SHAPES)
        (self.root / "sides.c").write_text(SIDES + "int side_of(int side) { return side; }\n")
        (self.root / "shapes.c").write_text(SIDES + SHAPES + "int shape_area(int side) { return side_of(side) * side_of(side); }\n")
        command = [*self.phone.compiler()[0], "-shared", "-fPIC", "-Wl,-z,max-page-size=16384"]
        for name, source, *more in (("libsides.so", "sides.c"), (shapes, "shapes.c", native / "libsides.so")):
            subprocess.run([*command, self.root / source, *more, f"-Wl,-soname,{name}", "-o", native / name], check=True)
        return package

    def test_an_app_has_its_libraries_and_runs(self):
        apk = packed(self.phone, self.package("libshapes.so"), self.root)
        with zipfile.ZipFile(apk) as archive:
            there = [each for each in archive.infolist() if each.filename.startswith("lib/")]
        self.assertEqual(sorted(each.filename for each in there), [f"lib/x86_64/{name}.so" for name in ("libmain", "libshapes", "libsides")])
        whole = apk.read_bytes()
        for each in there:
            with self.subTest(each.filename):
                # Android maps them from the APK, so they aren't compressed, and each begins with a page. A head of 30 bytes says at its end
                # how long the name and the extra field are that come before the library.
                name, extra = (int.from_bytes(whole[at:at + 2], "little") for at in (each.header_offset + 26, each.header_offset + 28))
                start = each.header_offset + 30 + name + extra
                self.assertEqual((each.compress_type, start % 16384, whole[start:start + 4]), (zipfile.ZIP_STORED, 0, b"\x7fELF"))
        for name in ("android", "android-10"):
            with self.subTest(name):
                done = run_on(name, apk, timeout=180)
                self.assertEqual((done.exit, [line for line in done.output.splitlines() if line.startswith("> ")]), (0, ["> 9 16"]), done.output)

    def test_a_name_that_android_does_not_take_is_an_error(self):
        # Android leaves such a file out when it installs the app, and the app then ends at its start.
        package = self.package("libshapes.so.2")
        with self.assertRaises(subprocess.CalledProcessError) as wrong:
            packed(self.phone, package, self.root)
        self.assertEqual(wrong.exception.cmd[1], "apk")  # and not a command before it


if __name__ == "__main__":
    unittest.main()
