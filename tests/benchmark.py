"""Builds a generated package and prints how long each kind of build takes.

From the repository root, with nothing else running:
    nix develop -c python3 tests/benchmark.py --modules 40 --functions 25 --jobs 1 4 10
    nix develop -c python3 tests/benchmark.py --rails

--rails runs the workload rails.toml names, prints it against the [speed] limits with the machine's
load, and fails past a limit. --tally writes the same workload in Tally, the language in
tests/tally, which builds with the mechanisms that are replacing btrc's language half.

Each function loops, does wrapping arithmetic and calls the function before it, and the first
function of each module calls into the module before, so checks read other modules' declarations
the way real code does. The workload's size is an input, never a constant here.
"""

import argparse
import os
import statistics
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compiler" / "python"))

from btrc.build import LANGUAGE, build  # noqa: E402

TALLY = ROOT / "tests" / "tally" / "language"


def write_package(root: Path, modules: int, functions: int) -> Path:
    package = root / "Generated"
    package.mkdir(parents=True)
    (package / "package.btrd").write_text('@version("0.1.0")\npackage Generated;\n')
    for module in range(modules):
        lines = [f"import Generated.Module{module - 1};", ""] if module else []
        for function in range(functions):
            if function:
                call = f"m{module}f{function - 1}(x)"
            elif module:
                call = f"m{module - 1}f{functions - 1}(x)"
            else:
                call = "x"
            lines += [f"public i32 m{module}f{function}(i32 x) {{", "\ti32 total = x;", "\ti32 i = 0;",
                      "\twhile (i < 3) {", f"\t\ttotal = total + i * {function};", "\t\ti = i + 1;", "\t}",
                      f"\treturn total + {call};", "}", ""]
        if module == modules - 1:
            lines += ["void main() {", f"\tConsole.print(m{module}f{functions - 1}(1));", "}", ""]
        (package / f"Module{module}.btrc").write_text("\n".join(lines))
    return package


def write_tally(root: Path, modules: int, functions: int) -> Path:
    """The same package in Tally: the loop is its `count` and the sum its `raise`, both shorthands."""
    package = root / "Generated"
    package.mkdir(parents=True)
    (package / "package.btrd").write_text("package Generated;\n")
    for module in range(modules):
        lines = [f"use Generated.Module{module - 1}", ""] if module else []
        for function in range(functions):
            if function:
                call = f"m{module}f{function - 1}(x)"
            elif module:
                call = f"m{module - 1}f{functions - 1}(x)"
            else:
                call = "x"
            lines += [f"share m{module}f{function}(x: whole) gives whole", "\tlet total: whole = x",
                      "\tcount i from 0 to 2", f"\t\traise total by i * {function}", "\tend",
                      f"\tgive total + {call}", "end", ""]
        if module == modules - 1:
            lines += ["start", f"\tshow m{module}f{functions - 1}(1)", "end", ""]
        (package / f"Module{module}.tally").write_text("\n".join(lines))
    return package


def timed(package: Path, store: Path, jobs: int, language: Path):
    result = build(package, store, jobs=jobs, language=language)
    assert not result.diagnostics, result.diagnostics[:3]
    return result


def measure(modules: int, functions: int, jobs: int, repeat: int, tally: bool) -> dict[str, list]:
    """Builds the workload `repeat` times, each from nothing: a first build, a build that changes
    nothing, and a build after one function body changes."""
    runs = {"cold": [], "no-op": [], "body edit": []}
    write, language, first = write_package, LANGUAGE, "Module0.btrc"
    if tally:
        write, language, first = write_tally, TALLY, "Module0.tally"
    for _ in range(repeat):
        with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
            package = write(Path(directory), modules, functions)
            store = Path(directory) / "store"
            runs["cold"].append(timed(package, store, jobs, language))
            runs["no-op"].append(timed(package, store, jobs, language))
            path = package / first
            text = path.read_text()
            assert "i * 0" in text
            path.write_text(text.replace("i * 0", "i * 7", 1))
            runs["body edit"].append(timed(package, store, jobs, language))
    return runs


def milliseconds(results: list) -> float:
    return statistics.median(result.seconds for result in results) * 1000


def best(results: list) -> float:
    """The fastest run in milliseconds: what the build costs once the machine's other work is out of
    the way, which is what a limit is about."""
    return min(result.seconds for result in results) * 1000


def rails(repeat: int, tally: bool) -> int:
    """Prints the workload rails.toml names against its [speed] limits. Returns how many it is past."""
    speed = tomllib.loads((ROOT / "rails.toml").read_text())["speed"]
    one = measure(speed["modules"], speed["functions"], 1, repeat, tally)
    many = measure(speed["modules"], speed["functions"], speed["jobs"], repeat, tally)
    cold = best(many["cold"])
    rows = [("no-op", best(many["no-op"]), "ms", speed["noop_ms"]),
            ("body edit", best(many["body edit"]), "ms", speed["edit_ms"]),
            ("cold", cold, "ms", speed["cold_ms"]),
            ("speedup", best(one["cold"]) / cold, "x", speed["speedup"])]
    print(f"{speed['modules']} modules of {speed['functions']} functions in {'Tally' if tally else 'btrc'}, "
          f"{speed['jobs']} jobs, best of {repeat}. Limits are for {speed['machine']}. Load: {os.getloadavg()[0]:.1f}")
    past = 0
    for name, now, unit, limit in rows:
        broken = now < limit if name == "speedup" else now > limit
        past += broken
        print(f"{name:<10}{now:9.1f} {unit:<3} limit {limit:<7}{'PAST THE LIMIT' if broken else ''}")
    return past


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rails", action="store_true", help="run rails.toml's workload against its limits")
    parser.add_argument("--modules", type=int)
    parser.add_argument("--functions", type=int, help="functions per module")
    parser.add_argument("--jobs", type=int, nargs="+")
    parser.add_argument("--repeat", type=int, help="builds of each kind: 3, or 5 with --rails")
    parser.add_argument("--tally", action="store_true", help="the workload in Tally, through the new mechanisms")
    options = parser.parse_args()
    if options.rails:
        sys.exit(1 if rails(options.repeat or 5, options.tally) else 0)
    if not (options.modules and options.functions and options.jobs):
        parser.error("give --modules, --functions and --jobs, or --rails")
    for jobs in options.jobs:
        runs = measure(options.modules, options.functions, jobs, options.repeat or 3, options.tally)
        for name, results in runs.items():
            print(f"jobs={jobs:<3} {name:<9} {milliseconds(results):8.1f} ms  "
                  f"{len(results[0].ran()):5} ran  {results[0].in_workers:5} in workers")


if __name__ == "__main__":
    main()
