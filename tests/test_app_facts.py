"""`tools/app-facts`: what each system wants to know of an app before it runs, from `[app]` in its btrc.toml.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_app_facts
"""

import configparser
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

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
	JavaClass service = JavaClass("btrc/Playing\\nandroid/app/Service\\nsystem");
	File.writeBytes(Path.join(args[1], "AndroidManifest.xml"), writeManifest(app, activity, app.hasBackgroundSound ? service : null, false, false));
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
background-sound = true

[app.asks]
microphone = "Records what you sing & play."
notifications = "Tells you of a new song."
"""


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

    def files(self, name: str, toml: str, program: str = "songs") -> Path:
        app = self.room / name
        app.mkdir()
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
        self.assertEqual(plist["UIApplicationSceneManifest"], {"UIApplicationSupportsMultipleScenes": True})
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
        self.assertEqual(plist["UIApplicationSceneManifest"], {"UIApplicationSupportsMultipleScenes": False})
        entry = self.entry(app / "app.desktop")
        self.assertEqual((entry.sections(), entry["Desktop Entry"]["SingleMainWindow"]), (["Desktop Entry"], "true"))
        self.assertNotIn("Actions", entry["Desktop Entry"])
        manifest = elements((app / "AndroidManifest.xml").read_bytes())
        self.assertIn(("meta-data", {"name": "btrc.many-windows", "value": "false"}), manifest)
        self.assertIn(("property", {"name": "android.window.PROPERTY_SUPPORTS_MULTI_INSTANCE_SYSTEM_UI", "value": False}), manifest)

    def test_an_app_that_plays_on_when_it_is_put_away_says_so_to_a_phone(self):
        app = self.files("playing", PLAIN + "[app]\nbackground-sound = true\n")
        self.assertEqual(plistlib.loads((app / "Info.plist").read_bytes())["UIBackgroundModes"], ["audio"])
        manifest = elements((app / "AndroidManifest.xml").read_bytes())
        self.assertIn(("service", {"name": "btrc.Playing", "exported": False, "foregroundServiceType": 2}), manifest)
        self.assertIn(("meta-data", {"name": "btrc.background-sound", "value": "btrc.Playing"}), manifest)
        for name in "FOREGROUND_SERVICE", "FOREGROUND_SERVICE_MEDIA_PLAYBACK":
            self.assertIn(("uses-permission", {"name": f"android.permission.{name}"}), manifest)

    def test_the_sound_of_other_apps_waits_while_they_are_put_away(self):
        app = self.files("silent", PLAIN)
        self.assertNotIn("UIBackgroundModes", plistlib.loads((app / "Info.plist").read_bytes()))
        manifest = elements((app / "AndroidManifest.xml").read_bytes())
        self.assertIn(("meta-data", {"name": "btrc.background-sound", "value": ""}), manifest)
        self.assertEqual([values for name, values in manifest if name in ("service", "uses-permission")], [])

    def test_a_program_with_a_strange_path_is_quoted(self):
        entry = self.entry(self.files("strange", FULL, '/opt/my "100%" $app/songs') / "app.desktop")
        self.assertEqual(entry["Desktop Action new-window"]["Exec"], r'"/opt/my \\"100%%\\" \\$app/songs" --new-window')


if __name__ == "__main__":
    unittest.main()
