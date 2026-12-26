"""Moves literal tests from Python to btrc: programs with the lines that they print, and programs with the error they get.

    nix develop -c env PYTHONPATH=engine/python python3 -B tests/packages/move.py <Package> [<test file> ...]
    nix develop -c env PYTHONPATH=engine/python python3 -B tests/packages/move.py --written <Package>
    nix develop -c env PYTHONPATH=engine/python python3 -B tests/packages/move.py --changed
    nix develop -c env PYTHONPATH=engine/python python3 -B tests/packages/move.py --left [<test file> ...]
    nix develop -c env PYTHONPATH=engine/python python3 -B tests/packages/move.py --delete <Package> ...

The first moves the tests of these Python files, and again those of all files that the package has already. The second notes which
Python tests the ones stand for that somebody has written by hand, as `[written]` in the package's own notes.toml says. The third names
the Python tests that have changed since they were moved. Their copies in btrc still test the old text until their package is moved again.
The fourth prints what is left, with the file, the line and a word for each test that left.py explains. The last deletes the Python form
of what has moved to these packages, as gone.py says.
If two branches have moved the same package, take either side of `tests/packages/<Package>`, and move it again.

It writes `tests/packages/<Package>`, where each program is a `@test` function, and `tests/packages/<Package>Errors`, where
a comment beside each mistake has its error. `literal.py` finds what a test expects without a build. So a moved test that
passes gives what the Python one wants. One that doesn't is written into a module of its own, in case another program was
in its way, and if it still doesn't pass it is left out and listed. moved.toml in the package says which Python tests have moved.
Modules that somebody has written by hand stay as they are.

A test that has moved can't get lost. If it can't be moved any more, its Python form is gone, or a function that nobody knows is in a
module that this tool writes, that is an error before anything is written. If it no longer passes, that is one at the end.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from multiprocessing import get_context
from pathlib import Path

import gone
import literal
import losses
from literal import NOTES, ROOT, Literal, Made
from left import show
from own import Own, lists

from btrc import jobs
from btrc.build import LANGUAGE
from btrc.lexer import END, NAME, LexError, Tokens, lex

PACKAGES = ROOT / "tests" / "packages"
OWN = Own(PACKAGES)
SYMBOLS = jobs.language({"language": str(LANGUAGE), "identity": "moves"}).symbols
MOST_LINES = 700  # of a module: the repository allows 1,000
WIDTH = 110
REPORT = re.compile(r"(?:([^:]+)(?::(\d+):(\d+))?: )?error (E\d{4}): (.*)", re.S)
FAILED = re.compile(r"FAILED (\S+?): (.*)\. Again: btrc-build test (\S+)(?: (\S+))?$")
MAIN = re.compile(r"\b(void|i32) main\(((?:Vector<string> \w+)?)\)")
MENTION = re.compile(r"\bmain\b")  # in an error's message
ENTRY = "\1main\1"  # stands there until the function has its name, which the compiler says in place of `main`
OURS = "//! Moved from "  # how a module begins that this tool wrote


class Unmovable(Exception):
    """Why a literal test can't be written as a btrc test."""


@dataclass
class Item:
    """An import or a declaration of a module, with the comment above it."""
    names: tuple[str, ...]
    text: str


@dataclass
class Program:
    """One program of a test."""
    test: str  # the Python test
    name: str  # the function that it becomes
    made: Made
    imports: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    words: set[str] = field(default_factory=set)
    function: str = ""
    others: dict[str, str] = field(default_factory=dict)  # the modules beside the one with `main`
    apart: bool = False
    data: str = ""  # the folder of the files that it reads


def camel(name: str) -> str:
    first, *rest = [each for each in name.removeprefix("test_").split("_") if each]
    name = first + "".join(each[:1].upper() + each[1:] for each in rest)
    return f"with{name}" if name[0].isdigit() else name


def pascal(name: str) -> str:
    return "".join(each[:1].upper() + each[1:] for each in name.split("_") if each)


def quoted(text: str) -> str:
    """A text as btrc writes it."""
    plain = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r", "\0": "\\0"}
    return '"' + "".join(plain.get(each) or (each if each.isprintable() else f"\\u{{{ord(each):x}}}") for each in text) + '"'


def declared(tokens: Tokens, first: int, last: int) -> tuple[str, ...]:
    """The name that the declaration in these tokens gives."""
    words, depth, at = [], 0, first
    while at < last:
        text = tokens.text(at)
        if text == "@" or text.startswith("@") and depth == 0:  # an annotation, with what is in its brackets
            at += 1 if text != "@" else 2
            if at < last and tokens.text(at) == "(":
                level = 0
                while at < last:
                    level += (tokens.text(at) == "(") - (tokens.text(at) == ")")
                    at += 1
                    if not level:
                        break
            continue
        if text in ("class", "struct", "interface", "enum") and tokens.kinds[at + 1] == NAME:
            return (tokens.text(at + 1),)
        if text == "<":
            depth += 1
        elif text in (">", ">>"):
            depth -= len(text)
        elif depth == 0 and text == "(" and not words:  # a tuple in front of the name: `(i64, Function<void()>) run(...)`
            level = 0
            while at < last:
                level += (tokens.text(at) == "(") - (tokens.text(at) == ")")
                if not level:
                    break
                at += 1
        elif depth == 0 and text in ("(", "=", ";", "{"):
            break
        elif depth == 0 and tokens.kinds[at] == NAME:
            words.append(text)
        at += 1
    return tuple(words[-1:])


def items(source: str) -> list[tuple[Item, int, int]]:
    """The imports and declarations of a module, each with where it starts and ends. A comment belongs to what is below it."""
    tokens, found, first, depth, begin = lex(source, SYMBOLS), [], 0, 0, 0
    for at in range(len(tokens.starts)):
        if tokens.kinds[at] == END:
            break
        text = tokens.text(at)
        depth += sum(each in "([{" for each in text) - sum(each in ")]}" for each in text) if text[0] not in "\"'" else 0
        following = tokens.text(at + 1) if tokens.kinds[at + 1] != END else ""
        if depth == 0 and (text == ";" or text == "}" and following != ";"):
            end = tokens.ends[at]
            line = source.find("\n", end)
            rest = source[end:line if line >= 0 else len(source)].strip()
            if not rest or rest.startswith("//"):
                end = line + 1 if line >= 0 else len(source)
            names = ("import",) if tokens.text(first) == "import" else declared(tokens, first, at)
            found.append((Item(names, source[begin:end].strip("\n")), begin, end))
            begin, first = end, at + 1
    return found


def wrapped(texts: list[str]) -> str:
    """The items of a list, on one line if they fit."""
    if sum(map(len, texts)) + 2 * len(texts) < WIDTH:
        return ", ".join(texts)
    lines = [""]
    for text in texts:
        if lines[-1] and len(lines[-1]) + len(text) > WIDTH:
            lines.append("")
        lines[-1] += f"{' ' if lines[-1] else ''}{text},"
    return "".join(f"\n\t\t{line}" for line in lines) + "\n\t"


def words(source: str) -> set[str]:
    return set(re.findall(r"[A-Za-z_]\w*", source))


class Lines:
    """The lines of a file. What stands on main's line in front of it or in its body gets a line of its own, so that a comment stays
    with its mistake, and so that the column doesn't depend on the function's name."""

    def __init__(self, text: str):
        self.breaks: list[tuple[int, int, str]] = []  # a line begins at the second of these places, and with this text
        if main := MAIN.search(text):
            begin = text.rfind("\n", 0, main.start()) + 1
            if (before := text[begin:main.start()].rstrip()).endswith((";", "}")):
                self.breaks.append((begin + len(before), main.start(), ""))
            body = text.find("{", main.end()) + 1
            if body and (first := re.compile(r" *(?=[^\s}])").match(text, body)):
                self.breaks.append((body, first.end(), "\t"))
                last = text.find("\n", body) if "\n" in text[body:] else len(text)
                inside = text[first.end():last].rstrip()
                if inside.count("}") - inside.count("{") == 1 and inside[:-1].rstrip():
                    self.breaks.append((first.end() + len(inside[:-1].rstrip()), first.end() + len(inside) - 1, ""))
        self.main = main
        self.starts = [0, *(found.end() for found in re.finditer("\n", text))]
        for end, start, begin in reversed(self.breaks):
            text = f"{text[:end]}\n{begin}{text[start:]}"
        self.lines = text.split("\n")

    def place(self, line: int, column: int) -> tuple[int, int]:
        """Where the character is now that was at this line and column."""
        at, start = self.starts[line - 1] + column - 1, self.starts[line - 1]
        for _, first, begin in self.breaks:
            if first <= at:
                line += 1
                start = first - len(begin) if first >= start else start
        return line, at - start + 1

    def in_head(self, line: int, column: int) -> bool:
        """Whether that is in `void main()` itself."""
        at = self.starts[line - 1] + column - 1
        return self.main is not None and self.main.start(1) < at < self.main.end()


def with_comments(made: Made) -> dict[str, str]:
    """The files of a wrong program, with each error beside its line."""
    files = {file: Lines(text) for file, text in made.files.items()}
    for error in reversed(made.errors):
        file, line, column, code, message = REPORT.fullmatch(error).groups()
        if file not in files or not line:
            raise Unmovable("an error without a line in its modules")
        if "forbidden here (gpu" in message:  # what only a shader may do, main forbids
            raise Unmovable("an error about main")
        in_head = files[file].in_head(int(line), int(column))  # there, the column depends on the function's name
        row, column = files[file].place(int(line), int(column))
        lines = files[file].lines
        place = "" if in_head else f"{column}: "
        lines[row - 1] = f"{lines[row - 1].rstrip()} // {place}error {code}: {MENTION.sub(ENTRY, ' '.join(message.split()))}"
    return {file: "\n".join(each.lines) for file, each in files.items()}


def program(test: Literal, made: Made, name: str) -> Program:
    """Reads what a test builds. The module with `main` becomes a function `name`."""
    new = Program(test.name, name, made)
    files = with_comments(made) if made.errors else dict(made.files)
    if made.room:  # the files of a test are in a folder with its name
        new.data = f"data/{pascal(name)}"
        files = {file: text.replace(made.room, new.data) for file, text in files.items()}
    corpus = ROOT / "tests" / "corpus" / made.name
    if corpus.is_dir():  # a test changes a copy of a package in tests/corpus, and this one uses that package
        same = {file for file, text in files.items() if (corpus / file).is_file() and (corpus / file).read_text() == text}
        files = {file: text for file, text in files.items() if file not in same}
        if same:
            made.corpus.append(made.name)
    if any("@tests()" in text for text in files.values()):
        raise Unmovable("a list of the package's tests")
    if any(text.count("\n") > MOST_LINES for text in files.values()):
        raise Unmovable("a program that Python makes, too long for a module")
    mains = [file for file, text in files.items() if MAIN.search(text)]
    if len(mains) != 1:
        raise Unmovable("no main" if not mains else "more than one main")
    source = files.pop(mains[0])
    new.others = files
    try:
        parts = items(source)
    except LexError:
        parts = []
    new.words = words(source) - {"main"}
    if name in new.words or name in SYMBOLS:
        new.name = name = f"{name}Test"
    source, new.others = source.replace(ENTRY, name), {file: text.replace(ENTRY, name) for file, text in files.items()}
    parts = [(Item(item.names, item.text.replace(ENTRY, name)), first, last) for item, first, last in parts]
    if any(each.startswith("error E0001") for each in (error.partition(": ")[2] for error in made.errors or ())) or not parts:
        # What the parser can't read stands as it is.
        new.apart, new.function = True, MAIN.sub(lambda found: f"{found[1]} {name}({found[2]})", source, count=1).strip("\n")
        return new
    for item, _, _ in parts:
        if item.names == ("import",):
            new.imports += re.findall(r"import [^;]*;(?: //.*)?", item.text)
            if comment := [line for line in item.text.split("\n") if line.startswith("//") and "error E" not in line]:
                new.made.comment = [each.lstrip("/! ") for each in comment] + new.made.comment
        elif item.names == ("main",):
            new.function = item.text
        else:
            new.items.append(item)
    if not new.function:
        raise Unmovable("a main that isn't a declaration of its own")
    if any("error E" in each for each in new.imports):
        new.apart = True
    found = MAIN.search(new.function)
    if not made.errors and (found[2] or not made.isPlain):
        return with_runs(new, found)
    if found[1] == "i32" and not made.errors:  # a test gives nothing, so it looks at what the program's function gives
        program_ = f"{new.function[:found.start()]}i32 {name}Program(){new.function[found.end():]}".strip("\n")
        new.items.append(Item((f"{name}Program",), program_))
        new.words.add(f"{name}Program")
        new.imports.append("import Library.Testing.Expect;")
        new.function = f"void {name}() {{\n\tExpect.equal({name}Program(), i32(0));\n}}"
    else:
        new.function = f"{new.function[:found.start()]}{found[1]} {name}({found[2]}){new.function[found.end():]}".strip("\n")
    if not made.errors:
        head, _, body = new.function.partition("{")
        first = expectations(new)
        new.function = f"{annotation(new)} {head.lstrip()}{{\n{first}{body.lstrip(chr(10))}"
        if not body.startswith("\n"):  # `void main() { ... }` on one line
            new.function = f"{annotation(new)} {head.lstrip()}{{\n{first}\t{body.strip().removesuffix('}').strip()}\n}}"
    return new


def annotation(new: Program) -> str:
    return f"@test(timeoutMs = {NOTES['limits'][new.test]})" if new.test in NOTES["limits"] else "@test"


def expectations(new: Program) -> str:
    """The first lines of a test: what it needs, and what its program prints."""
    made = new.made
    list_, warned = (wrapped([quoted(line.replace(made.room, new.data) if made.room else line) for line in lines])
                     for lines in (made.printed, made.warned))
    first = "".join(f"\tTest.needs(TestNeed.{need});\n" for need in NOTES["needs"].get(new.test, [])) + f"\tTest.prints([{list_}]);\n"
    return first + (f"\tTest.printsErrors([{warned}]);\n" if made.warned else "")


def with_runs(new: Program, found: re.Match) -> Program:
    """A program that gets arguments or runs several times: a function of its own, which the test calls once for each run."""
    made, takes, gives = new.made, bool(found[2]), found[1] == "i32"
    if any(run.arguments for run in made.runs) and not takes:
        raise Unmovable("arguments for a main that takes none")
    called = f"{camel(re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '_', made.owner.removeprefix('Test')).lower()) if made.owner else new.name}Program"
    if called in new.words or called in SYMBOLS:
        raise Unmovable(f"a program that has the name {called} already")
    new.items.append(Item((called,), f"{new.function[:found.start()]}{found[1]} {called}({found[2]}){new.function[found.end():]}".strip("\n")))
    new.words.add(called)
    lines = []
    for run in made.runs:
        given = [each.replace(made.room, new.data) if made.room else each for each in run.arguments]
        call = f"{called}({'[' + wrapped([quoted(each) for each in given]) + ']' if takes else ''})"
        lines.append(f"\tExpect.equal({call}, i32({run.code}));\n" if gives else f"\t{call};\n")
    if gives:
        new.imports.append("import Library.Testing.Expect;")
    new.function = f"{annotation(new)} void {new.name}() {{\n{expectations(new)}{''.join(lines)}}}"
    return new


class Module:
    """A module of the new package, with the programs that can stand in it together."""

    def __init__(self, about: str):
        self.about, self.programs = about, []
        self.imports, self.items, self.words, self.parts = [], {}, set(), []

    @property
    def lines(self) -> int:
        return sum(part.count("\n") + 2 for part in self.parts)

    def takes(self, new: Program) -> bool:
        """Whether no name of the program means something else here, and nothing of the module in the program."""
        if new.apart or self.programs and (self.programs[0].apart or self.lines > MOST_LINES):
            return not self.programs
        mine: dict[str, list[str]] = {}
        for item in new.items:
            for name in item.names:
                mine.setdefault(name, []).append(item.text)
        for name, texts in mine.items():
            if name in self.items and self.items[name] != texts or name not in self.items and name in self.words:
                return False
            if any("error E" in text for text in texts) and name in self.items:
                return False
        return new.name not in self.words and not any(
            name in new.words and name not in mine for name in (*self.items, *(each.name for each in self.programs)))

    def add(self, new: Program) -> None:
        known = set(self.items)
        for each in new.imports:
            if each not in self.imports:
                self.imports.append(each)
        for item in new.items:
            for name in item.names:
                if name not in known:
                    self.items.setdefault(name, []).append(item.text)
            if not known.intersection(item.names):
                self.parts.append(item.text.strip("\n"))
        comment = "".join(f"/// {line}\n" for line in new.made.comment)
        self.parts.append(comment + new.function)
        self.words |= new.words | {new.name}
        self.programs.append(new)

    def text(self, errors: bool, name: str) -> str:
        """The module, which has this full name. An error that names the module of the Python test names this one."""
        imports = [*self.imports]
        if not errors and not any("Library.Testing.Test;" in each for each in imports):
            imports.append("import Library.Testing.Test;")
        whole = [f"//! {self.about}", "\n".join(sorted(imports)), *self.parts]
        old = "|".join(sorted({new.made.name for new in self.programs}))
        lines = "\n\n".join(each for each in whole if each).split("\n")
        return "\n".join(re.sub(rf"\b({old})\.Program\b", name, each) if "error E" in each else each for each in lines) + "\n"


def split(tests: list[Literal], apart: set[str]) -> tuple[list[Program], dict[str, str]]:
    """The programs of the literal tests, and why some can't be written."""
    programs, left = [], {}
    for test in tests:
        name, new = camel(test.name.rpartition(".")[2]), []
        try:
            for number, made in enumerate(test.made, 1):
                new.append(program(test, made, name if len(test.made) == 1 else f"{name}{number}"))
                new[-1].apart |= f"{test.name}#{number}" in apart or test.name in NOTES["apart"]
        except Unmovable as error:
            left[test.name] = str(error)
            continue
        programs += new
    return programs, left


def modules(programs: list[Program], package: str) -> dict[str, Module]:
    """Puts the programs into modules, by path: those of a class of tests together, as far as their names allow it."""
    owners: dict[str, list[Module]] = {}
    found: dict[str, Module] = {}
    for new in programs:
        owner = pascal(new.test.split(".")[-2]).removeprefix("Test").removesuffix("Tests").removesuffix("Test")
        about = OURS.removeprefix("//! ") + new.test.rpartition(".")[0] + "."
        if new.others:  # a folder of its own, since other modules have its names too
            folder = f"{owner}.{pascal(new.name)}"
            for file, text in list(new.others.items()):
                new.others[file] = renamed(text, new.made.name, folder, new.others, package)
            new.imports = [renamed(each, new.made.name, folder, new.others, package) for each in new.imports]
            new.function = renamed(new.function, new.made.name, folder, new.others, package) if new.apart else new.function
            found[f"{folder.replace('.', '/')}/Program.btrc"] = module = Module(about)
            module.add(new)
            continue
        mine = owners.setdefault(owner, [])
        module = next((each for each in mine if each.takes(new)), None)
        if not module:
            mine.append(module := Module(about))
        module.add(new)
    for owner, mine in owners.items():
        for module in mine:  # one module has the name of its class, and several have those of their first tests
            path = f"{owner}Test" if len(mine) == 1 else f"{owner}/{pascal(module.programs[0].name)}"
            while f"{path}.btrc" in found or (PACKAGES / folder_of(package) / f"{path}.btrc").exists():
                path += "2"
            found[f"{path}.btrc"] = module
    return found


def renamed(text: str, old: str, folder: str, files: dict[str, str], package: str) -> str:
    """The imports of a program's own modules, which are in a folder of the new package."""
    for file in files:
        module = file.removesuffix(".btrc").replace("/", ".")
        text = re.sub(rf"(?m)^(\s*import )(.*?)\b{old}\.{module}\b", rf"\1\2{package}.{folder}.{module}", text)
    return text


def folder_of(name: str) -> str:
    """The folder of a package. One with tests is named like what it tests, and its name in btrc.toml says `Tests` too."""
    return name.removesuffix("Tests")


def clear(folder: Path) -> None:
    """Removes the modules that this tool wrote, and their data. If nobody has written one by hand, the folder goes too."""
    for name in re.findall(r"data/(\w+)", "".join(path.read_text() for path in folder.rglob("*.btrc")
                                                 if path.read_text().startswith(OURS))):
        OWN.remove(folder / "data" / name)
    for path in list(folder.rglob("*.btrc")):
        if path.exists() and path.read_text().startswith(OURS):
            OWN.remove(path.parent if path.name == "Program.btrc" else path)
    for path in sorted(folder.rglob("*"), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            OWN.remove(path)
    if not (folder / "notes.toml").exists() and not [
            path for path in folder.rglob("*.btrc") if path.name != "Main.btrc" and "build" not in path.parts]:
        OWN.remove(folder)


def write(package: str, programs: list[Program], errors: bool) -> dict[str, Module]:
    """Writes one package. Returns its modules by path."""
    folder = PACKAGES / package
    known = tomllib.loads((folder / "btrc.toml").read_text()) if (folder / "btrc.toml").exists() else {}
    if more := known.keys() - {"package", "dependencies"}:
        raise SystemExit(f"{folder / 'btrc.toml'} has [{', '.join(sorted(more))}], which this tool can't write again: give those tests a package of their own")
    clear(folder)
    name = f"{package}Tests" if not errors else package
    found = modules(programs, name)
    stdlib = {each for new in programs for each in new.made.stdlib} | ({"Library.Core", "Library.Testing"} if not errors else set()) | {
        *known.get("package", {}).get("stdlib", ())}
    needed = {each.partition(" = ")[0]: {"path": f"../../../{each.partition(' = ')[2]}" if " = " in each else f"../../corpus/{each}"}
              for new in programs for each in new.made.corpus
              if any(f"import {each.partition(' = ')[0]}." in text for text in (*new.imports, new.function, *new.others.values()))
              } | known.get("dependencies", {})
    about = "Programs that the compiler refuses. A comment beside each mistake has its error" if errors else "Tests"
    lines = [f"# {about}. Most were moved from Python by move.py.", "[package]", f'name = "{name}"', f"stdlib = {json.dumps(sorted(stdlib))}",
             *(f"{key} = {json.dumps(value)}" for key, value in known.get("package", {}).items() if key not in ("name", "stdlib"))]  # by hand
    if needed:
        lines += ["", "[dependencies]", *(f"{each} = {{ path = {json.dumps(needed[each]['path'])} }}" for each in sorted(needed))]
    OWN.write(folder / "btrc.toml", "\n".join(lines) + "\n")
    if not errors:
        OWN.write(folder / "Main.btrc", "//! The program of these tests.\n\nimport Library.Testing.TestProgram;\n\n"
                                        "i32 main(Vector<string> args) {\n\treturn TestProgram.run(@tests(), args);\n}\n")
    for path, module in found.items():
        OWN.write(folder / path, module.text(errors, f"{name}.{path.removesuffix('.btrc').replace('/', '.')}"))
        for new in module.programs:
            for file, text in new.others.items():
                OWN.write(folder / Path(path).parent / file, text)
            for file, data in new.made.data.items():
                OWN.write(folder / new.data / file, data)
    return found


def run(package: str) -> list[tuple[str, str]]:
    """Runs a package with the new runner. Returns where something failed, and why."""
    command = [sys.executable, "-B", "-S", "-m", "btrc.cli", "test", str(PACKAGES / package), "--all",
               *(["--store", os.environ["BTRC_MOVE_STORE"]] if "BTRC_MOVE_STORE" in os.environ else [])]
    done = subprocess.run(command, capture_output=True, text=True, cwd=ROOT)
    failed = [FAILED.fullmatch(line) for line in done.stdout.splitlines() if line.startswith("FAILED ")]
    print(f"  {package}: {(done.stdout.splitlines() or [done.stderr])[-1]}", flush=True)
    for line in done.stdout.splitlines():
        if line.startswith("FAILED "):
            print(f"    {line[:300]}", flush=True)
    if None in failed or done.returncode and not failed:
        raise SystemExit(done.stdout + done.stderr)
    return [(each[4] or each[1], each[2]) for each in failed]


def agree(package: str, tests: list[Literal], errors: bool, doubtful: set[str]) -> tuple[list[Program], dict[str, str]]:
    """Writes the tests until all that are left pass. Returns their programs, and why the others were left out. The doubtful ones, which
    didn't pass the last time, have a module of their own from the start."""
    apart, out = {f"{each.name}#{number}" for each in tests if each.name in doubtful for number in range(1, len(each.made) + 1)}, {}
    while True:
        programs, left = split([each for each in tests if each.name not in out], apart)
        out |= left
        if not programs:
            clear(PACKAGES / package)
            return [], out
        found, again = write(package, programs, errors), 0
        numbers = {id(new): number for test in tests for number, new in enumerate(
            (each for each in programs if each.test == test.name), 1)}
        for where, why in run(package):
            file, _, line = where.partition(":")
            suite = ""
            if file.endswith(".btrc"):
                path = next((path for path, module in found.items() if path == file or "/" in file and path.endswith("/Program.btrc") and file.startswith(
                    path.removesuffix("Program.btrc"))), None)
                guilty = found[path].programs if path else []
                guilty = [new for new in guilty if at(PACKAGES / package / file, new, int(line.split(":")[0] or 0))] or guilty
            else:
                suite, _, name = where.rpartition(".")
                guilty = [new for path, module in found.items() if path.removesuffix(".btrc").replace("/", ".") == suite
                          for new in module.programs if new.name == name]
            if not guilty and suite and (PACKAGES / package / f"{suite.replace('.', '/')}.btrc").exists() and f"{suite.replace('.', '/')}.btrc" not in found:
                continue  # somebody has written it, and `run` has said that it fails
            if not guilty:
                raise SystemExit(f"nobody knows which test this is: {where}: {why}")
            for new in guilty:
                if new.apart:
                    out[new.test] = f"{new.name}: {why}"
                else:
                    apart.add(f"{new.test}#{numbers[id(new)]}")
                again += 1
        if not again:
            return programs, out


def at(file: Path, new: Program, line: int) -> bool:
    """Whether a line of a module is in the function that a program became."""
    text = file.read_text()
    start = text.find(new.function)
    return start >= 0 and text.count("\n", 0, start) < line <= text.count("\n", 0, start + len(new.function)) + 1


def nameless() -> list[str]:
    """The tests that notes.toml names and tests/ hasn't got. What the notes said of one that has another name now would be lost."""
    texts = {file: path.read_text() if (path := ROOT / "tests" / f"{file}.py").exists() else ""
             for file in {test.split(".")[0] for table in NOTES.values() for test in table}}
    return sorted({test for table in NOTES.values() for test in table for file, *names in [test.split(".")]
                   if not texts[file] or any(not re.search(rf"\b(class|def) {name}\(", texts[file]) for name in names)})


def main(package: str, files: list[str]) -> None:
    if lost := nameless():
        raise SystemExit(f"notes.toml names tests that tests/ no longer has: {', '.join(lost)}")
    known = lists(PACKAGES).get(package, {"moved": {}, "left": {}})
    losses.watch()
    before = [*known["moved"], *known["left"]]
    done = {test: new for test, new in known["moved"].items() if not is_there(test) and gone.settled(PACKAGES, OURS, new["tests"])}
    files = sorted({*files, *(test.partition(".")[0] for test in before if is_there(test))})
    if lacking := [file for file in files if not (ROOT / "tests" / f"{file}.py").exists()]:
        raise SystemExit(f"tests/ has no {', '.join(lacking)}")
    tests = literal.every(files, os.environ.get("BTRC_MOVE_STORE") or os.path.expanduser("~/.cache/btrc/store"))
    if lost := [*dropped(package, {test: new for test, new in known["moved"].items() if test not in done}, tests), *strangers(package, known)]:
        raise SystemExit("\n".join([f"{package}: nothing was written, since these tests would be lost:", *lost]))
    seen = {each.name: digest(each) for each in tests}  # now, because `program` adds to what a test uses
    for each in tests:
        if stays := NOTES["stays"].get(each.name):
            each.why.insert(0, stays)
    whole = [each for each in tests if not each.why]
    moved, out = {}, {test.name: test.why[0] for test in tests if test.why and (
        test.name in NOTES["stays"] or test.why[0].startswith(("changes ", "checks something else")))}
    # A test with wrong programs and right ones is in both packages. A package without Library.Core gets errors that one with it doesn't.
    for name, wanted in ((package, (False,)), (f"{package}Errors", (True, True)), (f"{package}ErrorsWithoutCore", (True, False))):
        part = [Literal(each.name, [made for made in each.made if wanted == (
            (True, "Library.Core" in made.stdlib) if made.errors else (False,))]) for each in whole]
        programs, left = agree(name, [each for each in part if each.made], wanted[0], {*known["left"]})
        out |= left
        for new in programs:
            moved.setdefault(new.test, []).append(f"{name} {new.name}")
    moved = {test: names for test, names in moved.items() if test not in out}
    for test, names in others().items():
        if test in {each.name for each in tests}:
            moved[test] = checked(test, names)
            out.pop(test, None)
    save(package, done | {test: {"digest": seen[test], "tests": names} for test, names in moved.items()}, out)
    print(f"{package}: {len(tests)} tests, {len(whole)} literal, {len(moved)} moved")
    for test, why in out.items():
        print(f"  not moved: {test}: {why}")
    if failed := sorted({*known["moved"]} - {*moved} - {*done} - {*NOTES["stays"]}):
        raise SystemExit(f"{package}: {len(failed)} of its tests had moved and don't pass now. They are no longer in tests/packages, and git "
                         f"has their last form: {', '.join(failed)}")


def is_there(test: str) -> bool:
    """Whether tests/ has a Python test."""
    file, kind, name = test.split(".")
    path = ROOT / "tests" / f"{file}.py"
    return path.exists() and re.search(rf"\bclass {kind}\b", text := path.read_text()) is not None and f"def {name}(" in text


def delete(packages: list[str]) -> None:
    """Deletes the Python form of what has moved to these packages, and says which stay and why."""
    known = lists(PACKAGES)
    files = sorted({test.partition(".")[0] for package in packages for test in known[package]["moved"] if is_there(test)})
    with ProcessPoolExecutor(mp_context=get_context("spawn")) as pool:
        now = {test: seen for each in pool.map(digests_of, files) for test, seen in each.items()}
    for package in packages:
        going, why = {}, {}
        for test, new in known[package]["moved"].items():
            if not is_there(test):
                continue
            if test in NOTES["kept"] or test in NOTES["compiled"]:
                why[test] = NOTES["kept"].get(test) or f"it goes once {', '.join(new['tests'])} have passed on {', '.join(NOTES['compiled'][test]['on'])}"
            elif now.get(test) != new["digest"]:
                why[test] = "it isn't what was moved any more: move it again"
            elif missing := [name for name in new["tests"] if not written(*name.split(" "))]:
                why[test] = f"these aren't there: {', '.join(missing)}"
            else:
                going[test] = new["tests"]
        staying, files = gone.delete(ROOT, package, OURS, going)
        why |= dict.fromkeys(staying, "a test in the same module stays")
        gone.forget(PACKAGES, {test for test in known[package]["moved"] if not is_there(test)})
        print(f"{package}: {len(going) - len(staying)} tests deleted in Python, {len(why)} stay there; files that are gone: {', '.join(files) or 'none'}")
        for test, reason in why.items():
            print(f"  {test}: {reason}")


def save(package: str, moved: dict[str, dict], out: dict[str, str]) -> None:
    """Writes the moved.toml of a package."""
    text = ["# The tests in Python that btrc tests have taken the place of, each with a digest of what it was then, and the literal ones that\n"
            "# stay, with the reason. move.py writes this file.\n\n[moved]\n"]
    text += [f"{json.dumps(test)} = {{ digest = {json.dumps(new['digest'])}, tests = {json.dumps(new['tests'])} }}\n" for test, new in moved.items()]
    text += ["\n[left]\n", *(f"{json.dumps(test)} = {json.dumps(' '.join(why.split())[:300], ensure_ascii=False)}\n" for test, why in out.items())]
    OWN.write(PACKAGES / package / "moved.toml", "".join(text))


def by_hand(package: str) -> None:
    """Takes what `[written]` in the package's own notes.toml names into its moved.toml, and builds nothing."""
    if lost := nameless():
        raise SystemExit(f"notes.toml names tests that tests/ no longer has: {', '.join(lost)}")
    known = lists(PACKAGES).get(package, {"moved": {}, "left": {}})
    new = tomllib.loads((PACKAGES / package / "notes.toml").read_text()).get("written", {})
    known["moved"] |= {test: {"digest": text_digest(test), "tests": checked(test, names)} for test, names in new.items()}
    save(package, known["moved"], {test: why for test, why in known["left"].items() if test not in new})
    print(f"{package}: {len(new)} tests written by hand, {len(known['moved'])} moved in all")


def dropped(package: str, moved: dict[str, dict], tests: list[Literal]) -> list[str]:
    """The tests that have moved and can't be moved any more, each with the reason."""
    now = {each.name: each.why for each in tests}
    found = []
    for test in moved:
        if test not in now:
            found.append(f"  {test}: tests/ no longer has it. If it's another one now, take its line out of tests/packages/{package}/moved.toml")
        elif now[test] and test not in NOTES["stays"] and test not in others():
            found.append(f"  {test}: {' '.join(now[test][0].split())[:300]}")
    return found


def strangers(package: str, known: dict[str, dict]) -> list[str]:
    """The test functions that this tool hasn't written and that are in a module that it would write again. Of a test that is left out
    because of one program, the others can be there."""
    ours = {name for each in known["moved"].values() for name in each["tests"]}
    parts = {camel(test.rpartition(".")[2]) for test in known["left"]}
    return [f"  {path.relative_to(ROOT)}: {name} was written by hand. Put it into a module of its own"
            for path in sorted((PACKAGES / package).rglob("*.btrc")) if (text := path.read_text()).startswith(OURS)
            for name in re.findall(r"^@test.* void (\w+)\(", text, re.M) if f"{package} {name}" not in ours and name.rstrip("0123456789") not in parts]


def others() -> dict[str, list[str]]:
    """The tests that notes.toml names for one in Python: what somebody has written, or what runs on the systems for which it only compiles."""
    systems = {path.stem for path in (ROOT / "tests" / "devices").glob("*.py")}
    if unknown := [each for note in NOTES["compiled"].values() for each in note["on"] if each.partition("-")[0] not in systems | {"ipad", "macos"}]:
        raise SystemExit(f"notes.toml names devices that tests/devices doesn't have: {', '.join(unknown)}")
    return NOTES["written"] | {test: note["runs"] for test, note in NOTES["compiled"].items()}


def checked(test: str, names: list[str]) -> list[str]:
    """The names of the tests that stand for `test`, if all are there."""
    if missing := [name for name in names if not written(*name.split(" "))]:
        raise SystemExit(f"{test}: notes.toml names a test that isn't there: {', '.join(missing)}")
    return names


def written(package: str, name: str) -> bool:
    """Whether a package has a test of this name. One of wrong programs has functions without `@test`, or a module of that name."""
    found = rf"^@test.* void {name}\(" if "Errors" not in package else rf"^[^/\n]*\b{name}[0-9]*\("
    return any(re.search(found, file.read_text(), re.M) or "Errors" in package and file.stem == pascal(name)
               for file in (PACKAGES / package).rglob("*.btrc"))


def digest(test: Literal) -> str:
    """The start of a hash of all that a moved test comes from.

    For each program that the Python test builds: its name, its files and the data files beside it, in the order of their names, the
    packages of the standard library and of the corpus that it uses, the errors expected of it, the lines expected on its output and
    on its error output, and its exit code. Then the test's needs and its limit from notes.toml. The path of the temporary folder is
    left out, and so is the library's own code, because a moved test runs again anyway when that changes. A program that gets arguments or
    runs several times has the arguments and the exit code of each run too.

    Whoever changes this list changes every digest. `--changed` then names every test, and either all groups are moved again, or
    the old form is computed once more over today's tests to show which of them are the same.

    A test that looks for a part of the errors, or into the lines, has another one, and so has one that somebody has written anew: the
    hash of its text and of all in its file that is no other test. It starts with an s.
    """
    if test.recorded or test.outputs or test.name in others():
        return text_digest(test.name)
    made = [(each.name, {file: text.replace(each.room or "\0", "") for file, text in each.files.items()}, each.stdlib, each.corpus,
             each.errors, each.printed, each.warned, 0, dict(sorted(each.data.items())),
             *([[(run.arguments, run.code) for run in each.runs]] if not each.isPlain else [])) for each in test.made]
    return hashlib.sha256(repr((made, [NOTES[each].get(test.name) for each in ("needs", "limits")])).encode()).hexdigest()[:16]


def text_digest(test: str) -> str:
    file, kind, name = test.split(".")
    tree = ast.parse((ROOT / "tests" / f"{file}.py").read_text())
    for each in ast.walk(tree):
        if isinstance(each, ast.ClassDef):
            each.body = [part for part in each.body if not getattr(part, "name", "").startswith("test") or (each.name, part.name) == (kind, name)]
    return "s" + hashlib.sha256(ast.dump(tree).encode()).hexdigest()[:15]


def digests_of(file: str) -> dict[str, str]:
    """The digests of the tests of one Python file as it is now. One that can't be moved any more has none."""
    if not (ROOT / "tests" / f"{file}.py").exists():
        return {}
    return {each.name: digest(each) if not each.why or each.name in others() else "" if each.refused else text_digest(each.name)
            for each in literal.every([file])}


def changed() -> int:
    """Names the moved tests whose Python form has changed since. Their packages have to be moved again."""
    old = {test: (package, new["digest"]) for package, each in lists(PACKAGES).items() for test, new in each["moved"].items()
           if is_there(test) or not gone.settled(PACKAGES, OURS, new["tests"])}
    with ProcessPoolExecutor(mp_context=get_context("spawn")) as pool:  # a file for each processor
        now = {test: seen for each in pool.map(digests_of, sorted({test.partition(".")[0] for test in old})) for test, seen in each.items()}
    other = sorted((package, test) for test, (package, seen) in old.items() if now.get(test) != seen)
    for package, test in other:
        print(f"{package}: {test} isn't what was moved. Again: python3 -B tests/packages/move.py {package}")
    print(f"{len(old)} moved tests, {len(other)} changed since")
    return 1 if other else 0


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["--changed"]:
            sys.exit(changed())
        case ["--left", *files]:
            show(files)
        case ["--delete", *packages] if packages:
            delete(packages)
        case ["--written", package]:
            by_hand(package)
        case [package, *files] if not package.startswith("-"):
            main(package, files)
        case _:
            sys.exit(__doc__)
