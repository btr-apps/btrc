"""What an editor asks the engine, each question and answer a line of JSON. tools/btrc-editor is the server that asks.

The answers come from the queries in editing.py, and those about a place in a text from places.py. A question that has
`droppable` ends when another one comes, and any ends when `stop` does. Its answer then says `dropped`: what it found
out by then stays. A line with the `id` of a question and `progress` comes before the answer, and says how far that is.
"""

import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import suppress
from functools import cached_property
from pathlib import Path

from . import jobs, live, outline
from .build import LANGUAGE, ROOT, Damaged, Inputs, build
from .editing import Dropped, OverlayProgram
from .formatter import grammar_of
from .recovery import incomplete
from .run import BuildError
from .scheduler import Again
from .store import digest
from .uses import Uses


def library_profile(kind: str, language: str, target: str) -> str:
    """The profile that builds a library of the kind that `--as` names, or nothing if it names none."""
    if not kind:
        return ""
    chosen = jobs.target_of({"language": language, "identity": "library", "target": target}, lazy=True)
    if not chosen.flags_of("name", kind):
        kinds = " or ".join(profile for stage, profile in chosen.stages if stage == "name")
        raise BuildError("E0004", f"--as takes {kinds} for {chosen.name}, not '{kind}'")
    return kind


class IdeWorkspace(Uses):
    """Incremental IDE query engine backed by in-memory buffer overlays and cached check facts. It reads the package
    when a query first needs that: a build and the outline of one file don't."""

    def __init__(self, package: str | Path, store: str | Path, language: str | Path = LANGUAGE, target: str = "",
                 jobs: int = 1, keep_days: float = 30):
        self.package = os.path.realpath(package)
        self.store_path = os.path.realpath(store)
        self.language, self.target, self.jobs, self.keep_days = os.path.realpath(language), target, jobs, keep_days
        self.overlays: dict[str, str] = {}
        super().__init__()
        self.droppable, self.ends = False, lambda droppable: False  # this question, and whether another one ends it
        self.say: Callable[[str], None] = lambda text: None  # tells the editor how far this question is

    @cached_property
    def prog(self) -> OverlayProgram:
        inputs = Inputs(self.package, self.language, self.target)
        return OverlayProgram(self.package, self.store_path, inputs, self.overlays,
                              lambda: self.ends(self.droppable))

    def norm(self, path: str | Path) -> str:
        p = str(path)
        return os.path.realpath(p if os.path.isabs(p) else os.path.join(self.package, p))

    def set_buffer(self, path: str | Path, text: str | None = None) -> str:
        """Takes a new text for a file, or again the one on the disk."""
        real, engine = self.norm(path), self.prog.engine
        engine.begin()
        if text is None:
            self.overlays.pop(real, None)
            self.prog.loaded.pop(real, None)
            self.prog.readings.pop(real, None)
            raw = Path(real).read_bytes() if os.path.exists(real) else None
            d = digest(raw) if raw is not None else None
        else:
            self.overlays[real] = text
            d = digest(text.encode())
        listing = self.prog.listing.get(self.package)
        if (listing is not None and real.startswith(self.package + os.sep)
                and real.endswith(f".{self.prog.language.name}") and (real in listing) == (d is None)):
            listing = sorted({*listing, real} - ({real} if d is None else set()))
            self.prog.listing[self.package] = listing
            engine.change(("files", self.package), listing)
        self.prog.digests[real] = d
        engine.change(("file", real), d)
        return real

    def shutdown(self) -> bool:
        if "prog" in self.__dict__:
            self.prog.pool.stop()
        return True

    def files(self) -> list[str]:
        return [each for each in self.prog.listing[self.package] if each.endswith(f".{self.prog.language.name}")]

    def build(self, package: str, profile: str = "", check: bool = False, processor: str = "",
              library: str = "") -> dict:
        made = build(package, self.store_path, self.jobs, self.language, self.keep_days, self.target,
                     library_profile(library, self.language, self.target) or profile, check, processor)
        return {"diagnostics": made.diagnostics, "executable": made.executable, "outputs": made.outputs,
                "ran": any(step.ran for step in made.steps), "target": self.target}

    @cached_property
    def edits(self) -> live.Edits:
        return live.Edits(self.package, self.store_path, self.language, self.target)

    def live(self) -> dict | None:
        """Builds the package, and says what that changes for the program that runs: see live.py."""
        return self.edits.next(self.build(self.package, "patch")["diagnostics"])

    def patch(self, sources: list[str], output: str, program: str) -> str | None:
        return self.edits.patch(sources, output, program)

    def dependencies(self) -> dict:
        """The package's name, and the folder of each package that it depends on."""
        table = self.query(("table",))
        return {"name": table["packages"][self.package],
                "uses": {table["packages"][root]: root for root in table["uses"][self.package]}}

    def query(self, node: tuple):
        for turn in range(4):
            try:
                return self.prog.engine.run(node)
            except Again as changed:  # somebody has written this file since it was hashed
                self.set_buffer(str(changed), None)
            except Damaged:  # or a build beside this one has put the graph in another file, which its new state names
                if turn:
                    os.unlink(self.prog.state)
                del self.prog
        return self.prog.engine.run(node)

    def can_change(self, path: str) -> bool:
        """Whether a file is the user's own: of this package or one in another folder, not the stdlib's or fetched."""
        table = self.query(("table",))
        root = table["owner"][path]
        return path not in table["generated"] and (root == self.package or not (
            self.prog.fetched(root) or root.startswith(os.path.join(ROOT, "stdlib", ""))))

    def rest(self, path: str | Path, save: bool = False) -> None:
        self.prog.rest(self.norm(path), save)

    def diagnostics(self, path: str | Path, whole: bool = True) -> list[dict]:
        """A file's errors, the first one of each declaration. `whole` includes those that only the whole program shows,
        and those in a declaration's other statements."""
        real = self.norm(path)
        if os.path.basename(real) == "btrc.toml":
            return self.package_errors()
        parsed = self.query(("parse", real))
        if parsed is None:
            return []
        raw, table, missing = list(self.query(("diagnostics", real))), self.query(("table",)), []
        for name, line, column in parsed["imports"]:  # what is wrong with a binding stands where the file needs it
            bound = table["names"].get(name) in table["generated"]
            missing += [[self.prog.display(real), line, column, *each[3:]]
                        for each in (self.query(("diagnostics", table["names"][name])) if bound else ())]
        used = self.query(("module", real)) is not None  # a file for another system isn't
        if used and whole and not raw:  # what a GPU can't do in the file's shaders
            raw += self.query(("compiled errors", real))
        found = self.query(("effect diagnostics",)) if used and whole else []
        program = [each for each in found if each[0] == self.prog.display(real) and each not in raw]
        if used and (parsed["diagnostics"] or whole and raw):
            reading = self.prog.reading(real)
            # What else is wrong on a broken line, or in a declaration that something was left out of comes from that.
            broken, partial = {line for line, *_ in parsed["diagnostics"]}, incomplete(
                reading.declarations, reading.tokens)
            for number, d in enumerate(parsed["declarations"]):
                checked = self.query(("check", real, d["label"], d["n"])) if number not in partial else None
                first = (checked or {}).get("diagnostics", ())
                more = self.decl_facts(real, reading.declarations[number])["errors"] if first and whole else ()
                for errors, into in (first, raw), (more, program):
                    items = self.prog.format_diags(real, parsed, [(d["label"], d["n"], *each) for each in errors])
                    into += [item for item in items if item not in raw and item[1] not in broken]
        # Without a binding, that its names aren't there is no news.
        shown = [each for each in [*missing, *raw] if not missing or each[3] not in ("E0101", "E0102")]
        return [{"path": f, "line": ln, "column": col, "code": code, "message": msg, "whole": number >= len(shown)}
                for number, (f, ln, col, code, msg) in enumerate([*shown, *program])]

    def package_errors(self) -> list[dict]:
        """What is wrong with the package's manifest, or missing that it asks for, each at its line there if one is
        known. What is wrong with the manifest of another package names that."""
        wrong, found = [each for node in [*(("package", root) for root in self.prog.roots), ("table",)]
                        for each in self.query(node)["diagnostics"]], []
        if not wrong:
            wrong = self.query(("brought",))["diagnostics"]
        for path, line, column, code, message in wrong:
            if path not in ("", "btrc.toml"):
                line, column, message = 1, 0, f"{path}:{line}: {message}"
            elif named := re.match(r"btrc\.toml:(\d+): ", message):
                line, message = int(named[1]), message[named.end():]
            found.append({"path": "btrc.toml", "line": line or 1, "column": column, "code": code, "message": message})
        return found

    def tests(self, path: str) -> list[dict]:
        """The tests in a file, each with the name that a run of only this one takes, and its line."""
        real, table = self.norm(path), self.query(("table",))
        if (module := table["modules"].get(real)) is None:
            return []
        suite = module.removeprefix(table["packages"][table["owner"][real]] + ".")
        return [{"name": ".".join(filter(None, [suite, owner, name])), "line": line} for each, owner, name, _, line in
                self.query(("tests", table["owner"][real])) if each == module]


class Lines:
    """The lines on this process's input, and whether another one is there already."""

    def __init__(self, file: int = 0):
        self.file, self.data, self.ended = file, b"", False

    def read(self, wait: bool) -> bool:
        if not self.ended and not (wait and b"\n" in self.data):
            os.set_blocking(self.file, wait)
            with suppress(BlockingIOError):
                found = os.read(self.file, 1 << 20)
                self.data, self.ended = self.data + found, not found
        return self.ended or b"\n" in self.data

    def ends(self, droppable: bool) -> bool:
        """Whether a line is there that ends the question before it."""
        return self.read(wait=False) and (droppable or b'"query":"stop"' in self.data)

    def __iter__(self) -> Iterator[str]:
        while self.data or not self.ended:
            if self.read(wait=True):
                line, _, self.data = self.data.partition(b"\n")
                yield line.decode(errors="replace")


QUERIES = {
    "shutdown": IdeWorkspace.shutdown, "rest": IdeWorkspace.rest, "files": IdeWorkspace.files,
    "text": IdeWorkspace.set_buffer, "close": IdeWorkspace.set_buffer, "diagnostics": IdeWorkspace.diagnostics,
    "hover": IdeWorkspace.hover, "definition": IdeWorkspace.definition, "completions": IdeWorkspace.completions,
    "arguments": IdeWorkspace.arguments, "doc": IdeWorkspace.doc, "build": IdeWorkspace.build,
    "uses": IdeWorkspace.uses, "rename": IdeWorkspace.rename, "kinds": IdeWorkspace.kinds,
    "variables": IdeWorkspace.variables, "cases": IdeWorkspace.cases, "tests": IdeWorkspace.tests,
    "dependencies": IdeWorkspace.dependencies, "live": IdeWorkspace.live, "patch": IdeWorkspace.patch,
    "keep": lambda ws: ws.prog.keep(),  # saves what is known, for the next start
    "stop": lambda ws: None,
    "syntax": lambda ws: grammar_of(ws.prog.language, ws.prog.store.root),  # the file for the formatter
    "language": lambda ws: outline.entry(ws.language),
    "outline": lambda ws, **given: outline.outline(ws.language, **given)}


def dispatch(ws: IdeWorkspace, req: dict) -> tuple[dict, bool]:
    """Handles one IDE protocol request dict, returning `(response, should_stop)`."""
    req_id, q, params = req.get("id"), req.get("query", ""), req.get("params") or {}
    try:
        if q not in QUERIES:
            return {"id": req_id, "error": f"unknown query '{q}'"}, False
        ws.droppable = bool(req.get("droppable"))
        return {"id": req_id, "result": QUERIES[q](ws, **params)}, q == "shutdown"
    except Dropped:
        return {"id": req_id, "dropped": True}, False
    except Exception as err:
        return {"id": req_id, "error": str(err)}, False


def serve(ws: IdeWorkspace, stdin=None, stdout=None) -> int:
    """Answers each question on the input, a line of JSON, with a line, until `shutdown` or the end of the input."""
    out = stdout or open(1, "w", encoding="utf-8", errors="replace", newline="\n", closefd=False)
    lines = Lines()

    def write(answer: dict) -> None:
        out.write(json.dumps(answer, separators=(",", ":"), ensure_ascii=False) + "\n")
        out.flush()

    if not stdin:
        ws.ends = lines.ends
    for line in stdin or lines:
        if not line.strip():
            continue
        try:
            if not isinstance(asked := json.loads(line), dict):
                raise ValueError("request must be a JSON object")
            ws.say = lambda text, number=asked.get("id"): write({"id": number, "progress": text})
            answer, stop = dispatch(ws, asked)
        except ValueError as error:
            answer, stop = {"id": None, "error": f"invalid request: {error}"}, False
        write(answer)
        if stop:
            break
    return 0
