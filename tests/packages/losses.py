"""Looks for checks that a test lost when it moved. Both ways are for the time before its Python form is deleted.

    python3 -B tests/packages/losses.py count [package ...]
    python3 -B tests/packages/losses.py change <folder> [package ...]

`count` runs each Python form in place of its builds, like literal.py, and notes every comparison that it makes, in its loops and
subtests too. Beside that it counts what the text of the moved form expects, and it lists each test where that is less. A test whose
Python form is gone isn't counted, and neither is one that somebody has written anew.

`change` makes a copy of the repository in the folder, changes one expected value after another there, and runs the moved tests
with it: another character, one line less, one line more, another exit code, another message, column or code of an error, and no
comment at all. It lists each change that a test passes with, because nothing compares that value.
"""

from __future__ import annotations

import collections
import inspect
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

import literal
from literal import ROOT
from own import Own, lists

PACKAGES = ROOT / "tests" / "packages"
STRING = r'"(?:[^"\\]|\\.)*"'
COMMENT = re.compile(r"\b(\d+): error (E\d{4}): ")
KINDS = ("errors", "lines", "error lines", "exit codes", "other checks", "further starts")
READS = tuple(f"{ROOT}/{each}/" for each in ("stdlib", "spec", "tests/corpus", "engine", "tools"))
EVENTS: list[tuple[int, str, object]] = []  # each comparison of a test: the program's number, what is compared, and with what
OTHER: list[str] = []  # each check of a test that compares nothing of a program


def number(made: literal.Made) -> int:
    return next((at for at, each in enumerate(literal.NOW.made) if each is made), -1)


def noting(kind: type, method: str, what) -> None:
    """Replaces a method of a stand-in with one that notes the comparison too."""
    real = getattr(kind, method)

    def noted(self, *arguments):
        if name := what(self):
            value = arguments[0] if arguments else ()
            EVENTS.append((number(self.made), name, int(value) if isinstance(value, int) else tuple(map(str, value))))
        return real(self, *arguments)
    setattr(kind, method, noted)


def recorded(value) -> bool:
    """Whether a value has the compiler's own errors in it, or a part of them. A moved test compares all of these."""
    if not literal.NOW.recorded or isinstance(value, (literal.Errors, literal.Lines, literal.Output)):  # a stand-in refuses to be looked at
        return False
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(map(recorded, value))
    return isinstance(value, str) and any(each in value or len(value) > 4 and value in each for each in literal.NOW.recorded)


def checking(name: str) -> None:
    """Replaces a check of `unittest` with one that notes which values it compares with nothing of a program."""
    real = getattr(unittest.TestCase, name)

    def check(self, *arguments, **options):
        before, check.inside = len(EVENTS), check.inside + 1
        try:
            return real(self, *arguments, **options)
        finally:
            check.inside -= 1
            values = max((len(each) for each in arguments[:2] if isinstance(each, tuple)), default=1)
            isProgram = bool(arguments) and type(arguments[0]) is str and arguments[0] in literal.PROGRAMS or (
                name == "assertIsNone" and arguments[0] is None and bool(literal.NOW.recorded))  # what the compiler refuses has no program
            if not check.inside and not isProgram and not recorded(arguments[:3]) and len(set(EVENTS[before:])) < values:
                caller = next(each for each in inspect.stack(0)[1:] if "unittest" not in each.filename and each.filename != __file__)
                OTHER.append(f"{Path(caller.filename).name}:{caller.lineno} {name}({', '.join(repr(each)[:60] for each in arguments[:2])})")
    check.inside = 0
    setattr(unittest.TestCase, name, check)


def opened(event: str, arguments: tuple) -> None:
    """Notes the sources of btrc that a test reads itself, such as an enum whose values it checks: a moved test has what was there then."""
    if event != "open" or not isinstance(arguments[0], str) or not arguments[0].startswith(READS):
        return
    frame = sys._getframe(1)
    while frame:
        if frame.f_code.co_name in ("sources", "note", "started", "<module>") or frame.f_code.co_filename.endswith(("shutil.py", "manifests.py")):
            return
        if frame.f_code.co_name == "read" and frame.f_globals is vars(literal):
            OTHER.append(f"reads {os.path.relpath(arguments[0], ROOT)}")
            return
        frame = frame.f_back


def watch() -> dict[str, collections.Counter]:
    """From now on `literal.every` counts too. Returns where it puts the values that each test compares."""
    noting(literal.Errors, "__eq__", lambda _: "errors")
    noting(literal.Errors, "__bool__", lambda _: "errors")
    noting(literal.Lines, "__eq__", lambda lines: "error lines" if lines.isError else "lines")
    noting(literal.Output, "__bool__", lambda output: "error lines" if output.isError else "")
    noting(literal.Code, "__eq__", lambda _: "exit codes")
    for name in dir(unittest.TestCase):
        if name.startswith("assert"):
            checking(name)
    sys.addaudithook(opened)
    counts, read, started = {}, literal.read, literal.started

    def start(*arguments, **options):
        done = started(*arguments, **options)
        if isinstance(done.returncode, literal.Code):  # and no real one
            EVENTS.append((number(done.returncode.made), "start", len(EVENTS)))
        return done

    def reading(test):
        EVENTS.clear(), OTHER.clear()
        found = read(test)
        count = counts[found.name] = collections.Counter({"other checks": len(OTHER)})
        for _, what, value in set(EVENTS):
            count["exit codes" if what == "exit codes" else what] += len(value) if isinstance(value, tuple) else 1
        count["further starts"] = count.pop("start", 0) - len({program for program, what, _ in EVENTS if what == "start"})
        # What a test works out from the real output of its program, the moved one compares with the whole output.
        others = [each for each in OTHER if each.startswith("reads ") or not found.outputs]
        if others and found.name not in literal.NOTES["seen"]:
            found.why += [f"checks something else: {each}" for each in others]
        return found
    literal.started, literal.read = start, reading
    return counts


def expected(moved: dict[str, dict[str, list[str]]]) -> tuple[dict[str, collections.Counter], dict[Path, tuple[int, list[str]]]]:
    """What the text of each moved test expects, and for each module of wrong programs its number of errors and its tests."""
    now, wrong, texts = collections.defaultdict(collections.Counter), {}, {}
    for test, forms in ((test, forms) for tests in moved.values() for test, forms in tests.items()):
        for package, name in map(str.split, forms):
            if package not in texts:
                texts[package] = {path: path.read_text() for path in sorted((PACKAGES / package).rglob("*.btrc")) if "build" not in path.parts}
            places = [(path, found) for path, text in texts[package].items()
                      if (found := re.search(rf"(^@test(?:\([^)]*\))? )?[\w<>?]+ {name}\(", text, re.M)) and "//! Moved" in text[:12]]
            places = [each for each in places if test.rpartition(".")[0] in texts[package][each[0]].split("\n")[0]] or places
            if len(places) != 1:
                raise SystemExit(f"{test}: {len(places)} functions of {package} are called {name}")
            path, found = places[0]
            if not found[1]:
                wrong.setdefault(path, []).append(test)
                continue
            body = texts[package][path][found.end():].partition("\n}")[0]
            for what, call in (("lines", "prints"), ("error lines", "printsErrors")):
                if values := re.search(rf"\n\tTest\.{call}\(\[((?:\s*{STRING},?)*)\s*\]\);", body):
                    now[test][what] += len(re.findall(STRING, values[1]))
                elif call == "prints":
                    raise SystemExit(f"{path}: {name} doesn't say what it prints")
            now[test]["exit codes"] += 1
    return now, {path: (sum(len(COMMENT.findall(line.partition("// ")[2])) for file in (path.parent.rglob("*.btrc") if path.name == "Program.btrc" else [path])
                                for line in file.read_text().split("\n")), tests) for path, tests in wrong.items()}


def together(wrong: dict[Path, tuple[int, list[str]]]) -> list[tuple[int, list[str], set[str]]]:
    """The modules of wrong programs that have tests in common, and those tests: a test can have programs in several."""
    groups: list[tuple[int, list[str], set[str]]] = []
    for path, (errors, tests) in wrong.items():
        mine, names, all_tests = errors, [str(path.relative_to(PACKAGES))], {*tests}
        for each in [each for each in groups if each[2] & all_tests]:
            groups.remove(each)
            mine, names, all_tests = mine + each[0], each[1] + names, all_tests | each[2]
        groups.append((mine, names, all_tests))
    return groups


def count(moved: dict[str, dict[str, list[str]]]) -> int:
    before = watch()
    moved = {package: kept for package, tests in moved.items()
             if (kept := {test: new for test, new in tests.items() if literal.is_there(test) and test not in literal.NOTES["written"]})}
    names = {test for tests in moved.values() for test in tests}
    forms = {each.name: each for each in literal.every(sorted({test.partition(".")[0] for test in names})) if each.name in names}
    now, wrong = expected(moved)
    less = [f"{test}: isn't literal any more: {'; '.join(each.why)[:300]}" for test, each in forms.items() if each.why]
    less += [f"{test}: isn't in its file any more" for test in sorted(names - forms.keys())]
    for test, asserted in before.items():
        less += [f"{test}: {asserted[what]} {what} in Python, {now[test][what]} in btrc" for what in KINDS[1:]
                 if test in names and asserted[what] > now[test][what] and (what != "other checks" or test not in literal.NOTES["seen"])]
    for errors, paths, tests in together(wrong):
        if (asserted := sum(before[test]["errors"] for test in tests & before.keys())) > errors:  # it can have those of a test that is gone
            less.append(f"{', '.join(paths)}: {asserted} errors in Python, {errors} in btrc: {', '.join(sorted(tests))}")
    print("\n".join(less))
    print(f"\n{'package':14}{'tests':>6}" + "".join(f"{what:>22}" for what in KINDS) + "    (in Python / in btrc)")
    totals = collections.Counter()
    for package, tests in sorted(moved.items()):
        old = sum((before[test] for test in tests if test in before), collections.Counter())
        new = sum((now[test] for test in tests), collections.Counter())
        new["errors"] = sum(errors for path, (errors, _) in wrong.items() if path.relative_to(PACKAGES).parts[0].startswith(f"{package}Errors"))
        totals += collections.Counter({"tests": len(tests)}) + collections.Counter({f"old {what}": old[what] for what in KINDS})
        totals += collections.Counter({f"new {what}": new[what] for what in KINDS})
        print(f"{package:14}{len(tests):6}" + "".join(f"{f'{old[what]} / {new[what]}':>22}" for what in KINDS))
    print(f"{'all':14}{totals['tests']:6}" + "".join(f"{f'{totals[f'old {what}']} / {totals[f'new {what}']}':>22}" for what in KINDS))
    print(f"{len(less)} tests or modules expect less in btrc")
    return 1 if less else 0


# In the copy, Library.Testing.Test changes one of the values that a test gives it. A test without that value ends at once.
CHANGE = """	/// The lines of `prints` or `printsErrors` with the change that BTRC_CHANGE names: a function, a line, and what happens to it.
	private static Vector<string> changed(string function, Vector<string> lines) {
		Vector<string> words = Env.getOr("BTRC_CHANGE", "none 0 none").split(" ");
		if (words[0] != function) {
			return lines;
		}
		if (words[2] == "more") {
			lines.push("one line more");
			return lines;
		}
		i64 at = words[1].parseI64() || 0;
		if (at >= lines.length) {
			throw TestNeedError(TestNeed.Network);
		}
		if (words[2] == "less") {
			lines.removeAt(at);
		} else {
			string line = lines[at];
			lines[at] = line.contains("1") ? line.replace("1", "2") : line.contains("0") ? line.replace("0", "1") : f"{line}1";
		}
		return lines;
	}

"""


def run(copy: Path, packages: list[str], names: list[str], **more: str) -> tuple[list[list[str]], str]:
    """Runs tests of the copy. Returns the lines of their results, and the last line of the runner."""
    results = copy / "results.txt"
    Own(copy).remove(results)
    done = subprocess.run([sys.executable, "-B", "-S", "-m", "btrc.cli", "test", *(str(copy / "tests/packages" / each) for each in packages), *names,
                           "--all", "--results", str(results), "--store", os.environ.get("BTRC_MOVE_STORE") or str(copy.parent / "store")],
                          capture_output=True, text=True, cwd=copy, env={**os.environ, "PYTHONPATH": str(copy / "engine/python"), **more})
    if not results.exists():
        raise SystemExit(done.stdout + done.stderr)
    return [line.split("\t") for line in results.read_text().splitlines()], (done.stdout.splitlines() or [""])[-1]


def wrong_packages(copy: Path, moved: dict[str, dict[str, list[str]]]) -> list[str]:
    return sorted(each.name for each in (copy / "tests/packages").iterdir() if any(each.name in (f"{one}Errors", f"{one}ErrorsWithoutCore") for one in moved))


def change(folder: str, moved: dict[str, dict[str, list[str]]]) -> int:
    own = Own.copied(ROOT, Path(folder))
    copy = own.folder
    test = copy / "stdlib/Testing/Test.btrc"
    text = test.read_text().replace("\t/// Says that the test can only run where", CHANGE + "\t/// Says that the test can only run where", 1)
    for call in ("prints", "printsErrors"):
        text = text.replace(f'"{call}": JSONValue.Array(lines.map(', f'"{call}": JSONValue.Array(Test.changed("{call}", lines).map(', 1)
    own.write(test, text)
    right = [each for each in moved if (copy / "tests/packages" / each).is_dir()]
    lines: dict[str, collections.Counter] = {"prints": collections.Counter(), "printsErrors": collections.Counter()}
    codes, homes = [], collections.defaultdict(set)  # tests whose exit code counts, and the packages that have a test of a name
    for file in (path for each in right for path in (copy / "tests/packages" / each).rglob("*.btrc")):
        for name, body in re.findall(r"^@test(?:\([^)]*\))? void (\w+)\(\) \{\n(.*?)\n?\}$", file.read_text(), re.M | re.S):
            homes[name].add(file.relative_to(copy / "tests/packages").parts[0])
            for call in lines:
                for values in re.findall(rf"Test\.{call}\(\[((?:\s*{STRING},?)*)\s*\]\);", body):
                    lines[call][name] = max(lines[call][name], len(re.findall(STRING, values)))
            if "Program(), i32(0));" in body:
                codes.append(name)
    results, last = run(copy, [*right, *wrong_packages(copy, moved)], [])
    failing = {each[2].rpartition(".")[2] for each in results if each[0] == "FAILED"}  # they say nothing about a change
    for tests in lines.values():
        for name in failing & set(tests):
            del tests[name]
    codes = [name for name in codes if name not in failing]
    unnoticed, changes = [], 0
    print(f"without a change: {last}; {len(failing)} leave the search", *sorted(f"  {each[2]}: {each[-1]}" for each in results if each[0] == "FAILED"), sep="\n", flush=True)
    for call, tests in lines.items():
        for at, how in [(0, "more"), *((at, how) for at in range(max(tests.values(), default=0)) for how in ("other", "less"))]:
            names = [name for name, length in tests.items() if how == "more" or length > at]
            if not names:
                continue
            results, last = run(copy, sorted(set().union(*(homes[name] for name in names))), names, BTRC_CHANGE=f"{call} {at} {how}")
            failed = [each for each in results if each[0] == "FAILED"]
            passed = [each[2] for each in results if each[0] == "passed" and (call == "prints" or each[2].rpartition(".")[2] in names)]
            changes += len(failed)
            unnoticed += [f"{each}: {call}, line {at + 1}, {how}" for each in passed]
            print(f"{call} line {at + 1} {how}: {len(failed)} noticed, {len(passed)} not ({last})", flush=True)
    own.write(test, (ROOT / "stdlib/Testing/Test.btrc").read_text())
    for file in (path for each in right for path in (copy / "tests/packages" / each).rglob("*.btrc")):
        own.write(file, file.read_text().replace("Program(), i32(0));", "Program(), i32(1));"))
    if codes:
        results, last = run(copy, right, codes)
        passed = [each[2] for each in results if each[0] == "passed" and each[2].rpartition(".")[2] in codes]
        changes, unnoticed = changes + len(codes) - len(passed), unnoticed + [f"{each}: the exit code" for each in passed]
        print(f"another exit code: {len(codes) - len(passed)} noticed, {len(passed)} not ({last})", flush=True)
    wrong = wrong_packages(copy, moved)
    texts = {file: file.read_text() for each in wrong for file in (copy / "tests/packages" / each).rglob("*.btrc")}
    most = max((len(COMMENT.findall(line)) for text in texts.values() for line in text.split("\n")), default=0)
    ways = {"message": lambda found: f"{found[0]}not ", "column": lambda found: found[0].replace(found[1], f"{int(found[1]) + 1}", 1),
            "code": lambda found: found[0].replace(found[2], "E9999"), "comment": None, "other comment": None}
    for at in range(most):  # the comments of one line are changed one after another
        for way, new in ways.items():
            places, seen = set(), 0  # half of the comments go, then the other half: a package without any has no wrong programs
            for file, text in texts.items():
                out = text.split("\n")
                for number_, line in enumerate(out):
                    found = list(COMMENT.finditer(line))
                    if len(found) <= at or not new and len(found) > 1:
                        continue
                    seen += 1
                    if not new and seen % 2 == (way == "comment"):
                        continue
                    here = found[at]
                    out[number_] = line[:here.start()].rstrip().removesuffix("//").rstrip() if not new else (
                        line[:here.start()] + new(here) + line[here.end():])
                    places.add(f"{file.relative_to(copy / 'tests/packages')}:{number_ + 1}")
                own.write(file, "\n".join(out))
            results, last = run(copy, wrong, [])
            rows = [Path(each[2].partition(" ")[0]).name + "/" + each[2].partition(" ")[2] for each in results if each[0] == "FAILED"]
            # A package that loses its only comment has no wrong programs any more, so its build fails as a whole.
            failed = {*rows, *(place for place in places if f"{place.partition('/')[0]}/" in rows)}
            changes, passed = changes + len(places & failed), sorted(places - failed)
            unnoticed += [f"{each}: another {way}" for each in passed]
            print(f"error {at + 1} of a line, {way}: {len(places & failed)} noticed, {len(passed)} not ({last})", flush=True)
    print("\n".join(unnoticed))
    print(f"{changes} changed values noticed, {len(unnoticed)} not")
    return 1 if unnoticed else 0


if __name__ == "__main__":
    all_moved = {package: {test: new["tests"] for test, new in each["moved"].items()} for package, each in lists(PACKAGES).items()}
    chosen = sys.argv[3 if sys.argv[1] == "change" else 2:]
    of = {package: tests for package, tests in all_moved.items() if tests and (not chosen or package in chosen)}
    sys.exit(count(of) if sys.argv[1] == "count" else change(sys.argv[2], of))
