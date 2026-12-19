"""Builds a generated package and prints how long each kind of build takes.

From the repository root:
    nix develop -c python3 tests/benchmark.py --modules 40 --functions 25 --jobs 1 4 10

Each function loops, does wrapping arithmetic and calls the function before it, and the first
function of each module calls into the module before, so checks read other modules' declarations
the way real code does. The workload's size is an input, never a constant here.
"""

import argparse
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compiler" / "python"))

from btrc.build import build  # noqa: E402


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


def timed(package: Path, store: Path, jobs: int):
    result = build(package, store, jobs=jobs)
    assert not result.diagnostics, result.diagnostics[:3]
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--modules", type=int, required=True)
    parser.add_argument("--functions", type=int, required=True, help="functions per module")
    parser.add_argument("--jobs", type=int, nargs="+", required=True)
    parser.add_argument("--repeat", type=int, default=3)
    options = parser.parse_args()
    for jobs in options.jobs:
        cold, noop, edit = [], [], []
        for _ in range(options.repeat):
            with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
                package = write_package(Path(directory), options.modules, options.functions)
                store = Path(directory) / "store"
                result = timed(package, store, jobs)
                cold.append(result)
                noop.append(timed(package, store, jobs))
                path = package / "Module0.btrc"
                path.write_text(path.read_text().replace("total + i * 0;", "total + i * 7;", 1))
                edit.append(timed(package, store, jobs))
        report = lambda name, results: print(
            f"jobs={jobs:<3} {name:<9} {statistics.median(r.seconds for r in results) * 1000:8.1f} ms  "
            f"{len(results[0].ran()):5} ran  {getattr(results[0], 'in_workers', 0):5} in workers")
        report("cold", cold)
        report("no-op", noop)
        report("body edit", edit)


if __name__ == "__main__":
    main()
