"""How long the language server takes for what somebody does in an editor: `benchmark_editor.py <package> <file> <line>`,
once or several times. Each session opens a file as it is on the disk, types a few statements behind the line, and asks
what an editor asks while somebody types. Nothing is written into the package.

The times of the clock have everything in them that else runs on the computer. On Linux there is also how long the
engine itself has run for a key. The second run counts: the first one fills the store."""

import argparse
import json
import os
import queue
import re
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_editor import Editor, place  # noqa: E402

TYPED = 'i64 firstExtra = 12;\n// some words here\nstring other = f"a {firstExtra} b";\nfirstExtra += other.length;\n'
ALONE = "hover", "definition", "references", "signatureHelp", "completion"


def shown(times: list[float]) -> str:
    return (f"median {statistics.median(times):6.0f} ms, worst {max(times):6.0f} ms, of {len(times)}" if times else "none")


def engine_time(server: int) -> float | None:
    """The milliseconds that the engine of a server has run, or None where the system doesn't say."""
    for each in Path("/proc").glob("[0-9]*"):
        try:
            parent = (each / "stat").read_text().rsplit(")", 1)[1].split()[1]
            if parent == str(server) and b"queries" in (each / "cmdline").read_bytes():
                return int((each / "schedstat").read_text().split()[0]) / 1e6
        except OSError:
            continue  # it has ended since
    return None


class Session:
    """A file that is open in an editor, with the time of each message."""

    def __init__(self, server: str, store: str, path: Path):
        self.uri, self.lines, self.number = path.as_uri(), path.read_text().split("\n"), 1
        self.editor = Editor(server, {**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python"), "BTRC_ENGINE": (
            json.dumps([sys.executable, "-B", "-m", "btrc.cli", "--store", store]))})
        self.checked: dict[int, float] = {}  # when the errors of each text came
        self.asked: dict[int, tuple[str, float]] = {}
        self.answers: dict[str, list[float]] = defaultdict(list)
        self.editor.ask("initialize", {"capabilities": {}})
        self.editor.send("initialized", {})
        self.opened = time.monotonic()
        self.editor.send("textDocument/didOpen", {"textDocument": {
            "uri": self.uri, "languageId": "btrc", "version": 1, "text": "\n".join(self.lines)}})

    def until(self, wanted, seconds: float) -> bool:
        """Reads messages until something holds or the time is up."""
        end = time.monotonic() + seconds
        while not wanted() and (left := end - time.monotonic()) > 0:
            try:
                at, message = self.editor.next(left)
            except queue.Empty:
                break
            if message.get("method") == "textDocument/publishDiagnostics" and message["params"]["uri"] == self.uri:
                self.checked.setdefault(message["params"]["version"], at)
            elif message.get("id") in self.asked and "result" in message:
                name, when = self.asked.pop(message["id"])
                self.answers[name].append(1000 * (at - when))
        return wanted()

    def ask(self, name: str, line: int, column: int) -> None:
        self.editor.asked += 1
        self.asked[self.editor.asked] = name, time.monotonic()
        self.editor.send(f"textDocument/{name}", {"textDocument": {"uri": self.uri}, "position": place(line, column),
                                                  "context": {"includeDeclaration": True}}, id=self.editor.asked)

    def change(self, line: int, column: int, text: str) -> float:
        self.number += 1
        at = place(line, column)
        self.editor.send("textDocument/didChange", {"textDocument": {"uri": self.uri, "version": self.number},
                                                    "contentChanges": [{"range": {"start": at, "end": at}, "text": text}]})
        return time.monotonic()


def measure(session: Session, line: int, pause: float) -> None:
    server, indent = session.editor.process.pid, re.match(r"\s*", session.lines[line - 1])[0]
    if not session.until(lambda: 1 in session.checked, 600):
        raise SystemExit("no errors came in 10 minutes")
    used = engine_time(server)
    print(f"  first errors  {1000 * (session.checked[1] - session.opened):6.0f} ms"
          + (f", for which the engine ran {used:.0f} ms" if used is not None else ""))
    session.until(lambda: False, 3)  # the server prepares what comes next
    session.change(line, 0, indent + "\n")
    session.until(lambda: session.number in session.checked, 60)
    sent, busy, column, before = {}, [], len(indent), " "
    used = engine_time(server)
    for each in TYPED:
        sent_at = session.change(line, column, each if each != "\n" else "\n" + indent)
        sent[session.number], column = sent_at, column + 1
        if each == "." or each.isalpha() and not before.isalpha():
            session.ask("completion", line, column)
        if each == "\n":
            line, column = line + 1, len(indent)
        before = each
        session.until(lambda: False, pause)
        if used is not None:
            used, last = engine_time(server), used
            busy.append(used - last)
    session.until(lambda: session.number in session.checked, 60)
    times = [1000 * (session.checked[number] - at) for number, at in sent.items() if number in session.checked]
    print(f"  errors        {shown(times)} keys, and {len(sent) - len(times)} that the next key overtook")
    if busy:
        print(f"  engine a key  {shown(busy)}, with its completion")
    print(f"  completion    {shown(session.answers.pop("completion", []))}, while typing")
    for name in ALONE:
        session.ask(name, line - 1, len(indent) + 2)
        session.until(lambda: not session.asked, 60)
        print(f"  {name:<13} {shown(session.answers[name])}")


def main() -> None:
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("place", nargs="+", help="a package, a file in it and the line to type behind")
    options.add_argument("--store", default=os.path.expanduser("~/.cache/btrc/store"))
    options.add_argument("--pause", type=float, default=150, help="milliseconds from one key to the next")
    given = options.parse_args()
    server = build(ROOT / "tools" / "btrc-editor", given.store).executable
    for package, file, line in zip(*[iter(given.place)] * 3, strict=True):
        path = Path(package, file).resolve()
        print(f"{path}, {len(path.read_text().splitlines())} lines")
        session = Session(server, given.store, path)
        try:
            measure(session, int(line), given.pause / 1000)
        finally:
            session.editor.process.stdin.close()
            try:
                session.editor.process.wait(20)
            except subprocess.TimeoutExpired:
                session.editor.process.kill()


if __name__ == "__main__":
    main()
