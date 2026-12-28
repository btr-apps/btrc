"""tools/btrc-editor, the language server: a session as an editor has one, with a real engine behind it."""

import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import zipfile
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import textmate  # noqa: E402
from btrc import jobs  # noqa: E402
from btrc.build import LANGUAGE, build  # noqa: E402
from btrc.lexer import CHARACTER, NAME, NUMBER, STRING, lex  # noqa: E402
from btrc.tools import tool  # noqa: E402
from manifests import manifest  # noqa: E402
from patience import next_message  # noqa: E402

TRACK = """//! Track: a drum track.

/// A drum track.
public class Track {
	public Vector<i64> beats = [1, 2, 3];

	/// The sum of all beats, counted from `from`.
	public i64 sum(i64 from) {
		i64 total = 0;
		for (i64 at = from; at < self.beats.length; at += 1) {
			total += self.beats[at];
		}
		return total;
	}
}
"""
MAIN = """//! Main: plays.

import Drums.Track;

void main() {
	Track first = Track();
	string sign = "𝄞é"; i64 sum = first.sum(1);
	Console.print(f"{sign} {sum}");
}
"""
KIT = """//! Kit: what real files have beside plain classes.

/// How loud something is.
public class Meter {
	/// The highest level of all meters.
	public static i64 most = 9;

	/// The level now.
	public i64 level { get; set; } = 0;

	/// Whether it's as loud as any meter has been.
	public bool isLoudest { get => self.level == Meter.most; }

	/// How far two are apart.
	public Meter operator -(Meter other) {
		return self.at(self.level - other.level);
	}

	/// The other way round.
	public Meter operator -() {
		return self.at(-self.level);
	}

	Meter at(i64 level) {
		Meter made = Meter();
		made.level = level;
		return made;
	}
}

/// Two of a kind.
public class Pair<T> {
	public T left;
	public T right;

	public Pair(T left, T right) {
		self.left = left;
		self.right = right;
	}

	/// One of the two.
	public T side(bool isLeft) {
		return isLeft ? self.left : self.right;
	}
}

/// How something is played.
public enum Stroke {
	/// Hardly touched.
	Soft,
	Hard
}
"""
PLAY = """//! Play: uses all of a kit.

import Drums.Kit;

public class Cymbal extends Meter {}

public bool play(Vector<Meter> others) {
	Pair<Meter> pair = Pair<Meter>(Meter(), others[0]);
	pair.side(true).level = Meter.most - 4;
	Stroke stroke = pair.left.isLoudest ? Stroke.Hard : Stroke.Soft;
	Meter apart = pair.left - -pair.right;
	Console.print(f"{apart.level} {Meter.most}");
	return stroke == Stroke.Soft;
}
"""
WINDOWS = "public i64 far(i64 x) {\n\treturn x;\n}\n"
PLATFORM = '\n[[platform.modules]]\nmodule = "Drums.Far"\nos = ["windows"]\nfile = "FarWindows.btrc"\n'
TESTS = """import Drums.Track;
import Library.Testing.{Expect, Test};

class Node { public Node? next = null; }

/// What a track does.
class TrackTest {
	@test void addsAll() {
		Expect.equal(Track().sum(0), 6);
	}

	@test void isWrong() {
		Expect.equal(Track().sum(0), 7);
	}

	@test void leavesARing() {
		Node node = Node();
		node.next = node;
	}

	@test void printsMore() {
		Test.prints(["6"]);
		Console.print(Track().sum(0));
		Console.print("and more");
	}

	@test void isElsewhere() {
		Test.needs(TestNeed.OTHER);
	}

	@test(timeoutMs = 100) void hangs() {
		while (Track().sum(0) == 6) {}
	}
}
"""
BEAT = """/// How many beats there are.
///
/// ```btrc
/// void main() { i64 two = 1 + 1; Console.print(f"{two}"); } // => 2
/// ```
public i64 count() {
	return 2;
}

/// ```btrc
/// void main() { i64 two = 1 + 1; Console.print(f"{two}"); } // => 3
/// ```
public i64 other() {
	return 2;
}
"""
RUNNER = """import Drums.Beat;
import Library.Core.Time.Clock;
import Library.Testing.TestProgram;

i32 main(Vector<string> args) {
	if (args.length > 1) {
		return TestProgram.run(@tests(), args);
	}
	i64 last = 0;
	while (count() > 0) {
		if (count() != last) {
			last = count();
			Console.print(f"beat {last}");
		}
		Clock.sleepMillis(5);
	}
	return 0;
}
"""


class Editor:
    """The editor's side: sends requests, and keeps what the server says without being asked."""

    def __init__(self, server: str, environment: dict[str, str]):
        self.environment = environment
        self.process = subprocess.Popen([server], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment)
        self.messages: queue.Queue = queue.Queue()
        self.errors: dict[str, list] = {}  # what each file shows now
        self.versions: dict[str, int] = {}  # and the number of the text that has these errors
        self.requests: list[dict] = []
        self.asked = 0
        threading.Thread(target=self.read, daemon=True).start()

    def read(self) -> None:
        while line := self.process.stdout.readline():
            size = int(line.split(b":")[1])
            self.process.stdout.readline()
            self.messages.put((time.monotonic(), json.loads(self.process.stdout.read(size))))

    def send(self, method: str, params: dict | None = None, **more) -> None:
        body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, **more}).encode()
        self.process.stdin.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        self.process.stdin.flush()

    def next(self) -> tuple[float, dict]:
        at, message = next_message(self.messages, self.environment)
        if message.get("method") == "textDocument/publishDiagnostics":
            self.errors[message["params"]["uri"]] = message["params"]["diagnostics"]
            self.versions[message["params"]["uri"]] = message["params"].get("version")
        elif "method" in message:
            self.requests.append(message)
        return at, message

    def ask(self, method: str, params: dict | None = None) -> dict:
        self.asked += 1
        self.send(method, params, id=self.asked)
        while (message := self.next()[1]).get("id") != self.asked or "method" in message:
            pass
        return message

    def answer(self, method: str, params: dict | None = None):
        message = self.ask(method, params)
        assert "error" not in message, message["error"]
        return message["result"]

    def shown(self, uri: str, wanted) -> tuple[float, list]:
        """Waits until a file shows errors that `wanted` agrees to, and says when that was."""
        at = time.monotonic()
        while uri not in self.errors or not wanted(self.errors[uri]):
            at, _ = self.next()
        return at, self.errors[uri]


def place(line: int, character: int) -> dict:
    return {"line": line, "character": character}


class EditorServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = tempfile.TemporaryDirectory()
        cls.addClassCleanup(home.cleanup)
        store = os.environ.get("BTRC_EDITOR_STORE") or home.name
        made = build(ROOT / "tools" / "btrc-editor", store)
        assert made.diagnostics == [], made.diagnostics
        cls.program, cls.store = made.executable, store
        cls.environment = {**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python"), "BTRC_ENGINE": json.dumps(
            [sys.executable, "-B", "-m", "btrc.cli", "--store", store])}

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        home = Path(self.home.name).resolve()
        self.package = home / "Drum kit"
        self.package.mkdir()
        (self.package / "btrc.toml").write_text(manifest("Drums", "Library.Core") + PLATFORM)
        for name, text in (("Track", TRACK), ("Main", MAIN), ("Kit", KIT), ("Play", PLAY), ("FarWindows", WINDOWS)):
            (self.package / f"{name}.btrc").write_text(text)
        self.editor = Editor(self.program, self.environment)
        self.addCleanup(self.editor.process.stdout.close)
        self.addCleanup(self.editor.process.stdin.close)
        self.addCleanup(self.editor.process.wait)
        self.addCleanup(self.editor.process.kill)

    def uri(self, name: str) -> str:
        return (self.package / f"{name}.btrc").as_uri()

    def open(self, name: str, text: str) -> None:
        self.editor.send("textDocument/didOpen", {"textDocument": {
            "uri": self.uri(name), "languageId": "btrc", "version": 1, "text": text}})

    def change(self, name: str, line: int, start: int, end: int, text: str) -> None:
        self.editor.send("textDocument/didChange", {
            "textDocument": {"uri": self.uri(name), "version": 2},
            "contentChanges": [{"range": {"start": place(line, start), "end": place(line, end)}, "text": text}]})

    def at(self, name: str, line: int, character: int) -> dict:
        return {"textDocument": {"uri": self.uri(name)}, "position": place(line, character)}

    def test_session(self):
        editor = self.editor
        started = editor.answer("initialize", {"capabilities": {"workspace": {"didChangeWatchedFiles": {
            "dynamicRegistration": True}}}})
        self.assertEqual(started["capabilities"]["positionEncoding"], "utf-16")
        editor.send("initialized", {})
        self.open("Main", MAIN)
        editor.shown(self.uri("Main"), lambda errors: errors == [])
        self.assertEqual([each["method"] for each in editor.requests], ["client/registerCapability"])
        editor.send("ignored", id=editor.requests[0]["id"])  # an editor answers with a result, which wants nothing back

        # Behind a sign that is two units long in UTF-16.
        hover = editor.answer("textDocument/hover", self.at("Main", 6, 38))
        self.assertIn("i64 Track.sum(i64 from)", hover["contents"]["value"])
        self.assertIn("The sum of all beats", hover["contents"]["value"])
        self.assertEqual(hover["range"], {"start": place(6, 38), "end": place(6, 41)})
        found = editor.answer("textDocument/definition", self.at("Main", 6, 38))
        self.assertEqual((found["uri"], found["range"]), (self.uri("Track"), {"start": place(7, 12), "end": place(7, 15)}))
        items = editor.answer("textDocument/completion", self.at("Main", 6, 38))
        self.assertEqual([(each["label"], each["kind"], each["detail"]) for each in items],
                         [("beats", 5, "Vector<i64>"), ("sum", 3, "i64 sum(i64 from)")])
        self.assertEqual(sorted(items, key=lambda each: each["sortText"]), items)
        self.assertIsNone(editor.answer("textDocument/hover", self.at("Main", 1, 0)))
        self.assertIn("The sum of all beats", editor.answer("completionItem/resolve", items[1])["documentation"]["value"])
        self.assertEqual(editor.answer("completionItem/resolve", {"label": "x"}), {"label": "x"})
        called = editor.answer("textDocument/signatureHelp", self.at("Main", 6, 42))
        self.assertEqual(called, {"signatures": [{"label": "i64 sum(i64 from)", "parameters": [{"label": "i64 from"}]}],
                                  "activeSignature": 0, "activeParameter": 0})
        self.assertIsNone(editor.answer("textDocument/signatureHelp", self.at("Main", 5, 3)))

        # All places of a name, another name for it in all files at once, and a color for each name of a line.
        asked = {**self.at("Main", 6, 38), "context": {"includeDeclaration": True}}
        here = {"uri": self.uri("Main"), "range": {"start": place(6, 38), "end": place(6, 41)}}
        there = {"uri": self.uri("Track"), "range": {"start": place(7, 12), "end": place(7, 15)}}
        self.assertEqual(editor.answer("textDocument/references", asked), [here, there])
        asked["context"]["includeDeclaration"] = False
        self.assertEqual(editor.answer("textDocument/references", asked), [here])
        self.assertIsNone(editor.answer("textDocument/prepareRename", self.at("Track", 7, 13)))  # it isn't open
        self.assertEqual(editor.answer("textDocument/prepareRename", self.at("Main", 6, 39)),
                         {"placeholder": "sum", "range": here["range"]})
        changes = editor.answer("textDocument/rename", {**self.at("Main", 6, 38), "newName": "added"})["changes"]
        self.assertEqual(changes, {each["uri"]: [{"range": each["range"], "newText": "added"}] for each in (here, there)})
        refused = editor.ask("textDocument/rename", {**self.at("Main", 6, 28), "newName": "sign"})["error"]
        self.assertEqual(refused["code"], -32803)
        self.assertIn("Main.btrc:7:", refused["message"])
        text = editor.ask("textDocument/prepareRename", self.at("Main", 6, 3))["error"]
        self.assertIn("isn't yours to change", text["message"])
        colors = editor.answer("textDocument/semanticTokens/range", {
            "textDocument": {"uri": self.uri("Main")}, "range": {"start": place(6, 0), "end": place(6, 44)}})["data"]
        self.assertEqual([colors[at:at + 5] for at in range(0, len(colors), 5)], [
            [6, 1, 6, 4, 0], [0, 7, 4, 0, 0], [0, 18, 3, 0, 0], [0, 6, 5, 0, 0], [0, 6, 3, 2, 0]])

        # An error on the line being typed waits for a pause. The one that it makes in a file that isn't open shows too.
        self.change("Main", 6, 42, 43, "\"a\"")
        changed = time.monotonic()
        at, errors = editor.shown(self.uri("Main"), bool)
        self.assertGreaterEqual(at - changed, 0.35)
        self.assertEqual(editor.versions[self.uri("Main")], 2)
        self.assertEqual([(each["range"]["start"], each["severity"]) for each in errors], [(place(6, 42), 1)])
        self.change("Main", 6, 42, 45, "1")
        editor.shown(self.uri("Main"), lambda errors: errors == [])
        self.open("Track", TRACK)
        self.change("Track", 7, 16, 19, "string")
        editor.shown(self.uri("Main"), bool)
        self.change("Track", 7, 16, 22, "i64")
        editor.shown(self.uri("Main"), lambda errors: errors == [])

        # Only what differs is replaced. A text with a syntax error stays as it is.
        self.change("Track", 8, 2, 2, "  ")
        edits = editor.answer("textDocument/formatting", self.at("Track", 0, 0))
        self.assertEqual(edits, [{"range": {"start": place(8, 2), "end": place(8, 4)}, "newText": ""}])
        # A new text doesn't wait for the check of an older one, and only the last one's errors stay.
        for _ in range(20):
            self.change("Track", 8, 2, 4, "(")
            self.change("Track", 8, 2, 3, "  ")
        editor.shown(self.uri("Track"), lambda errors: errors == [])
        self.change("Track", 8, 2, 4, "(")
        self.assertIsNone(editor.answer("textDocument/formatting", self.at("Track", 0, 0)))
        editor.send("textDocument/didClose", {"textDocument": {"uri": self.uri("Track")}})

        # A file that comes on the disk, and one that is for another system, which has an engine of its own.
        (self.package / "New.btrc").write_text("i64 made() {\n\treturn \"a\";\n}\n")
        editor.send("workspace/didChangeWatchedFiles", {"changes": [{"uri": self.uri("New"), "type": 1}]})
        self.assertEqual([each["range"]["start"]["line"] for each in editor.shown(self.uri("New"), bool)[1]], [1])
        self.open("FarWindows", WINDOWS)
        hover = editor.answer("textDocument/hover", self.at("FarWindows", 1, 8))
        self.assertIn("i64 x", hover["contents"]["value"])

        self.assertEqual(editor.ask("textDocument/none", {})["error"]["code"], -32601)
        self.assertEqual(editor.answer("shutdown"), None)
        self.assertEqual(editor.ask("textDocument/hover", self.at("Main", 6, 38))["error"]["code"], -32600)
        editor.send("exit")
        self.assertEqual(editor.process.wait(20), 0)

    def test_names_of_each_kind(self):
        """What real files have beside plain classes and functions answers like those, also with a new name."""
        editor, texts = self.editor, {"Kit": KIT, "Play": PLAY}
        editor.answer("initialize", {"capabilities": {}})
        editor.send("initialized", {})
        for name, text in texts.items():
            self.open(name, text)
            editor.shown(self.uri(name), lambda errors: errors == [])

        def at(name: str, before: str, word: str = "") -> dict:
            """The place of a word in the first text like `before`, or the place after that."""
            offset = texts[name].index(before) + (before.index(word) if word else len(before))
            return self.at(name, texts[name].count("\n", 0, offset), offset - texts[name].rfind("\n", 0, offset) - 1)

        for before, word, detail, declared in (
                ("Meter.most", "most", "i64 Meter.most", "static i64 most"),
                ("(true).level", "level", "i64 Meter.level", "i64 level"),
                ("apart.level", "level", "i64 Meter.level", "i64 level"),
                ("left.isLoudest", "isLoudest", "bool Meter.isLoudest", "bool isLoudest"),
                ("pair.side", "side", "T Pair.side(bool isLeft)", "T side"),
                ("pair.left", "left", "Meter Pair.left", "T left"),
                ("Stroke.Soft", "Soft", "Stroke Stroke.Soft", "\tSoft"),
                ("Vector<Meter>", "Meter", "Meter", "class Meter"),
                ("extends Meter", "Meter", "Meter", "class Meter"),
                ("left - -", " - ", "Meter Meter.operator -(Meter other)", "operator -(Meter"),
                ("- -pair", "-pair", "Meter Meter.operator -()", "operator -()")):
            place = at("Play", before, word)
            place["position"]["character"] += word == " - "
            shown = editor.answer("textDocument/hover", place)
            self.assertIn(detail, shown["contents"]["value"], before)
            found = editor.answer("textDocument/definition", place)
            last = declared.split()[-1].lstrip("\t") if word[0].isalpha() else "operator"
            self.assertEqual((found["uri"], found["range"]["start"]), (
                self.uri("Kit"), at("Kit", declared, last)["position"]), before)
        for declared, word, detail in (("i64 level {", "level", "i64 Meter.level"), ("T side(", "side", "T Pair.side(bool isLeft)")):
            self.assertIn(detail, editor.answer("textDocument/hover", at("Kit", declared, word))["contents"]["value"])

        for before, labels in (("(true).", ["at", "isLoudest", "level"]), ("Meter.", ["most"]), ("? Stroke.", ["Hard", "Soft"]),
                               ("pair.", ["left", "right", "side"]), ("Console.", ["print", "printError"])):
            items = editor.answer("textDocument/completion", at("Play", before))
            self.assertEqual(sorted(each["label"] for each in items), labels, before)

        for place, name, pattern in (
                (at("Play", "Meter.most", "most"), "highest", "most"), (at("Kit", "i64 most", "most"), "highest", "most"),
                (at("Play", "apart.level", "level"), "loudness", r"(?<=\.)level|level(?= \{)"),
                (at("Kit", "i64 level {", "level"), "loudness", r"(?<=\.)level|level(?= \{)"),
                (at("Play", "left.isLoudest", "isLoudest"), "isTop", "isLoudest"),
                (at("Play", "Stroke.Soft", "Soft"), "Gentle", "Soft"), (at("Play", "pair.side", "side"), "part", "side"),
                (at("Kit", "class Meter", "Meter"), "Gauge", "Meter"), (at("Play", "Pair<", "Pair"), "Couple", "Pair")):
            made = editor.answer("textDocument/rename", {**place, "newName": name})["changes"]
            for file, text in texts.items():
                lines = text.split("\n")
                for each in sorted(made[self.uri(file)], key=lambda each: [*each["range"]["start"].values()], reverse=True):
                    start, end = each["range"]["start"], each["range"]["end"]
                    row = lines[start["line"]]
                    lines[start["line"]] = row[:start["character"]] + each["newText"] + row[end["character"]:]
                self.assertEqual("\n".join(lines), re.sub(rf"\b(?:{pattern})\b", name, text), (name, file))
        refused = editor.ask("textDocument/rename", {**at("Play", "left.isLoudest", "isLoudest"), "newName": "most"})["error"]
        self.assertIn("Kit.btrc:12: 'Meter.most' is already declared", refused["message"])

    def test_a_long_rename_shows_how_far_it_is(self):
        """And whoever sees that can stop it there. Then the engine works on it no longer: it answers the next question."""
        text = "//! Many: names one thing in many places.\n\npublic i64 one() {\n\treturn 1;\n}\n" + "".join(
            f"\npublic i64 more{n}() {{\n\treturn one() + {n};\n}}\n" for n in range(600))
        (self.package / "Many.btrc").write_text(text)
        editor, rename = self.editor, {**self.at("Many", 2, 12), "newName": "first"}
        editor.answer("initialize", {"capabilities": {"window": {"workDoneProgress": True}}})
        editor.send("initialized", {})
        self.open("Many", text)
        editor.shown(self.uri("Many"), lambda errors: errors == [])

        def shown() -> list[dict]:
            return [each["params"] for each in editor.requests if each["method"] == "$/progress"]

        editor.send("$/setTrace", {"value": "messages"})
        editor.send("textDocument/rename", rename, id="long")
        while not shown():
            self.assertNotEqual(editor.next()[1].get("id"), "long")
        first = shown()[0]
        self.assertEqual((first["value"]["title"], first["value"]["cancellable"]), ("Renames to first", True))
        self.assertRegex(first["value"]["message"], r"^(reads file|checks declaration) \d+ of \d+")
        editor.send("window/workDoneProgress/cancel", {"token": first["token"]})
        while (message := editor.next()[1]).get("id") != "long":
            pass
        self.assertEqual(message["error"]["message"], "cancelled")
        self.assertIn("i64 one()", editor.answer("textDocument/hover", self.at("Many", 2, 12))["contents"]["value"])
        self.assertEqual({each["value"]["message"] for each in shown() if each["value"]["kind"] == "end"}, {"stopped"})
        while not any(each["method"] == "$/logTrace" and "Stop" in each["params"]["message"] for each in editor.requests):
            editor.next()  # the engine has ended the long question
        editor.requests.clear()
        made = editor.answer("textDocument/rename", rename)["changes"][self.uri("Many")]
        self.assertEqual(len(made), text.count("one()"))
        said = [each["value"] for each in shown()]
        self.assertEqual((said[0]["kind"], said[-1]["kind"], said[-1]["message"]), ("begin", "end", "done"))

    def test_tests_and_a_program_that_runs(self):
        """A mark at each test and sample, which runs it, and a program that gets each edit while it runs."""
        elsewhere = "Linux" if sys.platform == "darwin" else "MacOS"
        tests = TESTS.replace("OTHER", elsewhere)
        for name, text in (("TrackTest", tests), ("Beat", BEAT), ("Main", RUNNER)):
            (self.package / f"{name}.btrc").write_text(text)
        (self.package / "btrc.toml").write_text(manifest("Drums", "Library.Core", "Library.Testing"))
        editor = self.editor
        editor.answer("initialize", {"capabilities": {"window": {"workDoneProgress": True}, "workspace": {
            "codeLens": {"refreshSupport": True}}}})
        editor.send("initialized", {})
        self.open("TrackTest", tests)

        def marks(name: str) -> dict:
            found = editor.answer("textDocument/codeLens", {"textDocument": {"uri": self.uri(name)}})
            return {(each["range"]["start"]["line"], each["command"]["arguments"][0]["name"]): each["command"]
                    for each in found}

        def run(name: str, at: tuple) -> dict:
            command = marks(name)[at]
            return editor.answer("workspace/executeCommand", {key: command[key] for key in ("command", "arguments")})

        found = marks("TrackTest")
        good, wrong, ring, more, other, endless = found
        self.assertEqual([*found], [(line, f"TrackTest.TrackTest.{name}") for line, name in (
            (7, "addsAll"), (11, "isWrong"), (15, "leavesARing"), (20, "printsMore"), (26, "isElsewhere"), (30, "hangs"))])
        self.assertEqual([each["title"] for each in found.values()], ["Run"] * 6)
        ended = run("TrackTest", good)
        self.assertEqual((ended["passed"], ended["line"]), (True, 0), ended)
        said = [each["params"]["value"] for each in editor.requests if each["method"] == "$/progress"]
        self.assertEqual([each["message"] for each in said], ["builds Drum kit", "runs", "passed"])
        self.assertEqual(said[0]["title"], "TrackTest.TrackTest.addsAll")
        self.assertEqual([each["title"] for each in marks("TrackTest").values()], ["\u2713 Run again"] + ["Run"] * 5)
        ended = run("TrackTest", ring)  # which passes, and what is wrong is only in the program's errors
        self.assertEqual((ended["passed"], ended["line"]), (False, 17), ended)
        self.assertIn("btrc: these objects are never freed", ended["output"])
        ended = run("TrackTest", more)
        self.assertEqual((ended["passed"], ended["line"]), (False, 0), ended)
        self.assertIn('it prints 2 lines, not 1: "and more" is too much', ended["output"])
        ended = run("TrackTest", endless)
        self.assertEqual((ended["passed"], ended["line"]), (False, 0), ended)
        self.assertIn("it didn't end in 100ms", ended["output"])
        ended = run("TrackTest", other)
        self.assertEqual((ended["passed"], ended["needs"]), (False, elsewhere), ended)
        self.assertEqual([each["params"]["value"]["message"] for each in editor.requests if each["method"] == "$/progress"][-1],
                         f"didn't run: it needs {elsewhere}")
        ended = run("TrackTest", wrong)
        self.assertEqual((ended["passed"], ended["line"]), (False, 13), ended)
        self.assertIn("expected 7, got 6", ended["output"])
        self.assertEqual([each["title"][0] for each in marks("TrackTest").values()], ["\u2713", "\u2717", "\u2717", "\u2717", "R", "\u2717"])
        errors = editor.shown(self.uri("TrackTest"), lambda errors: len(errors) == 4)[1]
        shown = {each["range"]["start"]["line"]: each["message"] for each in errors}
        self.assertEqual([*sorted(shown)], [12, 16, 20, 30])
        self.assertIn("expected 7, got 6", shown[12])
        self.assertIn("never freed", shown[16])
        self.assertIn("workspace/codeLens/refresh", [each["method"] for each in editor.requests])
        self.change("TrackTest", 0, 0, 0, "\n")  # what failed moves with its line, and goes when that changes
        editor.shown(self.uri("TrackTest"), lambda errors: {each["range"]["start"]["line"] for each in errors} == {13, 17, 21, 31})
        for line in (13, 17, 21, 31):
            self.change("TrackTest", line, 1, 1, " ")
        editor.shown(self.uri("TrackTest"), lambda errors: errors == [])
        self.assertEqual({each["title"] for each in marks("TrackTest").values()}, {"Run"})

        self.open("Beat", BEAT)
        tool(self.store, "btrc-docs")  # a checkout builds it when something first needs it, which can take minutes
        found = marks("Beat")
        self.assertEqual([*found], [(3, ""), (10, "")])
        self.assertEqual(run("Beat", (3, "")), {"passed": True, "output": "", "line": 0, "millis": unittest.mock.ANY, "needs": ""})
        self.assertIn("but it printed\n2", run("Beat", (10, ""))["output"])

        def happens(*wanted: str) -> list[str]:
            """What the program says and the server says of it, until all that is wanted has come."""
            said = []
            while not all(any(each in line for line in said) for each in wanted):
                try:
                    message = editor.next()[1]
                except AssertionError as error:
                    raise AssertionError(f"{error}: {wanted} instead of {said}") from None
                if message.get("method") == "$/progress":
                    said.append(message["params"]["value"].get("message", ""))
                elif message.get("method") == "window/logMessage":
                    said.append(message["params"]["message"])
            return said

        path = self.package / "Beat.btrc"
        editor.send("workspace/executeCommand", {"command": "btrc.live", "arguments": [self.uri("Main")]}, id="live")
        happens("builds", "runs", "beat 2")
        for old, new, *said in (("return 2", "return 3", "Reloaded count", "beat 3"),
                                ("return 3", "return true", "Not reloaded: an error"),
                                ("return true", "return 4", "Reloaded count", "beat 4"),
                                ("count() {", "count(i64 more = 1) {", "Restarted: count has changed", "runs", "beat 4")):
            path.write_text(path.read_text().replace(old, new, 1))
            editor.send("textDocument/didSave", {"textDocument": {"uri": self.uri("Beat")}})
            happens(*said)
        editor.send("workspace/executeCommand", {"command": "btrc.stopLive"}, id="stop")
        happens("stopped")

    def test_mistakes_in_the_manifest(self):
        """Each shows at its line in the manifest, and is gone when the manifest is right."""
        path = self.package / "btrc.toml"
        right = path.read_text()
        path.write_text(f"{right}\n[broken\n")
        self.editor.answer("initialize", {"capabilities": {}})
        self.open("Main", MAIN)
        for text, line, said in ((None, len(right.splitlines()) + 1, "Expected ']'"),
                                 (right.replace("Library.Core", "Library.Cor"), 2, "no package 'Library.Cor' comes with btrc")):
            if text:
                path.write_text(text)
                self.editor.send("workspace/didChangeWatchedFiles", {"changes": [{"uri": path.as_uri(), "type": 2}]})
            _, [error] = self.editor.shown(path.as_uri(), lambda errors: errors and said in errors[0]["message"])
            self.assertEqual(error["range"]["start"]["line"], line)
        path.write_text(right)
        self.editor.send("workspace/didChangeWatchedFiles", {"changes": [{"uri": path.as_uri(), "type": 2}]})
        self.editor.shown(path.as_uri(), lambda errors: errors == [])
        self.editor.shown(self.uri("Main"), lambda errors: errors == [])
        self.assertIn("Track.sum", self.editor.answer("textDocument/hover", self.at("Main", 6, 38))["contents"]["value"])

    def test_extension(self):
        """Its files are written here, and the grammar colors each token as what the language has it."""
        folder = Path(self.home.name, "extension")
        folder.mkdir()
        command = [self.program, "extension", folder]
        ran = subprocess.run(command, env=self.environment, capture_output=True, text=True, timeout=120)
        self.assertIn("extension.js", ran.stderr)  # this program isn't made here
        files = {"extension.js": b"// nothing", "icon.png": bytes(range(256))}
        for name, data in {**files, ".hidden": b"no"}.items():
            (folder / name).write_bytes(data)
        ran = subprocess.run(command, env=self.environment, capture_output=True, text=True, timeout=120)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        about, grammar, rules = (json.loads((folder / f"{name}.json").read_text())
                                 for name in ("package", "grammar", "language"))
        self.assertEqual(ran.stdout, f"{folder}/btrc-{about['version']}.vsix\n")
        with zipfile.ZipFile(ran.stdout.strip()) as archive:
            self.assertIsNone(archive.testzip())
            self.assertCountEqual(archive.namelist(), [
                "[Content_Types].xml", "extension.vsixmanifest", *(f"extension/{name}" for name in (
                    *files, "package.json", "grammar.json", "language.json"))])
            self.assertEqual(archive.read("extension/icon.png"), files["icon.png"])
            manifest_xml = ElementTree.fromstring(archive.read("extension.vsixmanifest"))
            identity = manifest_xml.find("*/{*}Identity")
            categories = manifest_xml.findtext("*/{*}Categories")
            ElementTree.fromstring(archive.read("[Content_Types].xml"))
        self.assertEqual([identity.get(name) for name in ("Id", "Version", "Publisher")],
                         [about[name] for name in ("name", "version", "publisher")])
        self.assertEqual(categories, ",".join(about["categories"]))
        self.assertIn({"command": "btrc.restart", "title": "Restart the Language Server", "category": "btrc"},
                      about["contributes"]["commands"])
        untrusted = about["capabilities"]["untrustedWorkspaces"]
        self.assertEqual((untrusted["supported"], untrusted["restrictedConfigurations"]), ("limited", ["btrc.path"]))
        self.assertEqual(about["contributes"]["configuration"]["properties"]["btrc.path"]["scope"], "machine-overridable")
        launch_props = about["contributes"]["debuggers"][0]["configurationAttributes"]["launch"]["properties"]
        self.assertEqual((launch_props["env"]["type"], launch_props["env"]["additionalProperties"], launch_props["env"]["default"]),
                         ("object", {"type": "string"}, {}))
        for name in ("main", "icon"):
            self.assertIn(Path(about[name]).name, files)

        language = jobs.language({"language": LANGUAGE, "identity": "extension"})
        words = {word: textmate.colors(grammar, f"{word}(")[0] for word in (*language.keywords, *language.types)}
        for word, color in words.items():
            self.assertRegex(color, "^(keyword|storage|constant|entity|variable)", word)
            if word in language.types:
                self.assertEqual(color, "storage.type.builtin.btrc", word)
        self.assertEqual({word for word, color in words.items() if color.startswith("entity")},
                         {"Console", "Function"} | {word for word in words if word.startswith("print")} | {"main"})
        wanted = {NUMBER: "constant.numeric.btrc", CHARACTER: "string.quoted.single.btrc", STRING: "string"}
        for path in sorted((ROOT / "tests" / "corpus").glob("*/*.btrc")):
            source = path.read_text()
            colors, tokens = textmate.colors(grammar, source), lex(source, language.symbols)
            for kind, start, end, word in zip(tokens.kinds, tokens.starts, tokens.ends, tokens.words):
                color, at = colors.get(start, ""), f"{path.name}:{source.count(chr(10), 0, start) + 1}: {word}"
                if kind in wanted:
                    self.assertTrue(color.startswith(wanted[kind]), (at, color))
                elif kind == NAME and source[start:end] == word and word in words:
                    self.assertEqual(color, words[word], at)
            for comment in re.finditer(r"^\s*(//.*)$", source, re.MULTILINE):
                self.assertTrue(colors[comment.start(1)].startswith("comment"), (path.name, comment[1]))
        self.assertEqual(rules["comments"], {"lineComment": "//"})
        self.assertEqual({*map(tuple, rules["brackets"])}, {("(", ")"), ("[", "]"), ("{", "}")})


if __name__ == "__main__":
    unittest.main()
