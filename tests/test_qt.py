"""Objects of Qt 6: who ends one, what a call says after Qt has ended it, and where an error in a lambda or an override comes out. It runs
without a display, on Qt's own platform for that. Windows of Qt in an X server of the test's own, which no display shows: the settings window
with a list of 100,000 rows, the look window, one that follows what a person wishes for all apps, and one of which AT-SPI says what a screen
reader gets. And what an app has of Qt and of WinUI that chooses neither: nothing.

From the repository root on Linux, in a shell in which programs find Qt 6 (`libQt6Widgets.so.6`) and its platforms (`QT_PLUGIN_PATH`),
with `Xvfb`, `dbus-daemon` and `dbus-send` for the windows:
    env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_qt.py
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import unittest
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from btrc import build
from tests import native_sdks, real_headers

NO_QT = 77
OWNERS = """import Library.Interop.Qt.Qt;
import Library.UI.Qt.{Classes, Raw};

/// A widget of the program, with a field that Qt knows nothing of.
class Named extends QWidget {
	const string name;
	bool isBroken = false;

	Named(Qt qt, string name, QWidget? parent = null) {
		super(beginQWidget(qt, parent));
		self.name = name;
	}

	public override void paintEvent(QPaintEvent? _event) {
		Console.print(f"{self.name} draws itself");
		if (self.isBroken) {
			throw StateError(f"{self.name} can't draw");
		}
	}
}

/// Lets Qt do what it has put off, which takes a few turns of its loop: the program asks, Qt ends the object, and the program lets go.
void turn(Qt qt) {
	for (i64 i = 0; i < 4; i += 1) {
		qt.whenWoken(() => QCoreApplication.quit(qt));
		qt.waker.wake();
		QApplication.exec(qt);
	}
	qt.whenWoken(null);
}

/// Says when Qt ends the widget.
void tellEnd(Qt qt, QWidget widget, string name) {
	qt.connect(widget, "destroyed(QObject*)", (_values) => Console.print(f"{name} has ended"));
}

string messageOf(@ui Function<void()> work) {
	try {
		work();
	} catch (IError error) {
		return error.message();
	}
	return "nothing";
}

/// Without a parent, a widget ends with the last reference to it.
void alone(Qt qt) {
	QWidget? first = makeQWidget(qt);
	QWidget? second = first;
	if (first != null) {
		tellEnd(qt, first, "one alone");
	}
	first = null;
	turn(qt);
	Console.print(f"one reference is left: {second.isOver}");
	second = null;
	turn(qt);
}

/// With a parent it stays when the program drops it, and ends with the parent.
void inParent(Qt qt) {
	QWidget? parent = makeQWidget(qt);
	if (parent != null) {
		tellEnd(qt, parent, "a parent");
		tellEnd(qt, makeQWidget(qt, parent), "its child");
		turn(qt);
		Console.print("the parent is still there");
	}
	parent = null;
	turn(qt);
}

/// Qt ends the parent, and the child with it, while the program still has the child.
void endedByQt(Qt qt) {
	QWidget child = makeQWidget(qt);
	QWidget parent = makeQWidget(qt);
	child.putInto(parent);
	parent.end();
	turn(qt);
	Console.print(f"ended by Qt: {child.isOver}, a call says: {messageOf(() => child.setWindowTitle("late"))}");
}

/// What Qt has made stays when the program drops it.
void madeByQt(Qt qt) {
	QClipboard? clipboard = QGuiApplication.clipboard(qt);
	u64 address = clipboard.address || 0;
	clipboard = null;
	turn(qt);
	QClipboard? again = QGuiApplication.clipboard(qt);
	Console.print(f"Qt's own is the same one: {address != 0 && again.address == address}, ended: {again.isOver}");
}

/// A widget of the program keeps its fields while a parent has it.
void ofTheProgram(Qt qt) {
	QWidget parent = makeQWidget(qt);
	tellEnd(qt, Named(qt, "a widget of the program", parent), "a widget of the program");
	turn(qt);
	QPixmap _seen = parent.grab(QRect(0, 0, 9, 9));
	parent.end();
	turn(qt);
}

/// An error goes to whoever has called Qt, and not through C++.
void errors(Qt qt) {
	QCheckBox box = makeQCheckBox(qt);
	QtConnection heard = box.onToggled((isOn) => {
		throw StateError(f"toggled to {isOn}");
	});
	Console.print(f"setChecked throws: {messageOf(() => box.setChecked(true))}, checked: {box.isChecked()}");
	heard.close();
	Console.print(f"without the lambda: {messageOf(() => box.setChecked(false))}, checked: {box.isChecked()}");
	Named broken = Named(qt, "a broken widget");
	broken.isBroken = true;
	string grabbed = messageOf(() => {
		QPixmap _seen = broken.grab(QRect(0, 0, 9, 9));
	});
	Console.print(f"grab throws: {grabbed}");
}

i32 main() {
	if (!hasQt()) {
		return NO_QT;
	}
	Console.print(f"new enough for 6.0, 6.999 and 7.0: {Qt.isNewEnough("6.0.0")} {Qt.isNewEnough("6.999.0")} {Qt.isNewEnough("7.0.0")}");
	Qt qt = startQt();
	QApplication application = makeQApplication(qt);
	QGuiApplication.setQuitOnLastWindowClosed(qt, false);
	alone(qt);
	inParent(qt);
	endedByQt(qt);
	madeByQt(qt);
	ofTheProgram(qt);
	errors(qt);
	turn(qt);
	application.end();
	Console.print("the end");
	return 0;
}
""".replace("NO_QT", str(NO_QT))
PRINTED = """\
new enough for 6.0, 6.999 and 7.0: true false false
one reference is left: false
one alone has ended
the parent is still there
a parent has ended
its child has ended
ended by Qt: true, a call says: Qt has already ended this object
Qt's own is the same one: true, ended: false
a widget of the program draws itself
a widget of the program has ended
setChecked throws: toggled to true, checked: true
without the lambda: nothing, checked: false
a broken widget draws itself
grab throws: a broken widget can't draw
the end
"""
PLAIN = """import Library.UI.View.UI;

void main() {
	UI.run((_commands) => [UI.window("Plain", 200.0, 100.0).body(UI.label("nothing chosen"))]);
}
"""


# A bus for one test. It starts no services, so nothing of the desktop comes on it.
BUS = """\
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path=PLACE</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""
# What desktop_portal.py changes, one after the other, as the app hears it.
WISHES = """\
ThemeMode.Light, light, less motion false
ThemeMode.HighContrast, light, less motion false
ThemeMode.HighContrast, light, less motion true
ThemeMode.Light, light, less motion true
ThemeMode.Light, light, less motion false
ThemeMode.Dark, dark, less motion false
ThemeMode.HighContrast, dark, less motion false
"""


def write_symbols(data: Path) -> None:
    """An icon theme with the symbols of `tests/ui_look`, each a gray line. A desktop has one, and this display has no desktop."""
    def part(kind: bytes, text: bytes) -> bytes:
        return struct.pack(">I", len(text)) + kind + text + struct.pack(">I", zlib.crc32(kind + text))
    folder = data / "icons" / "hicolor" / "32x32" / "actions"
    folder.mkdir(parents=True)
    (folder.parents[1] / "index.theme").write_text(
        "[Icon Theme]\nName=Hicolor\nComment=\nDirectories=32x32/actions\n\n[32x32/actions]\nSize=32\nType=Fixed\nContext=Actions\n")
    clear, line = bytes(1 + 32 * 4), b"\0" + b"\x80\x80\x80\xff" * 32
    picture = (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", 32, 32, 8, 6, 0, 0, 0))
               + part(b"IDAT", zlib.compress(clear * 14 + line * 2 + clear * 16)) + part(b"IEND", b""))
    for name in ("dialog-information", "user-trash"):
        (folder / f"{name}.png").write_bytes(picture)


def until(there: Callable[[], bool], what: str) -> None:
    """Waits for something that a program of the test makes."""
    end = time.monotonic() + 30
    while not there():
        if time.monotonic() > end:
            raise AssertionError(f"{what} hasn't come")
        time.sleep(0.05)


def replied(address: str, name: str, path: str, member: str, *given: str) -> list[str]:
    """The texts and paths in what an object on a bus answers. One that doesn't know the call has none."""
    command = ["dbus-send", f"--bus={address}", "--print-reply", "--reply-timeout=5000", f"--dest={name}", path, member, *given]
    said = subprocess.run(command, capture_output=True, text=True, timeout=30)
    return re.findall(r'(?:string|object path) "(.*)"', said.stdout)


def spoken(address: str) -> dict[str, tuple[str, str]]:
    """What a screen reader finds of the one app on a bus: for the role and name of each thing in it, the app's own name on the bus and the path."""
    apps = [name for name in replied(address, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames") if name.startswith(":")]
    left, found = [(app, "/org/a11y/atspi/accessible/root") for app in apps], {}
    while left:
        app, path = left.pop()
        role = replied(address, app, path, "org.a11y.atspi.Accessible.GetRoleName")
        name = replied(address, app, path, "org.freedesktop.DBus.Properties.Get", "string:org.a11y.atspi.Accessible", "string:Name")
        found[" ".join(role + name)] = (app, path)
        children = replied(address, app, path, "org.a11y.atspi.Accessible.GetChildren")
        left += zip(children[::2], children[1::2], strict=True)
    return found


def made(root: str, name: str, code: str, packages: list[str], target: str = "", check_only: bool = False):
    """The result of a build of a program with this code."""
    folder = Path(root, name)
    folder.mkdir()
    wanted = ", ".join(f'"{each}"' for each in packages)
    (folder / "btrc.toml").write_text(f'[package]\nname = "{name}"\nstdlib = [{wanted}]\n')
    (folder / "Main.btrc").write_text(code)
    return build.build(folder, Path(root, "store"), jobs=4, **({"target": target} if target else {}), check_only=check_only)


class Objects(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "Library.UI has Qt on Linux")
    def test_who_ends_an_object(self) -> None:
        """The four rules of `QtObject`, among them a widget that Qt ends first, and the two ways out of an error."""
        with TemporaryDirectory(prefix="btrc-qt-", ignore_cleanup_errors=True) as root:
            result = made(root, "QtOwners", OWNERS, ["Library.Core", "Library.Interop.Qt", "Library.UI.Qt"])
            self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
            hidden = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "XDG_RUNTIME_DIR": root}
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60, env=hidden)
        if done.returncode == NO_QT:
            self.skipTest("programs find no Qt 6 here")
        self.assertEqual((done.stdout, done.returncode), (PRINTED, 0), done.stderr)


@unittest.skipUnless(sys.platform.startswith("linux"), "Library.UI has Qt on Linux")
class Windows(unittest.TestCase):
    """Windows that use themselves as a person does, look at their own pictures, and count the steps that were right."""

    @contextlib.contextmanager
    def _display(self) -> Iterator[tuple[Path, dict[str, str]]]:
        """An X server that no display shows, and a folder and an environment for one program in it."""
        if shutil.which("Xvfb") is None:
            self.skipTest("there is no Xvfb here")
        with TemporaryDirectory(prefix="btrc-qt-", ignore_cleanup_errors=True) as root:
            place = Path(root, "display")
            with place.open("w") as out:
                command = ["Xvfb", "-displayfd", str(out.fileno()), "-screen", "0", "1280x900x24", "-nolisten", "tcp"]
                server = subprocess.Popen(command, pass_fds=[out.fileno()], stderr=subprocess.DEVNULL)
            try:
                until(lambda: place.read_text().endswith("\n"), "the X server")
                hidden = ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "QT_STYLE_OVERRIDE", "BTRC_GUI_BACKGROUND")
                own = {name: value for name, value in os.environ.items() if name not in hidden}
                write_symbols(Path(root, "data"))
                yield Path(root), own | {
                    "DISPLAY": f":{place.read_text().strip()}", "QT_QPA_PLATFORM": "xcb", "XDG_RUNTIME_DIR": root, "XDG_DATA_HOME": str(Path(root, "data")),
                    "XDG_CONFIG_HOME": str(Path(root, "config")), "XDG_CACHE_HOME": str(Path(root, "cache")),
                }
            finally:
                server.terminate()
                server.wait()

    def _bus(self, root: Path, running: contextlib.ExitStack) -> str:
        """The address of a bus for this test alone."""
        if shutil.which("dbus-daemon") is None:
            self.skipTest("there is no dbus-daemon here")
        place = root / "bus"
        (root / "bus.conf").write_text(BUS.replace("PLACE", str(place)))
        bus = subprocess.Popen(["dbus-daemon", f"--config-file={root / 'bus.conf'}", "--nofork", "--nopidfile"])
        running.callback(bus.wait)
        running.callback(bus.terminate)
        until(place.exists, "the session bus")
        return f"unix:path={place}"

    def _built(self, name: str, root: Path) -> str:
        """The program in tests/`name`, from a copy of its folder."""
        for each in (name, "ui_look"):
            shutil.copytree(Path(__file__).parent / each, root / each, ignore=shutil.ignore_patterns("build"))
        result = build.build(root / name, root / "store", jobs=4)
        self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
        return str(result.executable)

    def _run(self, name: str, root: Path, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
        """Builds the program in tests/`name`, and runs it in the display. It leaves its pictures in its folder."""
        done = subprocess.run([self._built(name, root)], capture_output=True, text=True, timeout=180, env=environment, cwd=root / name)
        if done.returncode == NO_QT:
            self.skipTest("programs find no Qt 6 here")
        return done

    def test_a_settings_window_and_a_list_are_used(self) -> None:
        with self._display() as (root, environment):
            done = self._run("qt_settings", root, environment)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_look(self) -> None:
        """An app's theme, light, dark and high contrast, the motion of views and the mark of the keys."""
        with self._display() as (root, environment):
            done = self._run("qt_look", root, environment)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_font_that_the_app_brings(self) -> None:
        """Every letter of the font is equally wide, and it has a name that this computer doesn't know."""
        if shutil.which("fc-match") is None:
            self.skipTest("there is no fc-match here")
        with self._display() as (root, environment):
            asked = ["fc-match", "--format=%{file}\\n%{family[0]}", "monospace"]
            font, family = subprocess.run(asked, capture_output=True, text=True, timeout=60, env=environment, check=True).stdout.split("\n")
            command = [self._built("qt_fonts", root), font, family]
            done = subprocess.run(command, capture_output=True, text=True, timeout=180, env=environment, cwd=root / "qt_fonts")
        if done.returncode == NO_QT:
            self.skipTest("programs find no Qt 6 here")
        self.assertEqual(done.stdout.splitlines(), ["the system's font: i and W have two widths", "the app's font: i and W have one width"], done.stderr)
        self.assertEqual(done.returncode, 0)

    def test_what_a_person_wishes_for_all_apps(self) -> None:
        """High contrast, less motion and dark colors change while a window is open, as a desktop portal says it."""
        with self._display() as (root, environment), contextlib.ExitStack() as running:
            environment |= {"DBUS_SESSION_BUS_ADDRESS": self._bus(root, running), "XDG_CURRENT_DESKTOP": "GNOME"}
            # The portal changes its answers once it is asked for the first time, so a slow build doesn't matter.
            portal = subprocess.Popen([sys.executable, "-I", str(Path(__file__).parent / "desktop_portal.py"), "600"], env=environment, stdout=subprocess.DEVNULL)
            running.callback(portal.wait)
            running.callback(portal.terminate)
            done = self._run("qt_wishes", root, environment)
        self.assertEqual((done.stdout.partition(" pictures")[0].rpartition("\n")[0] + "\n", done.returncode), (WISHES, 0), done.stderr)

    def test_a_screen_reader_gets_the_words_for_a_value(self) -> None:
        """AT-SPI has a number for the value of a slider, and an attribute for the text. The app says "-6 dB", and "-3 dB" after its button."""
        with self._display() as (root, environment), contextlib.ExitStack() as running:
            address, program = self._bus(root, running), self._built("qt_spoken", root)
            environment |= {"AT_SPI_BUS_ADDRESS": address, "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1"}
            app = subprocess.Popen([program], env=environment, cwd=root / "qt_spoken")
            running.callback(app.wait)
            running.callback(app.terminate)
            until(lambda: app.poll() is not None or "slider Gain" in spoken(address), "the slider")
            if app.poll() == NO_QT:
                self.skipTest("programs find no Qt 6 here")
            self.assertIsNone(app.poll(), "the program has ended")
            things = spoken(address)
            attributes, slider, button = "org.a11y.atspi.Accessible.GetAttributes", things["slider Gain"], things["push button Louder"]
            self.assertEqual(replied(address, *slider, attributes), ["valuetext", "-6 dB"])
            replied(address, *button, "org.a11y.atspi.Action.DoAction", "int32:0")
            until(lambda: replied(address, *slider, attributes) == ["valuetext", "-3 dB"], "the other text")
            self.assertEqual(replied(address, *button, attributes), [], "a button has no text for a value")
            self.assertIsNone(app.poll())

    def test_the_answers_to_a_question(self) -> None:
        """A driver presses the buttons of three message boxes. The program itself answers one before Qt has shown it and one that is seen, and
        closes its window while it asks the last."""
        with self._display() as (root, environment), contextlib.ExitStack() as running:
            address, program = self._bus(root, running), self._built("qt_asking", root)
            environment |= {"AT_SPI_BUS_ADDRESS": address, "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1"}
            app = subprocess.Popen([program], env=environment, cwd=root / "qt_asking", stdout=subprocess.PIPE, text=True)
            running.callback(app.wait)
            running.callback(app.terminate)
            for button in "Don't Save", "Cancel", "Save":
                until(lambda: app.poll() is not None or {f"push button {button}", f"label press {button}"} <= set(spoken(address)), f"'{button}'")
                if app.poll() == NO_QT:
                    self.skipTest("programs find no Qt 6 here")
                self.assertIsNone(app.poll(), "the program has ended")
                things = spoken(address)
                self.assertLessEqual({"label Save the changes?", "label They're lost if you don't."}, set(things))
                replied(address, *things[f"push button {button}"], "org.a11y.atspi.Action.DoAction", "int32:0")
            printed = app.communicate(timeout=60)[0]
            self.assertEqual(printed.splitlines(), [
                "Don't Save 0, Cancel 1, Save 2",
                "the focus is back: true",
                "answered before it was shown: 1, the focus stays where the answer has put it: true",
                "in the picture: true",
                "answered by the program: 1, the focus stays where the answer has put it: true",
                "no answer when the window closed: true",
            ])
            self.assertEqual(app.returncode, 0)


class Unchosen(unittest.TestCase):
    """An app that says neither `useQt()` nor `useWinUI()` has nothing of either in what the compiler writes for it."""

    def _found(self, target: str, names: list[str]) -> list[str]:
        """Which of these names are in the C of an app that has only a window with a label."""
        with TemporaryDirectory(prefix="btrc-plain-", ignore_cleanup_errors=True) as root:
            result = made(root, "PlainApp", PLAIN, ["Library.Core", "Library.UI"], target)
            self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
            sources = result.outputs or sorted(map(str, Path(root, "PlainApp", "build").rglob("*.c")))
            self.assertTrue(sources, "the build has left no C")
            text = "\n".join(Path(each).read_text(errors="replace") for each in sources)
        self.assertIn("nothing chosen", text)
        return [name for name in names if name in text]

    @unittest.skipUnless(sys.platform.startswith("linux"), "Library.UI has Qt on Linux")
    def test_nothing_of_qt(self) -> None:
        self.assertEqual(self._found("", ["libQt6", "QWidget", "QApplication", "QObject", "qVersion"]), [])

    def test_nothing_of_winui(self) -> None:
        with real_headers.system("windows", self) as sdk, TemporaryDirectory(prefix="btrc-cc-") as root:
            with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(Path(root, "cc"), sdk.compiler)}):
                found = self._found("windows", ["Microsoft.UI", "Microsoft_UI", "WindowsAppRuntime", "TryCreatePackageDependency", "WinUIBackend", "WinUIViews"])
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
