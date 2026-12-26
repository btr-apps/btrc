"""`tools/app-facts`: what each system wants to know of an app before it runs, from `[app]` in its btrc.toml.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_app_facts
"""

import configparser
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import cli  # noqa: E402
from btrc.build import build  # noqa: E402

MAIN = """
import AndroidPackage.{JavaClass, Manifest};
import AppFacts.{AppFacts, DesktopEntry, InfoPlist};
import Library.System.{File, Path};

/// Writes the files for the app in the folder `args[1]` into it.
void main(Vector<string> args) {
	AppFacts app = AppFacts(args[1]);
	File.writeText(Path.join(args[1], "Info.plist"), writeInfoPlist(app, "songs", "iPhoneOS", "17.0"));
	File.writeText(Path.join(args[1], "app.desktop"), writeDesktopEntry(app, args[2]));
	JavaClass activity = JavaClass("btrc/Songs\\nandroid/app/Activity\\nsystem");
	File.writeBytes(Path.join(args[1], "AndroidManifest.xml"), writeManifest(app, activity, false, false));
}
"""
PLAIN = '[package]\nname = "Songs"\n'
FULL = PLAIN + """
[app]
name = "Songs & <Sounds>"
identifier = "org.example.Songs"
version = "2.5"
build = 7
many-windows = true

[app.asks]
microphone = "Records what you sing & play."
notifications = "Tells you of a new song."
"""


def square(size: int) -> bytes:
    """A red picture in a PNG."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")
    head = size.to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\0\0" * size) * size)) + chunk(b"IEND", b"")


def elements(data: bytes) -> list[tuple[str, dict[str, object]]]:
    """The elements of a binary manifest with the values of their attributes: a text, a truth, or else its number."""
    def u32(at: int) -> int:
        return int.from_bytes(data[at:at + 4], "little")
    count, start = u32(16), 8 + u32(28)
    texts = []
    for i in range(count):
        at = start + u32(36 + 4 * i)
        size = int.from_bytes(data[at:at + 2], "little")
        texts.append(data[at + 2:at + 2 + 2 * size].decode("utf-16-le"))
    found, at = [], 8
    while at < len(data):
        if data[at:at + 2] == b"\x02\x01":
            values = {}
            for i in range(int.from_bytes(data[at + 28:at + 30], "little")):
                each = at + 36 + 20 * i
                kind, value = data[each + 15], u32(each + 16)
                values[texts[u32(each + 4)]] = texts[value] if kind == 3 else bool(value) if kind == 0x12 else value
            found.append((texts[u32(at + 20)], values))
        at += u32(at + 4)
    return found


class AppFactsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.room = Path(folder.name)
        package = cls.room / "writer"
        package.mkdir()
        (package / "Main.btrc").write_text(MAIN)
        (package / "btrc.toml").write_text(f"""[package]
name = "Writer"
stdlib = ["Library.Core", "Library.System"]

[dependencies]
AndroidPackage = {{ path = "{ROOT / 'tools/android-package'}" }}
AppFacts = {{ path = "{ROOT / 'tools/app-facts'}" }}
""")
        result = build(package, cls.room / "store", jobs=2)
        assert not result.diagnostics, result.diagnostics
        cls.writer = result.executable

    def files(self, name: str, toml: str, program: str = "songs", brought: tuple[str, ...] = ()) -> Path:
        app = self.room / name
        app.mkdir()
        for each in brought:
            (app / each).parent.mkdir(parents=True, exist_ok=True)
            (app / each).write_text("brought")
        (app / "btrc.toml").write_text(toml)
        subprocess.run([self.writer, app, program], check=True, timeout=60)
        return app

    def entry(self, file: Path) -> configparser.ConfigParser:
        entry = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        entry.optionxform = str
        entry.read_string(file.read_text())
        return entry

    def test_an_app_with_many_windows_says_so_to_each_system(self):
        app = self.files("full", FULL)
        plist = plistlib.loads((app / "Info.plist").read_bytes())
        self.assertIs(plist["UIApplicationSceneManifest"]["UIApplicationSupportsMultipleScenes"], True)
        self.assertEqual((plist["CFBundleName"], plist["CFBundleIdentifier"], plist["CFBundleShortVersionString"], plist["CFBundleVersion"]),
                         ("Songs & <Sounds>", "org.example.Songs", "2.5", "7"))
        self.assertEqual({key: text for key, text in plist.items() if key.endswith("UsageDescription")},
                         {"NSMicrophoneUsageDescription": "Records what you sing & play."})
        entry = self.entry(app / "app.desktop")
        self.assertEqual((entry["Desktop Entry"]["Exec"], entry["Desktop Entry"]["Actions"], entry["Desktop Entry"]["SingleMainWindow"]),
                         ("songs", "new-window;", "false"))
        self.assertEqual(dict(entry["Desktop Action new-window"]), {"Name": "New Window", "Exec": "songs --new-window"})
        manifest = elements((app / "AndroidManifest.xml").read_bytes())
        self.assertIn(("meta-data", {"name": "btrc.many-windows", "value": "true"}), manifest)
        self.assertIn(("property", {"name": "android.window.PROPERTY_SUPPORTS_MULTI_INSTANCE_SYSTEM_UI", "value": True}), manifest)

    def test_an_app_that_says_nothing_has_one_window(self):
        app = self.files("plain", PLAIN)
        plist = plistlib.loads((app / "Info.plist").read_bytes())
        self.assertIs(plist["UIApplicationSceneManifest"]["UIApplicationSupportsMultipleScenes"], False)
        entry = self.entry(app / "app.desktop")
        self.assertEqual((entry.sections(), entry["Desktop Entry"]["SingleMainWindow"]), (["Desktop Entry"], "true"))
        self.assertNotIn("Actions", entry["Desktop Entry"])
        manifest = elements((app / "AndroidManifest.xml").read_bytes())
        self.assertIn(("meta-data", {"name": "btrc.many-windows", "value": "false"}), manifest)
        self.assertIn(("property", {"name": "android.window.PROPERTY_SUPPORTS_MULTI_INSTANCE_SYSTEM_UI", "value": False}), manifest)

    def test_an_ipad_turns_in_every_direction_and_a_scene_is_named(self):
        plist = plistlib.loads((self.files("turned", PLAIN) / "Info.plist").read_bytes())
        phone, pad = plist["UISupportedInterfaceOrientations"], plist["UISupportedInterfaceOrientations~ipad"]
        self.assertEqual({*pad} - {*phone}, {"UIInterfaceOrientationPortraitUpsideDown"})
        self.assertEqual((len(phone), len(pad)), (3, 4))
        self.assertTrue(plist["UIApplicationSceneManifest"]["UISceneConfigurations"]["UIWindowSceneSessionRoleApplication"])

    def test_an_iphone_is_told_of_the_fonts_that_an_app_brings(self):
        brought = ("Own.otf", "help/first.txt", "help/more/Own Bold.TTF")
        app = self.files("fonts", PLAIN + '[app]\nfiles = ["Own.otf", "help/"]\n', brought=brought)
        self.assertEqual(plistlib.loads((app / "Info.plist").read_bytes())["UIAppFonts"], ["Files/Own.otf", "Files/help/more/Own Bold.TTF"])

    def test_a_program_with_a_strange_path_is_quoted(self):
        entry = self.entry(self.files("strange", FULL, '/opt/my "100%" $app/songs') / "app.desktop")
        self.assertEqual(entry["Desktop Action new-window"]["Exec"], r'"/opt/my \\"100%%\\" \\$app/songs" --new-window')


@unittest.skipUnless(sys.platform == "darwin", "makes an app from a program for macOS")
class AppleAppTests(unittest.TestCase):
    def test_a_bundle_has_the_finished_app_with_its_icon_and_files(self):
        """macOS reads the icon, knows the signature, and runs the program in the app."""
        with tempfile.TemporaryDirectory() as folder:
            room = Path(folder)
            (package := room / "songs").mkdir()
            (package / "btrc.toml").write_text(FULL.replace("build = 7", 'build = 7\nicon = "songs.png"\nfiles = ["Own.otf", "help/"]').replace(
                '"Songs"\n', '"Songs"\nstdlib = ["Library.Core"]\n', 1))
            (package / "songs.png").write_bytes(square(1024))
            (package / "Own.otf").write_text("a font")
            (package / "help/more").mkdir(parents=True)
            (package / "help/more/first.txt").write_text("how to sing")
            (package / "Main.btrc").write_text('void main() {\n\tConsole.print("a song");\n}\n')
            bundle = ["bundle", str(package), "--store", str(room / "store"), "--identity", "-", "--out"]
            self.assertEqual(cli.main([*bundle, str(room / "out")]), 0)
            app = room / "out/Songs & <Sounds>.app"
            plist = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            self.assertEqual((plist["CFBundleName"], plist["CFBundleSupportedPlatforms"], plist["ATSApplicationFontsPath"]), ("Songs & <Sounds>", ["MacOSX"], "Files"))
            brought = app / "Contents/Resources/Files"
            self.assertEqual({str(each.relative_to(brought)): each.read_text() for each in brought.rglob("*.*")}, {"Own.otf": "a font", "help/more/first.txt": "how to sing"})
            icon = app / "Contents/Resources" / f"{plist['CFBundleIconFile']}.icns"
            seen = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", icon], capture_output=True, text=True, check=True).stdout
            self.assertIn("pixelWidth: 1024", seen)
            program = app / "Contents/MacOS" / plist["CFBundleExecutable"]
            self.assertEqual(subprocess.run([program], capture_output=True, text=True, check=True, timeout=60).stdout, "a song\n")
            files = {each["name"] for each in json.loads((room / "out/bundle.json").read_text())["outputs"]}
            self.assertEqual(files, {str(each.relative_to(room / "out")) for each in app.rglob("*") if each.is_file()})
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True, timeout=60)
            (package / "songs.png").write_bytes(square(1023))
            self.assertNotEqual(cli.main([*bundle, str(room / "small")]), 0)
            self.assertFalse([*(room / "small").glob("*.app")])


if __name__ == "__main__":
    unittest.main()
