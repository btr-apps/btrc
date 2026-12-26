"""Objects of Qt 6: who ends one, what a call says after Qt has ended it, and where an error in a lambda or an override comes out. It runs
without a display, on Qt's own platform for that. And what an app has of Qt and of WinUI that chooses neither: nothing.

From the repository root on Linux, in a shell in which programs find Qt 6 (`libQt6Widgets.so.6`) and its platforms (`QT_PLUGIN_PATH`):
    env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_qt.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from btrc import build
from tests import native_sdks, real_headers

NO_QT = 77
OWNERS = """import Library.Interop.Qt.Qt;
import Library.UI.Qt.Classes;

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
	if (!Qt.isThere()) {
		return NO_QT;
	}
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
	UI.run((_commands) => UI.window("Plain", 200.0, 100.0).body(UI.label("nothing chosen")));
}
"""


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
                found = self._found("windows", ["Microsoft.UI", "Microsoft_UI", "WindowsAppRuntime", "TryCreatePackageDependency", "WinUI"])
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
