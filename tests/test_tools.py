"""The programs of tools/, which btrc builds when it needs one and keeps in the store.

    python3 -m unittest tests.test_tools
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import tools  # noqa: E402
from btrc.build import packed  # noqa: E402
from btrc.run import BuildError  # noqa: E402
from btrc.store import Store, keep, write  # noqa: E402

GREET = """import Library.System.File;
import Words.Greeting;

i32 main(Vector<string> args) {
	File.writeText(args[2], greeting(File.readText(args[1])));
	return 0;
}
"""

ANSWER = """import ToolRequests.Requests;

class Answers {
	private i64 asked = 0;

	Answers() {}

	Vector<MemoryRange<u8>> to(Vector<MemoryRange<u8>> parts) {
		self.asked += 1;
		string what = string.fromBytes(parts[0]);
		if (what == "refuse") {
			throw Refusal(["Main", "it can't"]);
		}
		if (what == "fail") {
			throw Error("it's broken");
		}
		return [f"{self.asked}".toBytes(), parts[parts.length - 1]];
	}
}

void main() {
	Answers answers = Answers();
	answerRequests((Vector<MemoryRange<u8>> parts) => answers.to(parts));
}
"""


class Tools(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.tools, self.store = self.root / "tools", self.root / "store"
        own = mock.patch.dict(os.environ)
        own.start()
        self.addCleanup(own.stop)
        for each in ("BTRC_TOOL_STORE", "BTRC_SHARED_STORE"):  # these tools go into the store above
            os.environ.pop(each, None)
        self.write("words/btrc.toml", '[package]\nname = "Words"\nstdlib = ["Library.Core"]\n')
        self.words("Hello")
        self.write("greet/btrc.toml", '[package]\nname = "Greet"\nstdlib = ["Library.Core", "Library.System"]\n\n'
                                      '[dependencies]\nWords = { path = "../words" }\n')
        self.write("greet/Main.btrc", GREET)
        changed = mock.patch.object(tools, "FOLDER", str(self.tools))
        changed.start()
        self.addCleanup(changed.stop)

    def write(self, name: str, text: str) -> None:
        (self.tools / name).parent.mkdir(parents=True, exist_ok=True)
        (self.tools / name).write_text(text)

    def words(self, word: str) -> None:
        self.write("words/Greeting.btrc",
                   f'public string greeting(string name) {{\n\treturn f"{word}, {{name}}";\n}}\n')

    def greets(self, expected: str) -> str:
        program = tools.tool(self.store, "greet")
        (self.root / "in").write_text("Ada")
        subprocess.run([program, self.root / "in", self.root / "out"], check=True, timeout=60)
        self.assertEqual((self.root / "out").read_text(), expected)
        return program

    def test_a_tool_is_built_once_and_again_when_a_file_of_it_changes(self):
        first = self.greets("Hello, Ada")
        self.assertTrue(first.startswith(str(self.store / "tools")))
        self.assertEqual(sorted(os.listdir(self.tools / "greet")), ["Main.btrc", "btrc.toml"])  # it can be read-only
        written = os.stat(first).st_mtime_ns
        self.assertEqual(tools.tool(self.store, "greet"), first)
        self.assertEqual(os.stat(first).st_mtime_ns, written)
        self.words("Welcome")
        self.assertNotEqual(self.greets("Welcome, Ada"), first)

    def test_a_tool_is_for_this_computer(self):
        elsewhere = self.root / "cc"
        elsewhere.write_text("#!/bin/sh\nexit 1\n")
        elsewhere.chmod(0o755)
        with mock.patch.dict(os.environ, {"SDKROOT": str(self.root / "sdk"), "BTRC_CC": str(elsewhere)}):
            self.greets("Hello, Ada")

    def test_what_is_wrong_with_a_tool_is_said_with_its_name(self):
        self.write("greet/Main.btrc", GREET.replace("args[2]", "args.other"))
        with self.assertRaisesRegex(BuildError, r"(?s)tools/greet can't be built:.*Main\.btrc:5.*'other'"):
            tools.tool(self.store, "greet")

    def test_a_tool_needs_no_tool(self):
        with mock.patch.dict(os.environ, {"BTRC_TOOL": "greet"}), self.assertRaisesRegex(
                BuildError, "tools/greet can't be built from a package that needs tools/other"):
            tools.tool(self.store, "other")

    def test_two_builds_that_make_a_folder_at_the_same_moment(self):
        with tempfile.TemporaryDirectory() as td:
            place, rename = os.path.join(td, "tools", "one"), os.rename

            def later(made: str, name: str) -> None:  # the other build is done between the question and the name
                os.makedirs(name)
                Path(name, "tool").write_bytes(b"theirs")
                rename(made, name)

            with mock.patch("os.rename", later):
                keep(place, {"tool": b"ours"})
            self.assertEqual(Path(place, "tool").read_bytes(), b"theirs")
            self.assertEqual(os.listdir(os.path.dirname(place)), ["one"])
            with mock.patch("os.rename", side_effect=PermissionError("no")), self.assertRaises(PermissionError):
                keep(os.path.join(td, "tools", "two"), {"tool": b"ours"})

    def test_the_store_keeps_a_tool_that_is_used(self):
        used, day = tools.tool(self.store, "greet"), 86400
        self.words("Welcome")
        newer = tools.tool(self.store, "greet")
        for program, days in ((used, 40), (newer, 1)):
            home = Path(program).relative_to(self.store / "tools").parts[0]
            os.utime(self.store / "tools" / home, times=2 * (time.time() - days * day,))
        for each in (self.store / "live").glob("*"):
            os.utime(each, times=2 * (time.time() - 40 * day,))
        store = Store(self.store)
        write(self.store / "swept", packed(1))  # the last sweep was long ago
        self.assertGreater(store.sweep(30 * day), 0)
        self.assertEqual((os.path.exists(used), os.path.exists(newer)), (False, True))

    def test_a_tool_that_stays_open_answers_one_request_after_another(self):
        shutil.copytree(ROOT / "tools" / "tool-requests", self.tools / "tool-requests", ignore=shutil.ignore_patterns("build"))
        self.write("answers/btrc.toml", '[package]\nname = "Answers"\nstdlib = ["Library.Core"]\n\n'
                                        '[dependencies]\nToolRequests = { path = "../tool-requests" }\n')
        self.write("answers/Main.btrc", ANSWER)

        def ask(*parts: bytes) -> list[bytes]:
            return tools.ask(self.store, "answers", *parts)

        self.addCleanup(lambda: [each.communicate() for each in tools.OPEN.values()] and tools.OPEN.clear())
        every = bytes(range(256)) * 4096
        self.assertEqual(ask(b"", every), [b"1", every])
        self.assertEqual(ask(b""), [b"2", b""])
        for what, words in (b"refuse", ("Main", "it can't")), (b"fail", ("it's broken",)):
            with self.assertRaises(tools.Refused) as refused:
                ask(what)
            self.assertEqual(refused.exception.args, words)
        with ThreadPoolExecutor(8) as threads:
            made = list(threads.map(lambda n: ask(b"", str(n).encode()), range(64)))
        self.assertEqual([each[1] for each in made], [str(n).encode() for n in range(64)])
        self.assertEqual(sorted(int(each[0]) for each in made), list(range(5, 69)))
        next(iter(tools.OPEN.values())).kill()
        with self.assertRaisesRegex(BuildError, "tools/answers ended before it answered"):
            ask(b"")
        self.assertEqual(ask(b""), [b"1", b""])


if __name__ == "__main__":
    unittest.main()
