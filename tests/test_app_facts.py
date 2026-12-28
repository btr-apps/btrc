"""`tools/app-facts`: what each system wants to know of an app before it runs, from `[app]` in its btrc.toml.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_app_facts
"""

import configparser
import io
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from tests import linux_programs
from tests.linux_programs import Program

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
	JavaClass service = JavaClass("btrc/Playing\\nandroid/app/Service\\nsystem");
	File.writeBytes(Path.join(args[1], "AndroidManifest.xml"), writeManifest(app, activity, app.hasBackgroundSound ? service : null, 29, false, false));
}
"""
PACKER = """
import AndroidPackage.{Archive, JavaClass, Manifest, Resources};
import AppFacts.AppFacts;
import Library.Core.Bytes.ByteWriter;
import Library.System.{File, Path};
import LinuxApp.{DebianPackage, LinuxFolder};
import WindowsApp.WindowsFolder;

/// What an APK has beside its classes and libraries.
MemoryRange<u8> partsForAndroid(AppFacts app) {
	Archive archive = Archive();
	archive.add("AndroidManifest.xml", writeManifest(app, JavaClass("btrc/Songs\\nandroid/app/Activity\\nsystem"), null, 29, false, false));
	addIcon(archive, app.icon);
	MemoryRange<u8> directory = archive.directory();
	ByteWriter whole = ByteWriter();
	whole.writeBytes(archive.contents);
	whole.writeBytes(directory);
	whole.writeBytes(archive.end(archive.contents.length, directory.length));
	return whole.toMemoryRange();
}

/// Makes the app in the folder `args[1]` for each system, from the programs that are there.
void main(Vector<string> args) {
	string folder = args[1];
	AppFacts app = AppFacts(folder);
	File.writeBytes(Path.join(folder, "songs.apk"), partsForAndroid(app));
	string program = Path.join(folder, "songs");
	string made = Path.join(folder, app.fileName);
	writeLinuxApp(app, program, [Path.join(folder, "libtune.so"), Path.join(folder, "libdeep.so")], made);
	Console.print(string.join(writeDebianPackage(app, made, f"{made}.deb"), " "));
	writeWindowsApp(app, Path.join(folder, "songs.exe"), [Path.join(folder, "tune.dll")], Path.join(folder, folderNameOf(app)));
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


def square(size: int) -> bytes:
    """A red picture in a PNG."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")
    head = size.to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\0\0" * size) * size)) + chunk(b"IEND", b"")


def windows_program() -> bytes:
    """The headers of a program for Windows with one section, which has nothing to run."""
    file = struct.pack("<4sHHIIIHH", b"PE\0\0", 0x8664, 1, 0, 0, 0, 240, 0x22)
    optional = struct.pack("<H14xIIQIII12xIII", 0x20B, 0x1000, 0x1000, 0x140000000, 0x1000, 0x200, 6, 0x2000, 0x400, 0).ljust(108, b"\0")
    section = struct.pack("<8sIIIIIIHHI", b".text", 16, 0x1000, 0x200, 0x400, 0, 0, 0, 0, 0x60000020)
    headers = b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x80)
    return (headers.ljust(0x80, b"\0") + file + (optional + struct.pack("<I", 16)).ljust(240, b"\0") + section).ljust(0x400, b"\0") + bytes(0x200)


def resources(program: bytes) -> dict[tuple[int, int], bytes]:
    """The resources of a program for Windows by their kind and their number."""
    head, = struct.unpack_from("<I", program, 0x3C)
    count, size = struct.unpack_from("<H12xH", program, head + 6)
    where = [struct.unpack_from("<IIII", program, head + 24 + size + 40 * i + 8) for i in range(count)]
    place, _ = struct.unpack_from("<II", program, head + 24 + 128)

    def at(address: int) -> int:
        return next(raw + address - first for room, first, _, raw in where if first <= address < first + room)

    def inside(folder: int) -> list[tuple[int, int]]:
        named, numbered = struct.unpack_from("<HH", program, at(place) + folder + 12)
        return [struct.unpack_from("<II", program, at(place) + folder + 16 + 8 * i) for i in range(named + numbered)]
    found = {}
    for kind, numbers in inside(0):
        for number, languages in inside(numbers & 0x7FFFFFFF):
            (_, data), = inside(languages & 0x7FFFFFFF)
            address, length = struct.unpack_from("<II", program, at(place) + data)
            found[kind, number] = program[at(address):at(address) + length]
    return found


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


STORE = "/nix/store/0123456789abcdfghijklmnpqrsvwxyz-"
LINUX_PROGRAM = Program(
    f"{STORE}glibc-2.40/lib/ld-linux-x86-64.so.2", ["libtune.so", "libstdc++.so.6", "libodd.so.3"],
    ["$ORIGIN/../lib/songs", "$ORIGIN", f"{STORE}glibc-2.40/lib", f"{STORE}gcc/lib/libodd.so.3"], ["2.4", "2.34", "PRIVATE"])


class PackedAppTests(unittest.TestCase):
    """The apps for Android, Linux and Windows. What a system itself makes of them isn't tested here."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        room = Path(folder.name)
        (package := room / "packer").mkdir()
        (package / "Main.btrc").write_text(PACKER)
        (package / "btrc.toml").write_text('[package]\nname = "Packer"\nstdlib = ["Library.Core", "Library.System"]\n\n[dependencies]\n' + "".join(
            f'{name} = {{ path = "{ROOT / "tools" / path}" }}\n' for name, path in {"AndroidPackage": "android-package", "AppFacts": "app-facts", "LinuxApp": "linux-app", "WindowsApp": "windows-app"}.items()))
        made = build(package, room / "store", jobs=2)
        assert not made.diagnostics, made.diagnostics
        cls.app = room / "songs"
        (cls.app / "help").mkdir(parents=True)
        (cls.app / "btrc.toml").write_text(FULL.replace("build = 7", 'build = 7\nicon = "songs.png"\nfiles = ["help/"]'))
        (cls.app / "songs.png").write_bytes(square(1024))
        (cls.app / "help/first.txt").write_text("how to sing")
        (cls.app / "songs").write_bytes(linux_programs.write(LINUX_PROGRAM, ("libadwaita-1.so.0", "libgtk-4.so.1", "libasound.so.2")))
        (cls.app / "libtune.so").write_bytes(linux_programs.write(
            Program("", ["libz.so.1", "libdeep.so"], [f"{STORE}zlib/lib"], ["2.38"]), run_path=linux_programs.RPATH))
        (cls.app / "libdeep.so").write_bytes(linux_programs.write(Program("", [], [f"{STORE}glibc-2.40/lib", "$ORIGIN"], ["2.17"])))
        (cls.app / "songs.exe").write_bytes(windows_program())
        (cls.app / "tune.dll").write_bytes(b"a library")
        cls.packer = made.executable
        cls.unknown = subprocess.run([cls.packer, cls.app], check=True, timeout=120, stdout=subprocess.PIPE, text=True).stdout

    def test_an_app_for_android_has_its_icon_for_each_kind_of_display(self):
        with zipfile.ZipFile(self.app / "songs.apk") as archive:
            self.assertIsNone(archive.testzip())
            found = {each: archive.read(each) for each in archive.namelist()}
        application = next(values for name, values in elements(found["AndroidManifest.xml"]) if name == "application")
        self.assertEqual(application["icon"], 0x7F010000)
        table = found["resources.arsc"]
        size, count, _, _, texts = struct.unpack_from("<5I", table, 16)
        paths = []
        for i in range(count):
            at = 12 + texts + struct.unpack_from("<I", table, 40 + 4 * i)[0]
            paths.append(table[at + 2:at + 2 + 2 * struct.unpack_from("<H", table, at)[0]].decode("utf-16-le"))
        # Which file each entry has on which kind of display: the table has a part for each.
        chosen, at = {}, 12 + size + 288
        while at < len(table):
            kind, head, length = struct.unpack_from("<HHI", table, at)
            if kind == 0x0201:
                entries, start = struct.unpack_from("<II", table, at + 12)
                display, = struct.unpack_from("<H", table, at + 34)
                for number, place in enumerate(struct.unpack_from(f"<{entries}I", table, at + head)):
                    if place != 0xFFFFFFFF:
                        chosen[number, display] = paths[struct.unpack_from("<I", table, at + start + place + 12)[0]]
            at += length
        self.assertEqual([*chosen], [(0, 0), *((1, display) for display in (160, 240, 320, 480, 640))])
        for (number, display), path in chosen.items():
            if number == 1:
                self.assertEqual(struct.unpack_from(">II", found[path], 16), (72 * display // 160,) * 2)
        # The launcher looks a color up again by its number if it's an attribute of the background, and a color has none.
        icon = elements(found[chosen[0, 0]])
        self.assertEqual(icon[:3], [("adaptive-icon", {}), ("background", {}), ("color", {"color": 0xFFFF0000})])

    def test_an_app_for_linux_can_be_unpacked_into_the_folders_of_a_system(self):
        name = "Songs & <Sounds>"
        with tarfile.open(self.app / f"{name}.tar.gz") as archive:
            modes = {each.name.removeprefix(f"{name}/"): each.mode for each in archive.getmembers()}
            entry = archive.extractfile(f"{name}/share/applications/org.example.Songs.desktop").read().decode()
            help_text = archive.extractfile(f"{name}/share/songs/help/first.txt").read()
            small = archive.extractfile(f"{name}/share/icons/hicolor/48x48/apps/org.example.Songs.png").read()
        sizes = (16, 24, 32, 48, 64, 128, 256, 512)
        self.assertEqual(modes, {"bin/songs": 0o755, "lib/songs/libtune.so": 0o644, "lib/songs/libdeep.so": 0o644, "share/applications/org.example.Songs.desktop": 0o644, "share/songs/help/first.txt": 0o644,
                                 **{f"share/icons/hicolor/{size}x{size}/apps/org.example.Songs.png": 0o644 for size in sizes}})
        self.assertIn("Exec=songs\nIcon=org.example.Songs\n", entry)
        self.assertEqual((help_text, struct.unpack_from(">II", small, 16)), (b"how to sing", (48, 48)))
        self.assertEqual(set(modes), {str(each.relative_to(self.app / name)) for each in (self.app / name).rglob("*") if each.is_file()})

    def test_a_program_that_was_linked_on_nixos_runs_on_every_linux(self):
        made = self.app / "Songs & <Sounds>"
        self.assertEqual((made / "bin/songs").stat().st_mode & 0o777, 0o755)
        program = linux_programs.read((made / "bin/songs").read_bytes())
        self.assertEqual(program, Program("/lib64/ld-linux-x86-64.so.2", ["libc.so.6", *LINUX_PROGRAM.needed], LINUX_PROGRAM.folders[:2],
                                          LINUX_PROGRAM.versions))
        # The one has no folder left, and so no such entry, and the other has lost the first of two.
        for name, folders in (("libtune.so", []), ("libdeep.so", ["$ORIGIN"])):
            with self.subTest(name):
                before = linux_programs.read((self.app / name).read_bytes())
                before.folders = folders
                self.assertEqual(linux_programs.read((made / "lib/songs" / name).read_bytes()), before)

    def test_a_program_that_needs_something_of_nix_is_refused(self):
        for wrong, message in ((Program("/x/ld-linux-x86-64.so.2"), "has no room for the name /lib64/ld-linux-x86-64.so.2"),
                               (Program(f"{STORE}odd/lib/ld-odd.so.1"), f"needs {STORE}odd/lib/ld-odd.so.1"),
                               (Program("", [f"{STORE}odd/lib/libodd.so"]), f"needs {STORE}odd/lib/libodd.so"),
                               (Program("", [], ["$ORIGIN", f"{STORE}odd/lib", "$ORIGIN/other"]), "have others between them"),
                               (Program("", [], [f"$ORIGIN{STORE}odd"]), f"needs $ORIGIN{STORE}odd")):
            with self.subTest(message), tempfile.TemporaryDirectory() as room:
                app = Path(room, "songs")
                shutil.copytree(self.app, app)
                (app / "libdeep.so").write_bytes(linux_programs.write(wrong))
                done = subprocess.run([self.packer, app], timeout=120, capture_output=True, text=True)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("libdeep.so", done.stderr)
                self.assertIn(message, done.stderr)

    def test_an_app_for_debian_says_what_it_needs(self):
        data, parts, at = (self.app / "Songs & <Sounds>.deb").read_bytes(), {}, 8
        self.assertEqual(data[:8], b"!<arch>\n")
        while at < len(data):
            name, _, owner, group, mode, size, end = struct.unpack_from("<16s12s6s6s8s10s2s", data, at)
            self.assertEqual((int(owner), int(group), mode, end), (0, 0, b"100644  ", b"`\n"))
            parts[name.decode().strip()] = data[at + 60:at + 60 + int(size)]
            at += 60 + int(size) + int(size) % 2
        self.assertEqual([*parts], ["debian-binary", "control.tar.gz", "data.tar.gz"])
        self.assertEqual(parts["debian-binary"], b"2.0\n")
        with tarfile.open(fileobj=io.BytesIO(parts["control.tar.gz"])) as archive:
            said = archive.extractfile("./control").read().decode()
        self.assertTrue(said.endswith("\n"))
        facts = dict(line.split(": ", 1) for line in said.splitlines())
        size = int(facts.pop("Installed-Size"))
        least = re.search(r"GTK_LEAST_MINOR = (\d+);", (ROOT / "stdlib/UI/Backends/GtkLibrary.btrc").read_text())[1]
        self.assertEqual(facts, {
            "Package": "org.example.songs", "Version": "2.5-7", "Architecture": "amd64", "Maintainer": "Songs & <Sounds>",
            "Depends": f"libc6 (>= 2.38), libstdc++6, zlib1g, libgtk-4-1 (>= 4.{least})", "Recommends": "libadwaita-1-0, libasound2t64 | libasound2",
            "Priority": "optional", "Description": "Songs & <Sounds>"})
        self.assertEqual(self.unknown, "libodd.so.3\n")
        with tarfile.open(fileobj=io.BytesIO(parts["data.tar.gz"])) as archive:
            entries = archive.getmembers()
        files = {each.name: (each.mode, each.size) for each in entries if each.isfile()}
        made = self.app / "Songs & <Sounds>"
        self.assertEqual(files, {f"./usr/{each.relative_to(made)}": (0o755 if each.parent.name == "bin" else 0o644, each.stat().st_size)
                                 for each in made.rglob("*") if each.is_file()})
        self.assertEqual(size, -(-sum(length for _, length in files.values()) // 1024))
        # dpkg makes no folder that isn't there.
        there = {"./usr"}
        for each in entries:
            self.assertIn(each.name.rpartition("/")[0], there, each.name)
            if each.isdir():
                self.assertEqual(each.mode, 0o755)
                there.add(each.name)

    def test_an_app_for_windows_has_its_icon_and_its_version_in_the_program(self):
        name = "Songs & -Sounds-"
        with zipfile.ZipFile(self.app / f"{name}.zip") as archive:
            self.assertEqual({*archive.namelist()}, {f"{name}/{each}" for each in ("songs.exe", "tune.dll", "Files/help/first.txt")})
            program = archive.read(f"{name}/songs.exe")
        found = resources(program)
        entries = [struct.unpack_from("<BBBBHHIH", found[14, 1], 6 + 14 * i) for i in range(struct.unpack_from("<HHH", found[14, 1])[2])]
        self.assertEqual([wide or 256 for wide, *_ in entries], [16, 20, 24, 32, 40, 48, 64, 256])
        for wide, _, _, _, _, _, length, number in entries:
            self.assertEqual((len(found[3, number]), struct.unpack_from(">II", found[3, number], 16)), (length, (wide or 256,) * 2))
        version = found[16, 1]
        self.assertEqual(struct.unpack_from("<HHHH", version, version.index(b"\xbd\x04\xef\xfe") + 8), (5, 2, 7, 0))
        self.assertIn("ProductName\0\0" + "Songs & <Sounds>\0", version.decode("utf-16-le"))


SINGER = """\
import Library.System.App;

void main() {
	string missing = "help/none.txt";
	try {
		Console.print(f"Own.otf is {App.file("Own.otf").readBytes().length} bytes long");
		Console.print(App.file("help/more/first.txt").readText());
		App.file(missing).readBytes();
	} catch (PlatformError error) {
		Console.print(error.message());
	}
}
"""


def printed(program: str | Path) -> str:
    return subprocess.run([program], capture_output=True, text=True, check=True, timeout=60).stdout


READER = """\
import Figtree.Figtree;
import Library.System.App;

void main() {
	string missing = "Unused/none.ttf";
	Console.print(figtree());
	Console.print(App.file("Own.otf").readText());
	try {
		App.file(missing).readBytes();
	} catch (PlatformError error) {
		Console.print(error.message());
	}
}
"""
FIGTREE = """\
import Library.System.App;

public string figtree() {
	return App.file("Figtree/fonts/Figtree.ttf").readText();
}
"""


class PackageFilesTests(unittest.TestCase):
    """A package that an app uses brings files too, such as a font with its licence."""

    def test_an_app_has_the_files_of_the_packages_that_it_has_modules_of(self):
        with tempfile.TemporaryDirectory() as folder:
            room = Path(folder)
            for name, files, source in (("Figtree", ["OFL.txt", "fonts/"], FIGTREE), ("Unused", ["other.ttf"], "public i64 unused() {\n\treturn 1;\n}\n")):
                (room / name / "fonts").mkdir(parents=True)
                (room / name / "btrc.toml").write_text(f'[package]\nname = "{name}"\nstdlib = ["Library.Core", "Library.System"]\nfiles = {json.dumps(files)}\n')
                (room / name / f"{name}.btrc").write_text(source)
            (room / "Figtree/OFL.txt").write_text("a licence")
            (room / "Figtree/fonts/Figtree.ttf").write_text("a font of a package")
            (room / "Unused/other.ttf").write_text("a font that nobody uses")
            (app := room / "songs").mkdir()
            (app / "btrc.toml").write_text('[package]\nname = "Songs"\nstdlib = ["Library.Core", "Library.System"]\n\n[app]\nname = "Songs"\nfiles = ["Own.otf"]\n\n'
                                           '[dependencies]\nFigtree = { path = "../Figtree" }\nUnused = { path = "../Unused" }\n')
            (app / "Own.otf").write_text("a font of the app")
            (app / "Main.btrc").write_text(READER)
            names = {"Figtree/OFL.txt": "a licence", "Figtree/fonts/Figtree.ttf": "a font of a package", "Own.otf": "a font of the app"}
            said = f"a font of a package\na font of the app\nApp.file 'Unused/none.ttf': the app brings no such file. It has {', '.join(names)}\n"
            made = build(app, room / "store", jobs=2)
            self.assertFalse(made.diagnostics, made.diagnostics)
            self.assertEqual(printed(made.executable), said)
            self.assertEqual(cli.main(["bundle", str(app), "--store", str(room / "store"), "--identity", "-", "--out", str(room / "out")]), 0)
            brought = room / "out/Songs.app/Contents/Resources/Files"
            if sys.platform != "darwin":
                with tarfile.open(room / "out/Songs.tar.gz") as archive:
                    archive.extractall(room / "unpacked", filter="data")
                brought = room / "unpacked/Songs/share/Songs"
            self.assertEqual({each.relative_to(brought).as_posix(): each.read_text() for each in brought.rglob("*") if each.is_file()}, names)
            # A package that the app no longer has a module of brings nothing any more.
            (app / "Main.btrc").write_text(READER.replace("import Figtree.Figtree;\n", "").replace("figtree()", '"none"'))
            self.assertIn("It has Own.otf\n", printed(build(app, room / "store", jobs=2).executable))


@unittest.skipUnless(sys.platform == "darwin", "makes an app from a program for macOS")
class AppleAppTests(unittest.TestCase):
    def test_a_bundle_has_the_finished_app_with_its_icon_and_files(self):
        """macOS reads the icon, knows the signature, and runs the program in the app."""
        with tempfile.TemporaryDirectory() as folder:
            room = Path(folder)
            (package := room / "songs").mkdir()
            (package / "btrc.toml").write_text(FULL.replace("build = 7", 'build = 7\nicon = "songs.png"\nfiles = ["Own.otf", "help/"]').replace(
                '"Songs"\n', '"Songs"\nstdlib = ["Library.Core", "Library.System"]\n', 1))
            (package / "songs.png").write_bytes(square(1024))
            (package / "Own.otf").write_text("a font")
            (package / "help/more").mkdir(parents=True)
            (package / "help/more/first.txt").write_text("how to sing")
            (package / "Main.btrc").write_text(SINGER)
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
            songs = "Own.otf is 6 bytes long\nhow to sing\n"
            self.assertEqual(printed(program), f"{songs}App.file 'help/none.txt': the app brings no such file. It has Own.otf, help/more/first.txt\n")
            files = {each["name"] for each in json.loads((room / "out/bundle.json").read_text())["outputs"]}
            self.assertEqual(files, {str(each.relative_to(room / "out")) for each in app.rglob("*") if each.is_file()})
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True, timeout=60)
            built = build(package, room / "store", jobs=2).executable
            self.assertTrue(printed(built).startswith(songs))
            (package / "help/more/first.txt").write_text("how to hum")
            self.assertIn("\nhow to hum\n", printed(built))
            (package / "btrc.toml").write_text((package / "btrc.toml").read_text().replace('files = ["Own.otf", "help/"]', 'files = ["help/more/"]'))
            # Literal `App.file("Own.otf")` is now rejected at build time once removed from `[app] files`.
            missing_literal = build(package, room / "store", jobs=2)
            self.assertTrue(any("E0144" in d and "Own.otf" in d for d in missing_literal.diagnostics), missing_literal.diagnostics)
            # Dynamic lookup still compiles and reports the updated available list at runtime.
            (package / "Main.btrc").write_text(SINGER.replace('App.file("Own.otf")', 'App.file(own)').replace('string missing = "help/none.txt";', 'string own = "Own.otf"; string missing = "help/none.txt";'))
            self.assertIn("App.file 'Own.otf': the app brings no such file. It has help/more/first.txt\n", printed(build(package, room / "store", jobs=2).executable))
            (package / "Main.btrc").write_text(SINGER)
            (package / "btrc.toml").write_text((package / "btrc.toml").read_text().replace('files = ["help/more/"]', 'files = ["Own.otf", "help/"]'))
            (package / "songs.png").write_bytes(square(1023))
            self.assertNotEqual(cli.main([*bundle, str(room / "small")]), 0)
            self.assertFalse([*(room / "small").glob("*.app")])


def android_library(classes: tuple[str, ...] = (
    "btrc/Songs\nandroid/app/Activity\nsystem\n",
    "btrc/Playing\nandroid/app/Service\nsystem\n",
)) -> bytes:
    """Minimal synthetic ELF64 x86_64 shared library with Android NDK note and `btrc_java` class metadata."""
    note = struct.pack("<III", 8, 4, 1) + b"Android\0" + struct.pack("<I", 29)
    dynstr = b"\0libc.so\0"
    dynamic = struct.pack("<QQ", 0, 0)
    java = b"\0".join(each.encode() for each in classes) + b"\0"
    names = [b"", b".shstrtab", b".note.android.ident", b".dynstr", b".dynamic", b"btrc_java"]
    shstrtab, offsets = bytearray(), []
    for name in names:
        offsets.append(len(shstrtab))
        shstrtab += name + b"\0"
    payloads = [b"", bytes(shstrtab), note, dynstr, dynamic, java]
    body, shdrs = bytearray(64), bytearray()
    for name_off, data in zip(offsets, payloads):
        at = len(body)
        body += data
        shdrs += struct.pack("<IIQQQQIIQQ", name_off, 1 if data else 0, 0, 0, at if data else 0, len(data), 0, 0, 1, 0)
    shoff = len(body)
    ehdr = struct.pack("<4sBBBBB7xHHIQQQIHHHHHH", b"\x7fELF", 2, 1, 1, 0, 0, 3, 62, 1, 0, 0, shoff, 0, 64, 0, 0, 64, len(names), 1)
    body[:64] = ehdr
    return bytes(body + shdrs)


def web_wasm_with_page(html: str) -> bytes:
    """Minimal WebAssembly binary carrying `html` in a `btrc.page` custom section."""
    def leb(n: int) -> bytes:
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            out.append(b | (0x80 if n else 0))
            if not n:
                return bytes(out)
    sec_name = b"btrc.page"
    payload = leb(len(sec_name)) + sec_name + html.encode()
    return b"\0asm\1\0\0\0" + bytes([0]) + leb(len(payload)) + payload


FONT_THEME_AND_BUNDLE = """\
import AppleApp.AppSignature;
import BtrcDev.Bundle;
import Library.Core.Concurrency.MainQueue;
import Library.Core.Data.{JSON, JSONNode};
import Library.Core.Reactive.Background;
import Library.Fonts.FontInfo;
import Library.System.{App, File, Path};
import Library.UI.Theme;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

void main(Vector<string> args) {
	string mode = args[1];
	if (mode == "fontinfo") {
		Vector<FontFaceInfo> faces = readFontFaces(App.file("Inter.ttf").readBytes());
		Console.print(f"{faces.length} {faces[0].family} {faces[0].minWeight}..{faces[0].maxWeight} {faces[0].isItalic}");
		Vector<FontFaceInfo> bad = readFontFaces("not a font".toBytes());
		Console.print(f"bad {bad.length} {fontFamilyName("not a font".toBytes()) || "none"}");
		UISession session = UISession.headless(300, 200, 60.0);
		try {
			View label = UI.label("hello");
			UI.window("FontFile", 300.0, 200.0).body(label).mount(session.host);
			session.useTheme(Theme().fontFile("Inter.ttf"));
			session.sync();
			Console.print(f"before {session.tree.fontOf(label.handle).family || "system"}");
			for (i64 step = 0; step < 50 && session.tree.fontOf(label.handle).family == null; step += 1) {
				MainThread.waitForValues(100000000);
				session.frame(0.016, () => {});
			}
			Console.print(f"after {session.tree.fontOf(label.handle).family || "system"}");
		} finally {
			session.close();
		}
	} else if (mode == "bundle") {
		string target = args[2];
		string pkg = args[3];
		string exe = args[4];
		string out = args[5];
		JSONNode built = JSON.view(JSONValue.Object({
			"target": JSONValue.Text(target),
			"executable": JSONValue.Text(exe),
			"outputs": JSONValue.Array([]),
		}));
		writeBundle(built, pkg, "release", out, Signer("", ""), androidKey = Path.join(pkg, "debug.key"), isDebuggable = false);
	}
}
"""


class AppFileValidationTests(unittest.TestCase):
    """Compile/check-time validation of `[app] files`, literal `App.file`/`Theme.fontFile`, and `run`/`test` access."""

    def test_check_and_build_validate_declared_files_and_literals_with_exact_case(self):
        with tempfile.TemporaryDirectory() as folder:
            room = Path(folder)
            store = room / "store"
            pkg = room / "Songs"
            (pkg / "help").mkdir(parents=True)
            (pkg / "Own.otf").write_text("font")
            (pkg / "help/first.txt").write_text("hello")
            manifest = '[package]\nname = "Songs"\nstdlib = ["Library.Core", "Library.System", "Library.UI"]\n\n[app]\nname = "Songs"\nfiles = ["Own.otf", "help/"]\n'
            (pkg / "btrc.toml").write_text(manifest)
            (pkg / "Main.btrc").write_text(
                'import Library.System.App;\nimport Library.UI.Theme;\n\nvoid main() {\n'
                '\tConsole.print(App.file("Own.otf").readText());\n'
                '\tConsole.print(App.file("help/first.txt").readText());\n'
                '\tTheme t = Theme().fontFile("Own.otf");\n'
                '\tConsole.print(t.fontFileName || "");\n}\n'
            )
            self.assertEqual(build(pkg, store, jobs=2, check_only=True).diagnostics, [])
            built = build(pkg, store, jobs=2)
            self.assertEqual(built.diagnostics, [])
            self.assertEqual(printed(built.executable), "font\nhello\nOwn.otf\n")

            # Missing literal in App.file fails check and build at the call line.
            (pkg / "Main.btrc").write_text('import Library.System.App;\n\nvoid main() {\n\tConsole.print(App.file("help/missing.txt").readText());\n}\n')
            diags = build(pkg, store, jobs=2, check_only=True).diagnostics
            self.assertTrue(any("Main.btrc:4:" in d and "E0144" in d and "help/missing.txt" in d for d in diags), diags)

            # Wrong letter case in App.file literal is rejected with exact-case hint even on case-insensitive APFS.
            (pkg / "Main.btrc").write_text('import Library.System.App;\n\nvoid main() {\n\tConsole.print(App.file("own.otf").readText());\n}\n')
            diags = build(pkg, store, jobs=2, check_only=True).diagnostics
            self.assertTrue(any("Main.btrc:4:" in d and "E0144" in d and "Own.otf" in d for d in diags), diags)

            # Missing and wrong-case Theme.fontFile literals fail check too.
            (pkg / "Main.btrc").write_text('import Library.UI.Theme;\n\nvoid main() {\n\tTheme a = Theme().fontFile("missing.ttf");\n\tTheme b = Theme().fontFile("own.otf");\n\tConsole.print(f"{a.fontFileName}{b.fontFileName}");\n}\n')
            diags = build(pkg, store, jobs=2, check_only=True).diagnostics
            self.assertTrue(any("Main.btrc:4:" in d and "E0144" in d and "missing.ttf" in d for d in diags), diags)
            self.assertTrue(any("Main.btrc:5:" in d and "E0144" in d and "Own.otf" in d for d in diags), diags)

            # Deleting a file inside a declared folder invalidates incremental builds.
            (pkg / "Main.btrc").write_text('import Library.System.App;\n\nvoid main() {\n\tConsole.print(App.file("help/first.txt").readText());\n}\n')
            self.assertEqual(build(pkg, store, jobs=2).diagnostics, [])
            (pkg / "help/first.txt").unlink()
            diags = build(pkg, store, jobs=2).diagnostics
            self.assertTrue(any("E0144" in d and "help/first.txt" in d for d in diags), diags)
            (pkg / "help/first.txt").write_text("hello")

            # Missing entry, wrong-case entry, and file-as-folder in `[app] files` fail check on btrc.toml.
            for bad_files, expected in (('["nope.txt"]', "nope.txt"), ('["own.otf"]', "Own.otf"), ('["Own.otf/"]', "folder")):
                with self.subTest(bad_files=bad_files):
                    (pkg / "btrc.toml").write_text(manifest.replace('["Own.otf", "help/"]', bad_files))
                    diags = build(pkg, store, jobs=2, check_only=True).diagnostics
                    self.assertTrue(any("btrc.toml:" in d and "E0144" in d and expected in d for d in diags), diags)

    def test_run_and_test_find_declared_app_files_without_blocking(self):
        with tempfile.TemporaryDirectory() as folder:
            room = Path(folder)
            store = room / "store"
            app = room / "Notes"
            (app / "help").mkdir(parents=True)
            (app / "help/tip.txt").write_text("press save")
            (app / "btrc.toml").write_text('[package]\nname = "Notes"\nstdlib = ["Library.Core", "Library.System"]\n\n[app]\nname = "Notes"\nfiles = ["help/"]\n')
            (app / "Tips.btrc").write_text(
                'import Library.Core.Concurrency.MainQueue;\nimport Library.Core.Reactive.Background;\nimport Library.System.App;\n\n'
                'public string loadTip() {\n'
                '\tstring got = "";\n'
                '\tRun loading = App.file("help/tip.txt").load((bytes) => { got = string.fromBytes(bytes); });\n'
                '\twhile (!loading.isDone) { MainThread.waitForValues(1000000000); }\n'
                '\treturn got;\n}\n'
            )
            (app / "Main.btrc").write_text('import Notes.Tips;\n\nvoid main() {\n\tConsole.print(loadTip());\n}\n')
            tests_pkg = app / "tests"
            tests_pkg.mkdir()
            (tests_pkg / "btrc.toml").write_text('[package]\nname = "NotesTests"\nstdlib = ["Library.Core", "Library.Testing"]\n\n[dependencies]\nNotes = { path = ".." }\n')
            (tests_pkg / "Main.btrc").write_text('import Library.Testing.TestProgram;\n\ni32 main(Vector<string> args) {\n\treturn TestProgram.run(@tests(), args);\n}\n')
            (tests_pkg / "TipsTest.btrc").write_text('import Library.Testing.Expect;\nimport Notes.Tips;\n\nclass TipsTest {\n\t@test void readsTip() {\n\t\tExpect.equal(loadTip(), "press save");\n\t}\n}\n')
            ran = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "run", str(app), "--store", str(store)],
                                 env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python")}, capture_output=True, text=True, timeout=180)
            self.assertEqual((ran.returncode, ran.stdout, ran.stderr), (0, "press save\n", ""))
            tested = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "test", str(tests_pkg), "--store", str(store)],
                                    env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python")}, capture_output=True, text=True, timeout=180)
            self.assertEqual(tested.returncode, 0, tested.stdout + tested.stderr)


class BundledFontsAndAndroidTests(unittest.TestCase):
    """SFNT FontInfo, non-blocking Theme.fontFile, Web `@font-face` emission, and Android APK bundling in `Bundle`."""

    def test_font_info_theme_font_file_web_font_face_and_android_apk_bundle(self):
        with tempfile.TemporaryDirectory() as folder:
            room = Path(folder)
            store = room / "store"
            inter = ROOT / "stdlib/Fonts/Inter/Inter.ttf"
            harness = room / "Harness"
            harness.mkdir()
            shutil.copy(inter, harness / "Inter.ttf")
            (harness / "btrc.toml").write_text(f"""[package]
name = "Harness"
stdlib = ["Library.Core", "Library.Fonts", "Library.System", "Library.UI"]

[app]
name = "Harness"
files = ["Inter.ttf"]

[dependencies]
AppleApp = {{ path = "{ROOT / 'tools/apple-app'}" }}
BtrcDev = {{ path = "{ROOT / 'tools/btrc-dev'}" }}
""")
            (harness / "Main.btrc").write_text(FONT_THEME_AND_BUNDLE)
            built = build(harness, store, jobs=2)
            self.assertEqual(built.diagnostics, [])

            # 1. FontInfo + non-blocking Theme.fontFile resolution in UISession.
            out = subprocess.run([built.executable, "fontinfo"], capture_output=True, text=True, check=True, timeout=60).stdout.splitlines()
            self.assertEqual(out, ["1 Inter 100..900 false", "bad 0 none", "before system", "after Inter"])

            # 2. Sample app folder with Inter.ttf, icon, and help/first.txt for Web and Android bundling.
            sample = room / "Songs"
            (sample / "help").mkdir(parents=True)
            (sample / "btrc.toml").write_text(FULL.replace("build = 7", 'build = 7\nicon = "songs.png"\nfiles = ["Inter.ttf", "help/"]'))
            (sample / "songs.png").write_bytes(square(1024))
            shutil.copy(inter, sample / "Inter.ttf")
            (sample / "help/first.txt").write_text("how to sing")
            bin_dir = room / "fake-bin"
            (bin_dir / "Files").mkdir(parents=True)
            (bin_dir / "Files/Inter.ttf").symlink_to(sample / "Inter.ttf")
            (bin_dir / "Files/help").symlink_to(sample / "help")

            # 2a. Web bundle emits @font-face into index.html and copies Files/.
            wasm = bin_dir / "Songs.wasm"
            wasm.write_bytes(web_wasm_with_page("<!doctype html><html><head><title></title></head><body></body></html>"))
            web_out = room / "web-out"
            subprocess.run([built.executable, "bundle", "web", str(sample), str(wasm), str(web_out)], check=True, timeout=60)
            html = (web_out / "index.html").read_text()
            self.assertIn("@font-face{font-family:'Inter';src:url('Files/Inter.ttf');font-weight:100 900;font-style:normal;font-display:swap}", html)
            self.assertTrue((web_out / "Files/Inter.ttf").is_file())
            self.assertEqual((web_out / "Files/help/first.txt").read_text(), "how to sing")
            web_names = {each["name"] for each in json.loads((web_out / "bundle.json").read_text())["outputs"]}
            self.assertEqual(web_names, {"program.wasm", "index.html", "Files/Inter.ttf", "Files/help/first.txt"})

            # 2b. Android bundle writes signed APK with assets/Files, lib/x86_64/libmain.so, classes.dex, AndroidManifest.xml.
            android_so = bin_dir / "Songs"
            android_so.write_bytes(android_library())
            android_out = room / "android-out"
            subprocess.run([built.executable, "bundle", "android", str(sample), str(android_so), str(android_out)], check=True, timeout=60)
            apk = android_out / "Songs & <Sounds>.apk"
            self.assertTrue(apk.is_file())
            android_names = {each["name"] for each in json.loads((android_out / "bundle.json").read_text())["outputs"]}
            self.assertEqual(android_names, {"Songs & <Sounds>.apk"})
            with zipfile.ZipFile(apk) as archive:
                self.assertIsNone(archive.testzip())
                entries = set(archive.namelist())
                self.assertTrue({"AndroidManifest.xml", "classes.dex", "resources.arsc", "lib/x86_64/libmain.so",
                                 "assets/Files/Inter.ttf", "assets/Files/help/first.txt"} <= entries, entries)
                self.assertEqual(archive.read("assets/Files/help/first.txt"), b"how to sing")
                self.assertEqual(archive.read("assets/Files/Inter.ttf"), inter.read_bytes())


if __name__ == "__main__":
    unittest.main()
