"""Builds a generated package and prints how long each kind of build takes.

From the repository root, with nothing else running:
    nix develop -c python3 tests/benchmark.py --modules 40 --functions 25 --jobs 1 4 10
    nix develop -c python3 tests/benchmark.py --limits

--limits runs the workload that limits.toml names, prints it against the [speed] limits with the
machine's load, and fails if a number is over its limit. It also builds a package of the same size that uses
Library.Core, as programs do, and prints its numbers, which have no limits yet.

Each function loops, does wrapping arithmetic and calls the function before it, and the first
function of each module calls into the module before, so checks read other modules' declarations
the way real code does. The workload's size is an input, never a constant here.
"""

import argparse
import os
import shutil
import statistics
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def write_package(root: Path, modules: int, functions: int) -> Path:
    package = root / "Generated"
    package.mkdir(parents=True)
    (package / "btrc.toml").write_text(manifest("Generated"))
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


def write_realistic_package(root: Path, modules: int, functions: int) -> Path:
    """A realistic workload with prelude types (string, Vector, Map), interfaces, generic classes,
    properties, operators, @inline accessors, and private helpers across modules."""
    shutil.copytree(ROOT / "stdlib" / "Core", root / "Core", ignore=shutil.ignore_patterns("build"))
    package = root / "Realistic"
    package.mkdir(parents=True)
    (package / "btrc.toml").write_text(manifest("Realistic", folders={"Library.Core": "../Core"}))
    for module in range(modules):
        lines = [f"import Realistic.Module{module - 1};", ""] if module else []
        lines += [
            f"public interface IStep{module} {{", "\ti64 score { get; }", "\ti64 compute(i64 x);", "}", "",
            f"public class Box{module}<T> implements IStep{module} {{",
            "\tprivate T item;", "\tprivate i64 bias = 1;",
            f"\tpublic Box{module}(T item) {{ self.item = item; }}",
            "\t@inline public T value { get => self.item; }",
            "\tprivate i64 hidden(i64 x) { return x + self.bias; }",
            "\tpublic i64 score { get => self.bias; }",
            "\tpublic i64 compute(i64 x) { return self.hidden(x) + 1; }",
            f"\tpublic i64 operator +(Box{module}<T> other) {{ return self.score + other.score; }}",
            "}", "",
        ]
        for fn in range(functions):
            call = f"m{module}f{fn - 1}(x)" if fn else (f"m{module - 1}f{functions - 1}(x)" if module else "x")
            prev = f"\tBox{module - 1}<i64> p = Box{module - 1}<i64>(x);\n" if module else ""
            prev_val = " + p.value" if module else ""
            lines += [f"public i64 m{module}f{fn}(i64 x = 1) {{",
                      f"\tBox{module}<i64> b = Box{module}<i64>(x);",
                      f"\tIStep{module} step = b;",
                      *(prev.splitlines()),
                      f"\tVector<i64> xs = [b.value, {fn}];",
                      f"\treturn step.compute(xs[0] + xs.length) + step.score + (b + b){prev_val} + {call};", "}", ""]
        if module == modules - 1:
            lines += ["void main() {",
                      f'\tMap<string, i64> totals = {{"a": m{module}f{functions - 1}(1)}};',
                      f'\tstring label = f"done={{totals["a"] || 0}}";',
                      "\tConsole.print(label);", "}", ""]
        (package / f"Module{module}.btrc").write_text("\n".join(lines))
    return package


def timed(package: Path, store: Path, jobs: int):
    result = build(package, store, jobs=jobs)
    assert not result.diagnostics, result.diagnostics[:3]
    return result


def measure(modules: int, functions: int, jobs: int, repeat: int, realistic: bool = False) -> dict[str, list]:
    """Builds the workload `repeat` times, each from nothing: a first build, a build that changes
    nothing, and a build after one function body changes (plus a private helper edit when realistic)."""
    runs = {"cold": [], "no-op": [], "body edit": [], **({"priv edit": []} if realistic else {})}
    for _ in range(repeat):
        with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
            package = (write_realistic_package if realistic else write_package)(Path(directory), modules, functions)
            store = Path(directory) / "store"
            runs["cold"].append(timed(package, store, jobs))
            runs["no-op"].append(timed(package, store, jobs))
            path = package / "Module0.btrc"
            text = path.read_text()
            old, new = ("b.value, 0", "b.value, 7") if realistic else ("i * 0", "i * 7")
            assert old in text
            path.write_text(text.replace(old, new, 1))
            runs["body edit"].append(timed(package, store, jobs))
            if realistic:
                text = path.read_text()
                assert "x + self.bias;" in text
                path.write_text(text.replace(
                    "\tprivate i64 hidden(i64 x) { return x + self.bias; }",
                    "\tprivate i64 extra(i64 x) { return x + 2; }\n"
                    "\tprivate i64 hidden(i64 x) { return self.extra(x) + self.bias; }", 1))
                runs["priv edit"].append(timed(package, store, jobs))
    return runs


def milliseconds(results: list) -> float:
    return statistics.median(result.seconds for result in results) * 1000


def best(results: list) -> float:
    """The fastest run in milliseconds: what the build costs once the machine's other work is out of
    the way, which is what a limit is about."""
    return min(result.seconds for result in results) * 1000


def limits(repeat: int) -> int:
    """Prints the workload that limits.toml names against its [speed] limits. Returns how many
    numbers are over their limit."""
    speed = tomllib.loads((ROOT / "limits.toml").read_text())["speed"]
    one = measure(speed["modules"], speed["functions"], 1, repeat)
    many = measure(speed["modules"], speed["functions"], speed["jobs"], repeat)
    cold = best(many["cold"])
    core = measure(speed["modules"], speed["functions"], speed["jobs"], repeat, realistic=True)
    rows = [("no-op", best(many["no-op"]), "ms", speed["noop_ms"]),
            ("body edit", best(many["body edit"]), "ms", speed["edit_ms"]),
            ("cold", cold, "ms", speed["cold_ms"]),
            ("speedup", best(one["cold"]) / cold, "x", speed["speedup"]),
            *((f"{name}, Core", best(core[name]), "ms", None) for name in ("no-op", "body edit", "cold"))]
    print(f"{speed['modules']} modules of {speed['functions']} functions, {speed['jobs']} jobs, best of {repeat}. "
          f"Limits are for {speed['machine']}. Load: {os.getloadavg()[0]:.1f}")
    over = 0
    for name, now, measure_in, limit in rows:
        is_over = limit is not None and (now < limit if name == "speedup" else now > limit)
        over += is_over
        said = "no limit" if limit is None else f"limit {limit:<7}{'OVER THE LIMIT' if is_over else ''}"
        print(f"{name:<16}{now:9.1f} {measure_in:<3} {said}")
    return over


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limits", action="store_true", help="run limits.toml's workload against its limits")
    parser.add_argument("--modules", type=int)
    parser.add_argument("--functions", type=int, help="functions per module")
    parser.add_argument("--jobs", type=int, nargs="+")
    parser.add_argument("--repeat", type=int, help="builds of each kind: 3, or 5 with --limits")
    parser.add_argument("--realistic", action="store_true", help="include prelude, classes, generics, properties, ops")
    options = parser.parse_args()
    if options.limits:
        sys.exit(1 if limits(options.repeat or 5) else 0)
    if not (options.modules and options.functions and options.jobs):
        parser.error("give --modules, --functions and --jobs, or --limits")
    for jobs in options.jobs:
        runs = measure(options.modules, options.functions, jobs, options.repeat or 3, options.realistic)
        for name, results in runs.items():
            print(f"jobs={jobs:<3} {name:<9} {milliseconds(results):8.1f} ms  "
                  f"{len(results[0].ran()):5} ran  {results[0].in_workers:5} in workers")


if __name__ == "__main__":
    main()
