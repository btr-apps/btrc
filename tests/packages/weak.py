"""Leaves out one line of the library at a time, and names the lines that no moved test misses.

    python3 -B tests/packages/weak.py <folder> stdlib/Core/Vector.btrc ...

It works in a copy of the repository in that folder. There, each statement of the modules that only does something, and each
`if` that only leaves its block, gets a switch: `if (Weak.keeps(17)) { ... }`. All tests are built once. A first run says which
lines each test reaches, and then each line is left out in turn, for the tests that reach it, until one of them fails. A line
that can't be left out without a compile error keeps no switch, and declarations, `return` and `throw` get none.
A line that no test misses is a hint and not a mistake: it may only make something faster.
"""

from __future__ import annotations

import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARK = "\x1e"
MOST_MEMORY = 6 << 30  # a loop that doesn't end any more may fill memory
DECLARES = re.compile(r"(const |weak |unique )?(var|bool|string|[iuf]\d+|bf16|[A-Z]\w*(\.\w+)*(<.*>)?)(\?|\[\])* \w+( =|;)|var \(")
LEAVES = re.compile(r"\t+(return|throw|break|continue)\b.*;")
KEEPS = re.compile(r"Weak\.keeps\((\d+)\)")
CELLS = 64

WEAK = """//! Weak: which line of the library is left out in this run. Only the copy of weak.py has this module.

import Library.Core.Memory.Memory;
import Library.Core.String;

public class Weak {
	static AtomicCell<i64> off = @cell(i64(0));
	static AtomicCell<i64> notes = @cell(i64(0));
%s
	@noThrow @realtime @send public static bool keeps(i64 number) {
		if (Memory.atomicLoad(Weak.notes, 0) != 0) {
			Weak.note(number);
		}
		return Memory.atomicLoad(Weak.off, 0) != number;
	}

	public static void start(i64 number, bool isNoted) {
		Memory.atomicStore(Weak.off, number, 5);
		Memory.atomicStore(Weak.notes, isNoted ? i64(1) : i64(0), 5);
	}

	@noThrow @realtime @send static void note(i64 number) {
		i64 bit = i64(1) << (number & 31);
		i64 cell = number >> 5;
%s
	}

	public static string seen() {
		Memory.atomicStore(Weak.notes, i64(0), 5);
		return f"%s";
	}
}
"""


def weak_module() -> str:
    cells = range(CELLS)
    note = "\n".join(f"\t\tif (cell == {n}) {{\n\t\t\ti64 now = Memory.atomicLoad(Weak.seen{n}, 0);\n"
                     f'\t\t\t@proven("some thread always gets ahead") while ((now & bit) == 0 && !Memory.atomicCompareExchange(Weak.seen{n}, now, now | bit, 0)) {{\n'
                     f"\t\t\t\tnow = Memory.atomicLoad(Weak.seen{n}, 0);\n\t\t\t}}\n\t\t}}" for n in cells)
    return WEAK % ("\n".join(f"\tstatic AtomicCell<i64> seen{n} = @cell(i64(0));" for n in cells), note,
                   " ".join(f"{{Memory.atomicLoad(Weak.seen{n}, 0)}}" for n in cells))


def switched(text: str, first: int) -> tuple[str, dict[int, str]]:
    """The module with a switch at each line that can go, and the numbers of the switches."""
    lines, found, before = text.split("\n"), {}, "{"
    for at, line in enumerate(lines):
        code = line.split(" // ")[0].rstrip()
        whole = code.strip()
        if not whole or whole.startswith("//"):
            continue
        starts, before = before[-1] in "{};:", whole
        inside = code[len(code) - len(code.lstrip("\t")):]
        if not code.startswith("\t\t") or not starts:
            continue
        indent, number = code[:len(code) - len(inside)], first + len(found)
        if whole.startswith("if (") and whole.endswith(") {") and at + 1 < len(lines) and LEAVES.fullmatch(lines[at + 1].split(" // ")[0].rstrip()):
            lines[at] = f"{indent}if (Weak.keeps({number}) && ({whole[4:-3]})) {{"
        elif whole.endswith(";") and re.match(r"[a-z]", whole) and all(whole.count(a) == whole.count(b) for a, b in ("()", "{}", "[]")) \
                and not re.match(r"(return|throw|break|continue|const|static|case|default|public|private|import|get|set|yield)\b", whole) and not DECLARES.match(whole):
            lines[at] = f"{indent}if (Weak.keeps({number})) {{ {whole} }}"
        else:
            continue
        found[number] = whole
    at = next(at for at, line in enumerate(lines) if line.startswith("import "))
    lines[at] += " import Library.Core.Weak;"
    return "\n".join(lines), found


def without(line: str) -> str:
    """A line without its switch."""
    if found := re.fullmatch(r"(\t+)if \(Weak\.keeps\(\d+\)\) \{ (.*) \}", line):
        return found[1] + found[2]
    return re.sub(r"Weak\.keeps\(\d+\) && \((.*)\)\) \{$", r"\1) {", line)


def engine(copy: Path, *words: str, **more: str) -> str:
    done = subprocess.run([sys.executable, "-B", "-S", "-m", "btrc.cli", *words, "--store", os.environ.get("BTRC_MOVE_STORE") or str(copy.parent / "store")],
                          capture_output=True, text=True, cwd=copy, env={**os.environ, "PYTHONPATH": str(copy / "engine/python"), **more})
    return done.stdout + done.stderr


def settle(copy: Path, modules: list[Path], places: dict[int, tuple[Path, str]], *words: str) -> str:
    """Takes away the switches that the compiler doesn't accept, until it has no error in these modules."""
    while True:
        said = engine(copy, *words)
        wrong = {(Path(name).name, int(line)) for name, line in re.findall(r"^(?:FAILED )?([\w/.-]+\.btrc):(\d+)(?::\d+)?: error", said, re.M)}
        gone = 0
        for file in modules:
            lines = file.read_text().split("\n")
            for name, line in wrong:
                at = line - 1
                while name == file.name and at > 0 and not KEEPS.search(lines[at]) and not lines[at].startswith("\t}"):
                    at -= 1  # an `if` above that ruled something out, or a value that a line above set
                if name == file.name and (number := KEEPS.search(lines[at])):
                    lines[at] = without(lines[at])
                    del places[int(number[1])]
                    gone += 1
            file.write_text("\n".join(lines))
        print(f"  {words[0]}: {len(wrong)} places with errors, {gone} switches less", flush=True)
        if not gone:
            return said


def passes(program: Path, folder: Path, name: str, seconds: float, **more: str) -> bool:
    """Whether a test passes. The judge is the same as in tools/btrc-test/TestRun.btrc."""
    with subprocess.Popen([program, "--records", "--without=Alone", name], cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env={**os.environ, "BTRC_REPORT": "fail", **more}, start_new_session=True,
                          preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_AS, (MOST_MEMORY, MOST_MEMORY))) as ran:
        try:
            output, errors = ran.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            return False
        finally:
            try:
                os.killpg(ran.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    own, *parts = output.decode(errors="replace").split(MARK)
    said: dict = {}
    for part in parts:
        record, _, rest = part.partition("\n")
        own += rest
        try:
            said |= json.loads(record)
        except ValueError:
            return False
    return (ran.returncode == 0 and said.get("ended") == "passed" and ("prints" not in said or lines_of(own) == said["prints"])
            and lines_of(errors.decode(errors="replace")) == said.get("printsErrors", []))


def lines_of(text: str) -> list[str]:
    return text.removesuffix("\n").split("\n") if text else []


def main(folder: str, names: list[str]) -> int:
    copy = Path(folder).resolve()
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(ROOT, copy, symlinks=True, ignore=shutil.ignore_patterns("build", ".git", "__pycache__", "node_modules"))
    (copy / "stdlib/Core/Weak.btrc").write_text(weak_module())
    program = copy / "stdlib/Testing/TestProgram.btrc"
    text = program.read_text()
    first = next(line for line in text.split("\n") if line.startswith("import "))
    begin, end = "\t\tTestRecords.begin(test.fullName, several);\n", '\t\tMap<string, JSONValue> record = {"nanos":'
    assert begin in text and end in text
    text = text.replace(first, f"{first}\nimport Library.Core.Weak;", 1)
    text = text.replace(begin, begin + '\t\tstring seenFile = Env.getOr("BTRC_WEAK_SEEN", "");\n\t\tWeak.start(Env.getOr("BTRC_WEAK", "0").parseI64() || 0, !seenFile.isEmpty);\n', 1)
    text = text.replace(end, '\t\tstring seen = Weak.seen();\n\t\tWeak.start(0, false);\n\t\tif (!seenFile.isEmpty) { File.writeText(seenFile, seen); }\n' + end, 1)
    program.write_text(text)
    modules, places = [copy / name for name in names], {}
    for file in modules:
        text, found = switched(file.read_text(), len(places) + 1)
        places |= {number: (file, what) for number, what in found.items()}
        file.write_text(text)
    whole = len(places)
    if whole >= CELLS * 32:
        raise SystemExit(f"{whole} lines are too many at once: there is room for {CELLS * 32 - 1}")
    settle(copy, modules, places, "check", "stdlib/Core")
    packages = [each for each in tomllib.loads((ROOT / "tests/packages/moved.toml").read_text())["moved"] if (copy / "tests/packages" / each).is_dir()]
    said = settle(copy, modules, places, "test", *(f"tests/packages/{each}" for each in packages), "--all")
    print(f"{whole} lines can go, {len(places)} of them without a compile error. Unchanged: {said.strip().splitlines()[-1]}", flush=True)

    tests: dict[tuple[str, str], tuple[Path, float]] = {}
    seen = copy.parent / f"{copy.name}-seen"
    shutil.rmtree(seen, ignore_errors=True)
    seen.mkdir()
    for package in packages:
        [built] = [each for each in (copy / "tests/packages" / package / "build/bin").glob("*-debug/*") if os.access(each, os.X_OK) and each.is_file() and not each.suffix]
        for line in subprocess.run([built, "--list"], capture_output=True, text=True, check=True).stdout.splitlines():
            test = json.loads(line)
            tests[package, test["test"]] = built, (test.get("limit") or 10000) / 1000
    workers = int(os.environ.get("BTRC_WEAK_JOBS", 0)) or os.cpu_count() or 4
    reached: dict[int, list[tuple[str, str]]] = {number: [] for number in places}
    with ThreadPoolExecutor(workers) as pool:
        def look(each: tuple[str, str]) -> tuple[tuple[str, str], bool]:
            built, limit = tests[each]
            return each, passes(built, copy / "tests/packages" / each[0], each[1], 3 * limit, BTRC_WEAK_SEEN=str(seen / "_".join(each)))
        left_out = 0
        for each, is_good in pool.map(look, tests):
            if not is_good or not (seen / "_".join(each)).exists():
                left_out += 1
                continue
            cells = [int(cell) for cell in (seen / "_".join(each)).read_text().split()]
            for number in places:
                if cells[number >> 5] >> (number & 31) & 1:
                    reached[number].append(each)
        print(f"{len(tests)} tests, {left_out} of them left out, since they fail or run nowhere here", flush=True)

        def miss(number: int) -> tuple[int, tuple[str, str] | None]:
            for each in sorted(reached[number], key=lambda each: sum(1 for one in reached.values() if each in one) if len(reached[number]) < 40 else 0):
                built, limit = tests[each]
                if not passes(built, copy / "tests/packages" / each[0], each[1], limit, BTRC_WEAK=str(number)):
                    return number, each
            return number, None
        noticed, unnoticed = 0, []
        for number, test in pool.map(miss, [each for each in places if reached[each]]):
            noticed, _ = noticed + (test is not None), unnoticed.append(number) if test is None else None
    for title, numbers in (("no test reaches", [each for each in places if not reached[each]]), ("no test misses", unnoticed)):
        for number in numbers:
            file, what = places[number]
            line = next(at for at, text in enumerate(file.read_text().split("\n"), 1) if f"Weak.keeps({number})" in text)
            print(f"{title}: {file.relative_to(copy)}:{line}: {what}" + (f" ({len(reached[number])} tests reach it)" if reached[number] else ""))
    print(f"{len(places)} lines left out in turn: a test missed {noticed}, none missed {len(unnoticed)}, and none reaches {len(places) - noticed - len(unnoticed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
