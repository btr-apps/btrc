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
import zipfile
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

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
WINDOWS = "public i64 far(i64 x) {\n\treturn x;\n}\n"
PLATFORM = '\n[[platform.modules]]\nmodule = "Drums.Far"\nos = ["windows"]\nfile = "FarWindows.btrc"\n'


class Editor:
    """The editor's side: sends requests, and keeps what the server says without being asked."""

    def __init__(self, server: str, environment: dict[str, str]):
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

    def next(self, timeout: float = 120) -> tuple[float, dict]:
        at, message = self.messages.get(timeout=timeout)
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
        cls.program = made.executable
        cls.environment = {**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python"), "BTRC_ENGINE": json.dumps(
            [sys.executable, "-B", "-m", "btrc.cli", "--store", store])}

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        home = Path(self.home.name).resolve()
        self.package = home / "Drum kit"
        self.package.mkdir()
        (self.package / "btrc.toml").write_text(manifest("Drums", "Library.Core") + PLATFORM)
        for name, text in (("Track", TRACK), ("Main", MAIN), ("FarWindows", WINDOWS)):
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

    def test_extension(self):
        folder = Path(self.home.name, "extension")
        folder.mkdir()
        about = {"name": "btrc", "displayName": "btrc", "description": "Colors", "version": "1.2.3", "publisher": "nobody",
                 "icon": "icon.png", "engines": {"vscode": "^1.0.0"}}
        (folder / "package.json").write_text(json.dumps(about))
        (folder / "icon.png").write_bytes(bytes(range(256)))
        (folder / ".hidden").write_text("no")
        (folder / "grammar.json").write_text(json.dumps({"scopeName": "source.btrc", "repository": {
            "texts": {"match": "é"}, "keywords": {"name": "a", "match": ""}, "types": {"name": "b", "match": ""}}}))
        ran = subprocess.run([self.program, "extension", folder], env=self.environment, capture_output=True, text=True, timeout=120)
        self.assertEqual((ran.returncode, ran.stderr, ran.stdout), (0, "", f"{folder}/btrc-1.2.3.vsix\n"))
        grammar = json.loads((folder / "grammar.json").read_text())
        self.assertEqual((list(grammar), grammar["repository"]["texts"]), (["scopeName", "repository"], {"match": "é"}))
        words = {name: re.fullmatch(r"\\b\(\?:(.*)\)\\b", grammar["repository"][name]["match"])[1].split("|")
                 for name in ("keywords", "types")}
        self.assertLessEqual({"class", "while", "import", "return", "extends"}, {*words["keywords"]})
        self.assertFalse({"main", "true", "null", "Console"} & {*words["keywords"]})
        self.assertLessEqual({"i64", "bool", "string", "void"}, {*words["types"]})
        with zipfile.ZipFile(folder / "btrc-1.2.3.vsix") as archive:
            self.assertIsNone(archive.testzip())
            self.assertCountEqual(archive.namelist(), ["[Content_Types].xml", "extension.vsixmanifest",
                                                       "extension/grammar.json", "extension/icon.png", "extension/package.json"])
            self.assertEqual(archive.read("extension/icon.png"), bytes(range(256)))
            identity = ElementTree.fromstring(archive.read("extension.vsixmanifest")).find("*/{*}Identity")
            ElementTree.fromstring(archive.read("[Content_Types].xml"))
        self.assertEqual((identity.get("Id"), identity.get("Version"), identity.get("Publisher")), ("btrc", "1.2.3", "nobody"))


if __name__ == "__main__":
    unittest.main()
