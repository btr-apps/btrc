"""End-to-end Linux D-Bus StatusNotifierItem + com.canonical.dbusmenu integration tests over a private dbus-daemon.

Runs on Linux when `dbus-daemon` is available:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_linux_tray.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from tests.test_audio_graph import ROOT, manifest
from tests.test_system_dbus import private_bus

STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)


@unittest.skipUnless(sys.platform == "linux" and shutil.which("dbus-daemon"), "needs Linux with dbus-daemon")
class LinuxDBusTrayTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.bus, self.address = private_bus(self, self.folder)
        self.env = {
            **os.environ,
            "DBUS_SESSION_BUS_ADDRESS": self.address,
            "BTRC_REPORT": "fail",
            "QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM", "offscreen"),
        }

    def build_app(self, code: str) -> str:
        package = self.folder / "tray_app"
        package.mkdir()
        (package / "btrc.toml").write_text(
            manifest("TrayApp", "Library.Core", "Library.Commands", "Library.Image", "Library.System", "Library.System.DBus", "Library.UI")
        )
        (package / "Main.btrc").write_text(code)
        built = build(package, Path(STORE.name), jobs=4)
        self.assertEqual(built.diagnostics, [], built.diagnostics)
        return built.executable

    def test_graceful_fallback_without_watcher_or_bus(self):
        exe = self.build_app("""
import Library.UI.Services.TrayItem;

void main() {
	TrayItem tray = TrayItem("Deck", "Ready", "gearshape.fill");
	try {
		Console.print(f"shown={tray.isShown} title={tray.title} tip={tray.tooltip}");
	} finally {
		tray.close();
	}
}
""")
        # 1. Private bus with NO StatusNotifierWatcher -> returns isShown=false quickly.
        done = subprocess.run([exe], env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.strip(), "shown=false title=Deck tip=Ready")

        # 2. No DBUS_SESSION_BUS_ADDRESS and empty XDG_RUNTIME_DIR -> returns isShown=false quickly.
        no_bus = {k: v for k, v in self.env.items() if k not in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")}
        done2 = subprocess.run([exe], env=no_bus, capture_output=True, text=True, timeout=15)
        self.assertEqual((done2.returncode, done2.stderr), (0, ""), done2.stdout)
        self.assertEqual(done2.stdout.strip(), "shown=false title=Deck tip=Ready")

    def test_sni_dbusmenu_gtk_and_qt_end_to_end(self):
        exe = self.build_app("""
import Library.Commands.{Command, Commands, Parameter};
import Library.Core.Concurrency.{Atomic, MainQueue, Mutex};
import Library.Core.Time.Clock;
import Library.Image.{Color, Image, PNGCodec};
import Library.System.{File, Path};
import Library.System.DBus.{DBusConnection, DBusInterface, DBusValue};
import Library.UI.Backends.{LinuxTrayProtocol, Qt};
import Library.UI.Services.{Menu, TrayItem};

void waitUntil(Function<bool()> ready, i64 maxMs = 3000) {
	i64 elapsed = 0;
	while (!ready() && elapsed < maxMs) {
		MainThread.takeAll();
		Clock.sleepMillis(10);
		elapsed += 10;
	}
}

DBusConnection startWatcher(Mutex<Vector<string>> registered) {
	DBusConnection watcher = DBusConnection.session();
	watcher.serve(SNI_WATCHER_PATH, [DBusInterface(SNI_WATCHER,
		methods = [
			DBusMethod("RegisterStatusNotifierItem", takes = "s", gives = "", run = (args) => {
				registered.lock().value.push(args[0].asText() || "");
				return DBusValue.row();
			}),
		],
		properties = [
			DBusProperty("IsStatusNotifierHostRegistered", "b", () => DBusValue.flag(true)),
			DBusProperty("ProtocolVersion", "i", () => DBusValue.i32(0)),
		],
	)]);
	watcher.requestName(SNI_WATCHER);
	return watcher;
}

void main() {
	// 1. Start mock org.kde.StatusNotifierWatcher on the private session bus.
	Mutex<Vector<string>> registered = Mutex<Vector<string>>([]);
	DBusConnection? watcher = startWatcher(registered);

	// 2. Write a real 4x4 PNG icon to test async PNG decoding into IconPixmap.
	string pngPath = Path.join(File.realPath("."), "tray_icon.png");
	Image srcImg = Image.allocate(4, 4);
	srcImg.fill(Color(0x12, 0x34, 0x56, 0xFF));
	File.writeBytes(pngPath, PNGCodec.encode(srcImg));

	// 3. Create TrayItem through default GtkServices with hierarchical Menu.
	Commands cmds = Commands();
	bool mute = false;
	cmds.flag("audio.mute", "Mute", read = () => mute, write = (on) => { mute = on; });
	Choice quality = cmds.choice("audio.quality", "Quality", ["Low", "High"], 0);
	bool activated = false;
	bool opened = false;
	bool refreshed = false;
	cmds.action("app.open", "Open_Window", () => { opened = true; }, shortcut = "Primary+O", section = "Main");
	cmds.action("app.disabled", "Locked", () => {}, isEnabled = () => false, section = "Main");

	Menu menu = Menu("TrayMenu", cmds.all(), cmds, refresh = () => {
		refreshed = true;
		return cmds.all();
	});
	try {
		TrayItem tray = TrayItem("DeckPad", "Idle", "gearshape.fill");
		try {
			DBusConnection host = DBusConnection.session();
			Atomic<i64> layoutSignals = Atomic<i64>(0);
			Atomic<i64> propSignals = Atomic<i64>(0);
			Atomic<i64> statusSignals = Atomic<i64>(0);
			if (!tray.isShown) {
				throw StateError("expected tray.isShown == true with StatusNotifierWatcher");
			}
			string itemBus = registered.lock().value[0];
			host.listen(itemBus, MENU_PATH, MENU_IFACE, "LayoutUpdated", types = "ui", heard = (_v) => { layoutSignals.add(1); });
			host.listen(itemBus, MENU_PATH, MENU_IFACE, "ItemsPropertiesUpdated", types = "a(ia{sv})a(ias)", heard = (_v) => { propSignals.add(1); });
			host.listen(itemBus, SNI_PATH, SNI_IFACE, "NewStatus", types = "s", heard = (_v) => { statusSignals.add(1); });

			tray.menu = menu;
			tray.title = "DeckPad Live";
			tray.tooltip = "Connected";
			tray.attention = true;
			tray.iconPath = pngPath;
			tray.onActivate = () => { activated = true; };

			waitUntil(() => statusSignals.get() >= 1 && layoutSignals.get() >= 1);
			// Wait for PNG off-thread decode into IconPixmap.
			waitUntil(() => {
				DBusValue pix = host.call(itemBus, SNI_PATH, "org.freedesktop.DBus.Properties", "Get", [DBusValue.text(SNI_IFACE), DBusValue.text("IconPixmap")], answers = "v")[0].inside();
				return pix.length == 1;
			});

			// Verify SNI properties over live D-Bus wire.
			DBusValue allProps = host.call(itemBus, SNI_PATH, "org.freedesktop.DBus.Properties", "GetAll", [DBusValue.text(SNI_IFACE)], answers = "a{sv}")[0];
			string sTitle = allProps.find("Title")?.asText() || "";
			string sStatus = allProps.find("Status")?.asText() || "";
			bool itemIsMenu = allProps.find("ItemIsMenu")?.asFlag() == true;
			DBusValue? pixProp = allProps.find("IconPixmap");
			i64 pixW = pixProp != null && pixProp.length == 1 ? (pixProp[0][0].asInteger() || 0) : 0;
			MemoryRange<u8>? pixBytes = pixProp != null && pixProp.length == 1 ? pixProp[0][2].asBytes() : null;
			bool pixOk = pixW == 4 && pixBytes != null && pixBytes.length == 64 && pixBytes[0] == 0xFF && pixBytes[1] == 0x12 && pixBytes[2] == 0x34 && pixBytes[3] == 0x56;

			// Activate(10, 20) dispatches back to UI thread.
			host.call(itemBus, SNI_PATH, SNI_IFACE, "Activate", [DBusValue.i32(10), DBusValue.i32(20)], answers = "");
			waitUntil(() => activated);

			// Inspect dbusmenu layout over wire.
			DBusValue layoutAns = host.call(itemBus, MENU_PATH, MENU_IFACE, "GetLayout", [DBusValue.i32(0), DBusValue.i32(-1), DBusValue.texts([])], answers = "u(ia{sv}av)");
			DBusValue kids = layoutAns[1][2];
			// Root children: Mute (1), Quality submenu (2 -> children 3, 4), Separator (5), Open_Window (6), Locked (7).
			i64 muteId = kids[0].inside()[0].asInteger() || 0;
			i64 highId = kids[1].inside()[2][1].inside()[0].asInteger() || 0;
			i64 openId = kids[3].inside()[0].asInteger() || 0;
			string openLabel = kids[3].inside()[1].find("label")?.asText() || "";

			// Click Mute, High radio option, and Open_Window over D-Bus Event.
			host.call(itemBus, MENU_PATH, MENU_IFACE, "Event", [DBusValue.i32(i32(muteId)), DBusValue.text("clicked"), DBusValue.variant(DBusValue.i32(0)), DBusValue.u32(0)], answers = "");
			host.call(itemBus, MENU_PATH, MENU_IFACE, "Event", [DBusValue.i32(i32(highId)), DBusValue.text("clicked"), DBusValue.variant(DBusValue.i32(0)), DBusValue.u32(0)], answers = "");
			host.call(itemBus, MENU_PATH, MENU_IFACE, "Event", [DBusValue.i32(i32(openId)), DBusValue.text("clicked"), DBusValue.variant(DBusValue.i32(0)), DBusValue.u32(0)], answers = "");
			host.call(itemBus, MENU_PATH, MENU_IFACE, "AboutToShow", [DBusValue.i32(0)], answers = "b");
			waitUntil(() => mute && quality.value == 1 && opened && refreshed && propSignals.get() >= 1);

			// Dynamic menu update emits LayoutUpdated with higher revision.
			i64 beforeLayouts = layoutSignals.get();
			cmds.action("app.extra", "Extra", () => {});
			menu.setCommands(cmds.all());
			waitUntil(() => layoutSignals.get() > beforeLayouts);

			// Watcher restart triggers automatic re-registration!
			i64 beforeRegs = registered.lock().value.length;
			watcher = null;
			Clock.sleepMillis(50);
			DBusConnection watcher2 = startWatcher(registered);
			waitUntil(() => registered.lock().value.length > beforeRegs);
			bool reregistered = registered.lock().value.length > beforeRegs;

			// Test QtServices.newTray works identically under useQt().
			useQt();
			TrayItem qtTray = TrayItem("QtDeck", "Qt Ready", "play.fill");
			bool qtShown = false;
			try {
				qtShown = qtTray.isShown;
			} finally {
				qtTray.close();
			}

			Console.print(f"title={sTitle}|status={sStatus}|itemIsMenu={itemIsMenu}|pixOk={pixOk}|activated={activated}|openLabel={openLabel}|mute={mute}|quality={quality.value}|opened={opened}|refreshed={refreshed}|rereg={reregistered}|qtShown={qtShown}");
		} finally {
			tray.close();
		}
	} finally {
		menu.close();
	}
}
""")
        done = subprocess.run([exe], cwd=self.folder, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(
            done.stdout.strip(),
            "title=DeckPad Live|status=NeedsAttention|itemIsMenu=false|pixOk=true|activated=true|openLabel=Open__Window|mute=true|quality=1|opened=true|refreshed=true|rereg=true|qtShown=true",
        )


if __name__ == "__main__":
    unittest.main()
