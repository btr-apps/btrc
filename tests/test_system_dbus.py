"""`Library.System.DBus`: the bytes of its messages, and objects that programs call over a real bus of their own.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_system_dbus.py
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from tests.test_audio_graph import ROOT, manifest

STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)

# A bus on which every program can do everything, and which nobody outside the test knows.
BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={path}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def text(value: str) -> bytes:
    return struct.pack("<I", len(value.encode())) + value.encode() + b"\0"


def padded(data: bytes, to: int) -> bytes:
    return data + bytes(-len(data) % to)


def private_bus(test: unittest.TestCase, folder: Path) -> tuple[subprocess.Popen, str]:
    """Starts a bus for one test, and returns it with its address."""
    config = folder / "bus.conf"
    config.write_text(BUS.format(path=folder / "bus"))
    bus = subprocess.Popen(["dbus-daemon", f"--config-file={config}", "--nofork", "--print-address"], stdout=subprocess.PIPE, text=True)
    test.addCleanup(bus.stdout.close)
    test.addCleanup(bus.wait, 20)
    test.addCleanup(bus.kill)
    return bus, bus.stdout.readline().strip()


class MessageTests(unittest.TestCase):
    def test_a_message_has_the_bytes_of_the_specification(self):
        # The same signal, put together by hand from the chapters "Marshaling" and "Message Protocol".
        body = padded(text("org.example.Player"), 4)
        entry = text("Volume") + b"\x01d\0"
        entry = padded(entry, 8) + struct.pack("<d", 0.5)
        body = padded(body + struct.pack("<I", len(entry)), 8) + entry + struct.pack("<I", 0)
        fields = b""
        for number, kind, value in ((1, b"o", text("/org/example")), (2, b"s", text("org.freedesktop.DBus.Properties")),
                                    (3, b"s", text("PropertiesChanged")), (8, b"g", b"\x08sa{sv}as\0")):
            fields = padded(fields, 8) + bytes([number, 1]) + kind + b"\0" + value
        whole = padded(b"l\x04\0\x01" + struct.pack("<III", len(body), 7, len(fields)) + fields, 8) + body
        with tempfile.TemporaryDirectory() as raw:
            package = Path(raw) / "DBus"
            shutil.copytree(ROOT / "stdlib" / "System" / "DBus", package, ignore=shutil.ignore_patterns("build"))
            (package / "Main.btrc").write_text("""import Library.Core.Bytes.Hex;
import Library.System.DBus.{DBusMessage, DBusValue};

void main() {
	DBusMessage message = DBusMessage(DBusMessageKind.Signal, DBusValue.row([
		DBusValue.text("org.example.Player"), DBusValue.map({"Volume": DBusValue.f64(0.5)}), DBusValue.texts([]),
	]));
	message.path = "/org/example";
	message.interfaceName = "org.freedesktop.DBus.Properties";
	message.member = "PropertiesChanged";
	MemoryRange<u8> bytes = message.bytes(7);
	Console.print(Hex.encode(bytes));
	DBusMessage back = DBusMessage.from(bytes);
	Console.print(f"{DBusMessage.lengthOf(bytes.sliceTo(16)) == bytes.length} {back.serial} {back.member} {back.types} {back.body[1].find("Volume")?.asNumber() || 0.0}");
	// Every type, in the order of a program on a machine that has the highest byte first.
	DBusReader big = DBusReader(Hex.decode("05000000" + "00000001" + "fffe" + "0003" + "00000002" + "6869" + "00"), BIG_ENDIAN);
	DBusValue read = big.readRow("ybnqs");
	Console.print(f"{read[0].asInteger() || 0} {read[1].asFlag() == true} {read[2].asInteger() || 0} {read[3].asInteger() || 0} {read[4].asText() || ""}");
	DBusValue raw = DBusValue.bytes(Hex.decode("00ff0a"));
	DBusMessage withBytes = DBusMessage(DBusMessageKind.Answer, DBusValue.row([
		DBusValue.u8(9), raw, DBusValue.variant(raw), DBusValue.array("y", [DBusValue.u8(7)]), DBusValue.bytes(MemoryRange.allocate<u8>(0)),
	]));
	withBytes.answers = 1;
	DBusValue got = DBusMessage.from(withBytes.bytes(8)).body;
	Vector<string> shown = [];
	for (i64 i = 1; i < got.length; i += 1) {
		MemoryRange<u8>? each = got[i].inside().asBytes();
		shown.push(each == null ? "none" : Hex.encode(each));
	}
	Console.print(f"{got.type} {shown} {got[1].length} {got[1][1].asInteger() || 0} {got[0].asBytes() == null}");
	for types in ["a", "(", "()", "a{vs}", "e", "(s", "a{s}", "a{ss"] {
		try { checkTypes(types); Console.print(f"{types} passes"); } catch (FormatError error) {}
	}
	for path in ["", "x", "/x/", "//x", "/x-y"] {
		if (isPath(path)) { Console.print(f"{path} passes"); }
	}
	try { DBusMessage.from(bytes.sliceTo(bytes.length - 3)); } catch (FormatError error) { Console.print(error.message()); }
}
""")
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            done = subprocess.run([built.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), [whole.hex(), "true 7 PropertiesChanged sa{sv}as 0.5", "5 true -2 3 hi",
                                                    '(yayvayay) ["00ff0a", "00ff0a", "07", ""] 3 255 true',
                                                    "a message of D-Bus ends too early"])


@unittest.skipUnless(sys.platform == "linux" and shutil.which("dbus-daemon"), "needs a system with dbus-daemon")
class BusTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.bus, self.address = private_bus(self, self.folder)
        self.env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": self.address, "BTRC_REPORT": "fail"}

    def make(self, code: str) -> str:
        package = self.folder / "program"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("App", "Library.Core", "Library.System", "Library.System.DBus"))
        (package / "Main.btrc").write_text("import Library.Core.Concurrency.Atomic;\nimport Library.Core.Text.ConsoleOutput;\nimport Library.Core.Time.Clock;\nimport Library.System.DBus.{DBusConnection, DBusInterface, DBusValue};\n" + code)
        built = build(package, Path(STORE.name), jobs=2)
        self.assertEqual(built.diagnostics, [], built.diagnostics)
        return built.executable

    def test_two_programs_call_each_other(self):
        program = self.make("""
const string NAME = "org.example.Player";
const string PLACE = "/org/example/Player";

DBusValue everyType() {
	return DBusValue.row([
		DBusValue.u8(255), DBusValue.flag(true), DBusValue.i16(-32768), DBusValue.u16(65535), DBusValue.i32(I32_MIN), DBusValue.u32(U32_MAX),
		DBusValue.i64(I64_MIN), DBusValue.u64(U64_MAX), DBusValue.f64(-0.25), DBusValue.text("Björk ♫"), DBusValue.path("/a/b_1"),
		DBusValue.types("a{sv}(yv)"), DBusValue.array("(ys)", [DBusValue.row([DBusValue.u8(1), DBusValue.text("")])]), DBusValue.array("x", []),
		DBusValue.map({"one": DBusValue.i32(1), "list": DBusValue.texts(["a", "b"])}), DBusValue.variant(DBusValue.variant(DBusValue.u8(3))),
	]);
}

void tryCall(DBusConnection bus, string interfaceName, string method, @exclusive Vector<DBusValue> values, string answers) {
	try {
		DBusValue answer = bus.call(NAME, PLACE, interfaceName, method, values, answers);
		Console.print(f"{method}: {answer.type}");
	} catch (DBusError error) {
		Console.print(f"{method}: {error.name} {error.message()}");
	} catch (IError error) {
		Console.print(f"{method}: {error.message()}");
	}
}

void main() {
	DBusConnection server = DBusConnection.session();
	Atomic<i64> volume = Atomic<i64>(50);
	server.serve(PLACE, [DBusInterface(NAME,
		methods = [
			DBusMethod("Echo", takes = everyType().type.slice(1, everyType().type.length - 1), gives = everyType().type.slice(1, everyType().type.length - 1), run = (given) => given),
			DBusMethod("Wrong", takes = "", gives = "s", run = (given) => DBusValue.row()),
			DBusMethod("Fail", takes = "", gives = "", run = (given) => { throw StateError("no disc"); }),
		],
		properties = [
			DBusProperty("Volume", "x", () => DBusValue.i64(volume.get()), (value) => { volume.set(value.asInteger() || 0); }),
			DBusProperty("Title", "s", () => DBusValue.text("So What")),
		],
		signals = [DBusSignal("Seeked", "x")],
	)]);
	server.requestName(NAME);
	DBusConnection client = DBusConnection.session();
	Console.print(f"{client.ownName.startsWith(":1.")} {client.ownName != server.ownName}");
	try { client.requestName(NAME); } catch (StateError error) { Console.print(error.message()); }

	DBusValue sent = everyType();
	Vector<DBusValue> values = [];
	for (i64 i = 0; i < sent.length; i += 1) { values.push(sent[i]); }
	DBusValue back = client.call(NAME, PLACE, NAME, "Echo", values, answers = sent.type.slice(1, sent.type.length - 1));
	Console.print(f"{back[0].asInteger() || 0} {back[1].asFlag() == true} {back[2].asInteger() || 0} {back[3].asInteger() || 0} {back[4].asInteger() || 0} {back[5].asInteger() || 0}");
	Console.print(f"{back[6].asInteger() == I64_MIN} {back[7].asInteger() == null} {back[8].asNumber() || 0.0} {back[9].asText() || ""} {back[10].asText() || ""} {back[11].asText() || ""}");
	Console.print(f"{back[12][0][0].asInteger() || 0} {back[13].length} {back[14].find("one")?.asInteger() || 0} {back[14][1][1].inside().length} {back[15].inside().asInteger() || 0}");

	tryCall(client, NAME, "Wrong", [], "s");
	tryCall(client, NAME, "Fail", [], "");
	tryCall(client, NAME, "Nothing", [], "");
	tryCall(client, NAME, "Fail", [DBusValue.u8(1)], "");
	tryCall(client, "org.freedesktop.DBus.Peer", "Ping", [], "");
	tryCall(client, "org.freedesktop.DBus.Properties", "Get", [DBusValue.text(NAME), DBusValue.text("Title")], "s");
	tryCall(client, "org.freedesktop.DBus.Properties", "Set", [DBusValue.text(NAME), DBusValue.text("Title"), DBusValue.variant(DBusValue.text("x"))], "");
	tryCall(client, "org.freedesktop.DBus.Properties", "Set", [DBusValue.text(NAME), DBusValue.text("Volume"), DBusValue.variant(DBusValue.text("x"))], "");
	tryCall(client, "org.freedesktop.DBus.Properties", "Set", [DBusValue.text(NAME), DBusValue.text("Volume"), DBusValue.variant(DBusValue.i64(80))], "");
	DBusValue all = client.call(NAME, PLACE, "org.freedesktop.DBus.Properties", "GetAll", [DBusValue.text(NAME)], answers = "a{sv}")[0];
	Console.print(f"{all.find("Volume")?.asInteger() || 0} {all.find("Title")?.asText() || ""} {all.length}");
	server.stopServing(PLACE);
	tryCall(client, NAME, "Fail", [], "");
}
""")
        done = subprocess.run([program], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), [
            "true true",
            "another program has the name 'org.example.Player' on the D-Bus",
            "255 true -32768 65535 -2147483648 4294967295",
            "true true -0.25 Björk ♫ /a/b_1 a{sv}(yv)",
            "1 0 1 2 3",
            "Wrong: org.freedesktop.DBus.Error.Failed 'Wrong' gave values of the types '()' and not '(s)'",
            "Fail: org.freedesktop.DBus.Error.Failed no disc",
            "Nothing: org.freedesktop.DBus.Error.UnknownMethod there is no method 'Nothing' of 'org.example.Player' at '/org/example/Player'",
            "Fail: org.freedesktop.DBus.Error.InvalidArgs 'Fail' takes values of the types '' and not 'y'",
            "Ping: ()",
            "Get: 'Get' of 'org.example.Player' answered with values of the types 'v' and not 's'",
            "Set: org.freedesktop.DBus.Error.PropertyReadOnly 'Title' can't be set",
            "Set: org.freedesktop.DBus.Error.InvalidArgs 'Volume' has the type 'x'",
            "Set: ()",
            "80 So What 2",
            "Fail: org.freedesktop.DBus.Error.UnknownMethod there is no method 'Fail' of 'org.example.Player' at '/org/example/Player'",
        ])

    def test_it_hears_the_signals_of_the_program_that_has_a_name_and_no_others(self):
        program = self.make("""
const string NAME = "org.example.Player";
const string PLACE = "/org/example/Player";

DBusConnection player() {
	DBusConnection made = DBusConnection.session();
	made.serve(PLACE, [DBusInterface(NAME, signals = [DBusSignal("Seeked", "sx"), DBusSignal("Odd", "s")])]);
	return made;
}

void seek(DBusConnection from, string track, i64 place) {
	from.emit(PLACE, NAME, "Seeked", [DBusValue.text(track), DBusValue.i64(place)]);
}

void until(Atomic<i64> count, i64 wanted) {
	i64 end = Clock.monotonicNanos() + 20000000000;
	while (count.get() < wanted && Clock.monotonicNanos() < end) { Clock.sleepMillis(2); }
	Console.print(f"{count.get()}");
}

void main() {
	DBusConnection client = DBusConnection.session();
	Atomic<i64> sum = Atomic<i64>(0);
	Atomic<i64> named = Atomic<i64>(0);
	Atomic<i64> failures = Atomic<i64>(0);
	// It listens before the program is there.
	i64 all = client.listen(NAME, PLACE, NAME, "Seeked", "sx", heard = (values) => { sum.add(values[1].asInteger() || 0); });
	client.listen(NAME, PLACE, NAME, "Seeked", "sx", heard = (values) => { named.add(values[1].asInteger() || 0); }, first = "it's one");
	client.listen(NAME, PLACE, NAME, "Odd", "x", heard = (values) => { sum.add(1000000); }, failed = (error) => { failures.add(1); });
	client.listen(NAME, PLACE, NAME, "Odd", "s", heard = (values) => { throw StateError("no"); }, failed = (error) => { failures.add(10); });
	DBusConnection? first = player();
	DBusConnection other = player();
	first?.requestName(NAME);
	seek(other, "it's one", 100000); // Another program sends the same signal.
	if (first != null) {
		seek(first, "it's one", 1);
		seek(first, "two", 20);
		first.emit(PLACE, NAME, "Odd", [DBusValue.text("a")]);
	}
	until(failures, 11);
	Console.print(f"{sum.get()} {named.get()}");
	first = null; // The program ends, and another one takes its place.
	bool isNamed = false;
	while (!isNamed) { // The bus notices the end of the first one a moment later.
		try { other.requestName(NAME); isNamed = true; } catch (StateError error) { Clock.sleepMillis(2); }
	}
	seek(other, "two", 300);
	until(sum, 321);
	client.stopListening(all);
	seek(other, "two", 4000);
	seek(other, "it's one", 7);
	until(named, 8);
	Console.print(f"{sum.get()} {failures.get()}");
	for sender in ["", "org", "org.7up", "org.a'b", "org..a"] {
		try { client.listen(sender, PLACE, NAME, "Seeked", "sx", heard = (values) => {}); Console.print(f"{sender} passes"); } catch (InvalidArgumentError error) {}
	}
	client.listen(other.ownName, PLACE, NAME, "Seeked", "sx", heard = (values) => { sum.add(50000); });
	seek(other, "two", 1);
	until(sum, 50321);
}
""")
        done = subprocess.run([program], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), ["11", "21 1", "321", "8", "321 11", "50321"])

    def test_other_programs_hear_its_signals_and_the_end_of_the_bus_is_noticed(self):
        program = self.make("""
void main() {
	DBusConnection bus = DBusConnection.session();
	Atomic<i64> volume = Atomic<i64>(50);
	bus.serve("/org/example/Player", [DBusInterface("org.example.Player",
		methods = [DBusMethod("Louder", takes = "x", gives = "x", run = (given) => {
			volume.add(given[0].asInteger() || 0);
			return DBusValue.row([DBusValue.i64(volume.get())]);
		})],
		properties = [DBusProperty("Volume", "x", () => DBusValue.i64(volume.get()))],
		signals = [DBusSignal("Seeked", "x")],
	)]);
	bus.requestName("org.example.Player");
	Console.print("ready");
	ConsoleOutput.flush();
	while (volume.get() < 71) { Clock.sleepMillis(5); } // Until the test calls "Louder" for the second time.
	bus.emit("/org/example/Player", "org.example.Player", "Seeked", [DBusValue.i64(-5)]);
	bus.tellChanged("/org/example/Player", "org.example.Player", ["Volume"]);
	try { bus.emit("/org/example/Player", "org.example.Player", "Seeked", []); } catch (InvalidArgumentError error) { Console.print(error.message()); }
	while (bus.isConnected) { Clock.sleepMillis(5); }
	try {
		bus.call("org.example.Player", "/", "org.example.Player", "Louder");
	} catch (IError error) {
		Console.print(error.message());
	}
}
""")
        running = subprocess.Popen([program], env=self.env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(running.wait, 20)
        self.addCleanup(running.kill)

        self.assertEqual(running.stdout.readline(), "ready\n")

        def send(*words: str) -> str:
            done = subprocess.run(["dbus-send", f"--bus={self.address}", "--print-reply=literal", "--dest=org.example.Player", *words],
                                  capture_output=True, text=True, timeout=20)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            return " ".join(done.stdout.split())

        self.assertEqual(send("/org/example/Player", "org.example.Player.Louder", "int64:20"), "int64 70")
        shown = send("/org/example/Player", "org.freedesktop.DBus.Introspectable.Introspect")
        for part in ('<method name="Louder"> <arg type="x" direction="in"/> <arg type="x" direction="out"/> </method>',
                     '<property name="Volume" type="x" access="read"/>', '<signal name="Seeked"> <arg type="x"/> </signal>',
                     '<interface name="org.freedesktop.DBus.Properties">'):
            self.assertIn(part, shown)
        self.assertIn('<node> <node name="org"/> </node>', send("/", "org.freedesktop.DBus.Introspectable.Introspect"))

        heard = subprocess.Popen(["dbus-monitor", "--address", self.address, "interface='org.example.Player'",
                                  "interface='org.freedesktop.DBus.Properties'"], stdout=subprocess.PIPE, text=True)
        self.addCleanup(heard.stdout.close)
        self.addCleanup(heard.wait, 20)
        self.addCleanup(heard.kill)
        # The monitor says first that it has a name, and then that it lost it because it only listens.
        while "NameLost" not in heard.stdout.readline():
            pass
        self.assertEqual(send("/org/example/Player", "org.example.Player.Louder", "int64:1"), "int64 71")
        lines: list[str] = []
        while not lines or lines[-1] != "array [ ]":
            line = " ".join(heard.stdout.readline().split())
            if line == "]" and lines[-1] == "array [":
                lines[-1:] = ["array [ ]"]
            else:
                lines.append(line)
        said = " ".join(lines)
        self.assertIn("path=/org/example/Player; interface=org.example.Player; member=Seeked int64 -5", said)
        self.assertIn('member=PropertiesChanged string "org.example.Player" array [ dict entry( string "Volume" variant int64 71 ) ] array [ ]', said)
        self.bus.kill()
        out, _ = running.communicate(timeout=60)
        self.assertEqual(out.splitlines(), ["'Seeked' has values of the types '(x)' and not '()'", "the connection to D-Bus has ended"])
        self.assertEqual(running.returncode, 0)


if __name__ == "__main__":
    unittest.main()
