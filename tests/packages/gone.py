"""Deletes the Python form of tests that have moved: `move.py --delete <Package> ...`.

A test goes if its text is what was moved, all that stands for it is in the package, and `[kept]` in notes.toml doesn't name it. What only
it used goes with it: methods, functions, programs, imports, and the file if it has no test left and no other file imports it. moved.toml
keeps the test's name. Its modules in btrc are nobody's copy then: they get the words of the Python class in place of the line that says
where they came from, and `move.py` doesn't write them again.

Running it twice does nothing more, so whoever has a conflict takes their own side and runs it again.
"""

from __future__ import annotations

import ast
import re
import textwrap
import unittest
from pathlib import Path

from own import Own, lists

UNITTEST = {*dir(unittest.TestCase), "load_tests", "setUpModule", "tearDownModule"}
NAMED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def names_of(each: ast.stmt) -> set[str]:
    """What a statement of a module or a class gives a name to, if that is all that it does."""
    if isinstance(each, NAMED):
        return {each.name}
    if isinstance(each, ast.Import | ast.ImportFrom):
        return {(alias.asname or alias.name).partition(".")[0] for alias in each.names}
    targets = each.targets if isinstance(each, ast.Assign) else [each.target] if isinstance(each, ast.AnnAssign) else []
    return {one.id for one in targets if isinstance(one, ast.Name)} if all(isinstance(one, ast.Name) for one in targets) else set()


def used(text: str) -> set[str]:
    """Every word of a text, since a name can also be in a string, such as the parameter of `getattr` or of a patch."""
    return set(re.findall(r"\w+", text))


class Source:
    """A Python file, from which statements are taken out with the comments right above them."""

    def __init__(self, path: Path):
        self.path, self.lines = path, path.read_text().splitlines()
        self.read()

    def read(self):
        self.tree = ast.parse("\n".join(self.lines) + "\n")

    def span(self, each: ast.stmt) -> tuple[int, int]:
        """The first line of a statement, counted from 0, and the one after its last."""
        first = min([each.lineno, *(one.lineno for one in getattr(each, "decorator_list", []))]) - 1
        while first and self.lines[first - 1].strip().startswith("#") and not self.lines[first - 1].startswith("#!"):
            first -= 1
        return first, each.end_lineno

    def without(self, statements: list[ast.stmt]) -> None:
        """Takes statements out, and leaves as many empty lines there as were on the side that had more."""
        ends = {id(kind.body[-1]): kind for kind in self.tree.body if isinstance(kind, ast.ClassDef)
                and all(each in statements or isinstance(each, ast.Expr) for each in kind.body)}  # of a class that is empty then
        for each in sorted(statements, key=self.span, reverse=True):
            first, last = self.span(each)
            self.lines[first:last] = ["    pass"] if id(each) in ends else []
            if id(each) in ends:
                continue
            before = next((number for number in range(first) if self.lines[first - 1 - number].strip()), first)
            after = next((number for number in range(len(self.lines) - first) if self.lines[first + number].strip()), 0)
            isFirst = before == 0 and first > 0 and self.lines[first - 1].endswith(":")
            self.lines[first - before:first + after] = [""] * (0 if isFirst else max(before, after))
        while self.lines and not self.lines[-1].strip():
            self.lines.pop()
        self.read()

    def imports(self, names: set[str]) -> None:
        """Takes names out of the imports."""
        for each in reversed([one for one in ast.walk(self.tree) if isinstance(one, ast.Import | ast.ImportFrom)]):
            left = [alias for alias in each.names if (alias.asname or alias.name).partition(".")[0] not in names]
            if len(left) == len(each.names) or not left:
                continue
            note = re.search(r"  # noqa.*$", self.lines[each.lineno - 1])
            each.names = left
            start = self.lines[each.lineno - 1][:each.col_offset]
            text = textwrap.wrap(ast.unparse(each), 116, subsequent_indent="\0") if len(ast.unparse(each)) > 116 else [ast.unparse(each)]
            if len(text) > 1:
                head, _, rest = ast.unparse(each).partition(" import ")
                text = [f"{head} import (", *textwrap.wrap(rest + ",", 112, initial_indent="    ", subsequent_indent="    "), ")"]
            self.lines[each.lineno - 1:each.end_lineno] = [start + text[0] + (note[0] if note else ""), *(start + one for one in text[1:])]
        self.read()


def prune(root: Path, source: Source, others: str) -> None:
    """Takes out what nothing uses any more: neither the file itself nor `others`, the text of the files that import it."""
    elsewhere = used(others)
    while True:
        text = "\n".join(source.lines)
        words = re.findall(r"\w+", text)
        count = {word: words.count(word) for word in set(words)}
        dead, imports = [], set()
        for body, isClass in [(source.tree.body, False), *((kind.body, True) for kind in source.tree.body if isinstance(kind, ast.ClassDef))]:
            for each in body:
                names = names_of(each)
                own = re.findall(r"\w+", "\n".join(source.lines[slice(*source.span(each))]))
                free = {name for name in names if count[name] == own.count(name) and name not in elsewhere}
                if not names or isClass and names & UNITTEST or isinstance(each, ast.FunctionDef) and each.name.startswith("test"):
                    continue
                if isinstance(each, ast.ClassDef) and tests_in(root, source.tree, each):
                    continue
                if isinstance(each, ast.ImportFrom) and each.module == "__future__":
                    continue
                if free == names:
                    dead.append(each)
                elif free and isinstance(each, ast.Import | ast.ImportFrom):
                    imports |= free
        if not dead and not imports:
            return
        dead = [each for each in dead if not any(each in kind.body for kind in dead if isinstance(kind, ast.ClassDef))]
        source.imports(imports) if imports else source.without(dead)


def tests_in(root: Path, tree: ast.Module, kind: ast.ClassDef) -> bool:
    """Whether a class has tests, of its own or of a class that it extends. One that nobody can find has some."""
    if any(isinstance(each, ast.FunctionDef) and each.name.startswith("test") for each in kind.body):
        return True
    for base in map(ast.unparse, kind.bases):
        if base in ("unittest.TestCase", "TestCase", "object"):
            continue
        here = next((each for each in tree.body if isinstance(each, ast.ClassDef) and each.name == base), None)
        if here is None:
            file = next((each.module.rpartition(".")[2] for each in tree.body if isinstance(each, ast.ImportFrom) and each.module
                         and base in names_of(each)), "?")
            path = root / "tests" / f"{file}.py"
            other = ast.parse(path.read_text()) if path.exists() else ast.Module([], [])
            here = next((each for each in other.body if isinstance(each, ast.ClassDef) and each.name == base), None)
            if here is None or tests_in(root, other, here):
                return True
        elif tests_in(root, tree, here):
            return True
    return False


def about(root: Path, test: str) -> str:
    """What the Python file says of a test's class, or else of itself, for the head of its modules."""
    file, kind, _ = test.split(".")
    tree = ast.parse((root / "tests" / f"{file}.py").read_text())
    found = next((ast.get_docstring(each) for each in tree.body if isinstance(each, ast.ClassDef) and each.name == kind), None)
    text = " ".join((found or ast.get_docstring(tree) or f"{kind}.").split("\n\n")[0].split())
    return "\n".join(f"//! {line}" for line in textwrap.wrap(text, 136, break_long_words=False, break_on_hyphens=False))


def said(source: Source, method: ast.FunctionDef) -> list[str]:
    """What the comments above a test and its first text say of it."""
    first = source.span(method)[0]
    above = [line.strip().lstrip("# ") for line in source.lines[first:method.lineno] if line.strip().startswith("#")]
    return above + (ast.get_docstring(method) or "").splitlines()


def tell(folder: Path, name: str, words: list[str]) -> None:
    """Puts these words above the function that stands for a test."""
    package, name = name.split(" ")
    for path in (folder / package).rglob("*.btrc"):
        text = path.read_text() if "build" not in path.parts else ""
        if found := re.search(rf"((?:^//[^\n]*\n)*)((?:^@[^\n]*[)\w] )?[^\n/=]*\b{name}\()", text, re.M):
            comment = "\n".join(line for each in words for line in textwrap.wrap(each, 136, break_long_words=False) or [""])
            before = found[1] if not found[1].startswith("//!") else ""
            at = found.start(2) - len(before)
            Own(folder).write(path, text[:at] + textwrap.indent(comment, "/// ", lambda _: True).replace("/// \n", "///\n") + "\n" + text[at:])
            return


def imported_by(root: Path, file: str) -> str:
    """The text of the files that import a test's file."""
    return "\n".join(text for path in sorted((root / "tests").rglob("*.py")) if path.stem != file and "packages" not in path.parts
                     and re.search(rf"\b{file}\b", text := path.read_text()))


def delete(root: Path, package: str, ours: str, going: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """Deletes the Python form of `going`, tests with the names of what stands for them in btrc. Returns those that stay after all, since a
    module of theirs has a test that stays too, and the files that are gone."""
    entries = {name: test for test, each in lists(root / "tests/packages")[package]["moved"].items() for name in each["tests"]}
    modules: dict[Path, set[str]] = {}
    for name, test in entries.items():
        folder, name = name.split(" ")
        for path in (root / "tests/packages" / folder).rglob("*.btrc"):
            if "build" not in path.parts and (text := path.read_text()).startswith(ours) and re.search(rf"\b{name}\b", text):
                modules.setdefault(path, set()).add(test)
    staying: set[str] = set()
    while more := {test for tests in modules.values() if tests - going.keys() or tests & staying for test in tests & going.keys()} - staying:
        staying |= more
    leaving = [test for test in going if test not in staying]
    words = {path: about(root, next(iter(tests))) for path, tests in modules.items() if tests <= {*leaving}}
    for path, line in words.items():
        text = path.read_text()
        head = re.match(r"(//![^\n]*\n)+", text)[0]
        Own(root / "tests").write(path, line + "\n" + "".join(f"{each}\n" for each in head.splitlines()[1:]) + text[len(head):])
    gone = []
    for file in sorted({test.partition(".")[0] for test in leaving}):
        source, others = Source(root / "tests" / f"{file}.py"), imported_by(root, file)
        mine = {f"{file}.{kind.name}.{each.name}": each for kind in source.tree.body if isinstance(kind, ast.ClassDef)
                for each in kind.body if isinstance(each, ast.FunctionDef)}
        for test in [each for each in leaving if each in mine]:
            if words := said(source, mine[test]):
                tell(root / "tests/packages", going[test][0], words)
        source.without([each for test, each in mine.items() if test in leaving])
        prune(root, source, others)
        hasTests = any(isinstance(kind, ast.ClassDef) and tests_in(root, source.tree, kind) for kind in source.tree.body)
        if hasTests or others:
            Own(root / "tests").write(source.path, "\n".join(source.lines) + "\n")
        else:
            Own(root / "tests").remove(source.path)
            gone.append(file)
    return sorted(staying), gone


def settled(folder: Path, ours: str, names: list[str]) -> bool:
    """Whether what stands for a test is in modules that nobody writes again, so that its Python form isn't needed. A module of wrong
    programs can stand for one with its own name."""
    texts = [[text for path in (folder / name.split(" ")[0]).rglob("*.btrc") if "build" not in path.parts
              and (re.search(rf"\b{name.split(' ')[1]}\b", text := path.read_text()) or path.stem.lower() == name.split(" ")[1].lower())]
             for name in names]
    return all(found and not any(text.startswith(ours) for text in found) for found in texts)


def forget(folder: Path, tests: set[str]) -> None:
    """Takes the lines of these tests out of all notes. The notes of a package go if they say nothing more."""
    for path in [folder / "notes.toml", *folder.glob("*/notes.toml")]:
        lines = [line for line in path.read_text().splitlines(keepends=True) if not (line.startswith('"') and line.split('"')[1] in tests)]
        if path.parent == folder or any(line.strip() and not line.startswith("[") for line in lines):
            Own(folder).write(path, "".join(lines))
        else:
            Own(folder).remove(path)
