"""Command line: python3 -m btrc build|run <package> [--jobs N] [--store DIR] [--trace]"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from .build import build


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="btrc", description="Builds a btrc package.")
    parser.add_argument("command", choices=["build", "run"])
    parser.add_argument("package", type=Path, help="the directory that holds package.btrd")
    parser.add_argument("--jobs", type=int, default=os.cpu_count(), help="workers per stage (default: every core)")
    parser.add_argument("--store", type=Path, default=Path.home() / ".cache" / "btrc" / "store",
                        help="the cache directory")
    parser.add_argument("--trace", action="store_true", help="list every unit and whether it ran or came from the cache")
    options = parser.parse_args(arguments)
    result = build(options.package, options.store, options.jobs)
    if options.trace:
        for step in result.steps:
            print(f"{'ran   ' if step.ran else 'cached'}  {step.stage:<8} {step.unit}")
        print(f"{len(result.steps)} units, {len(result.ran())} ran, {result.files_read} files read, "
              f"{result.seconds * 1000:.0f} ms")
    for diagnostic in result.diagnostics:
        print(diagnostic, file=sys.stderr)
    if result.diagnostics:
        return 1
    if options.command == "run" and result.executable is not None:
        sys.stdout.flush()  # the trace comes before the program's own output
        return subprocess.run([str(result.executable)]).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
