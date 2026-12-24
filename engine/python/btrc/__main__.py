"""Command line: python3 -m btrc build|run <package> [--jobs N] [--store DIR] [--keep-days N]
[--language DIR] [--target NAME] [--profile NAME] [--trace]

The arguments are read by hand: argparse and subprocess would cost more to import than a build that
changes nothing costs in total.
"""

import os
import sys

from .build import LANGUAGE, build

USAGE = """usage: btrc {build,run} <package> [options]

Builds a package, and with `run`, runs the program.

  <package>        the directory that has a package.btrd, or a btrc.toml with [package]
  --jobs N         workers (default: every core)
  --store DIR      the cache directory (default: ~/.cache/btrc/store)
  --keep-days N    how long the cache keeps results no package's last build used (default: 30)
  --language DIR   the btrd files that define the language the package is written in (default: btrc)
  --target NAME    the target to build for (default: the language's @default target)
  --profile NAME   build profile (default, debug, release, live)
  --trace          list every job and whether it ran or came from the cache
"""

OPTIONS = {"--jobs": int, "--store": str, "--keep-days": float, "--language": str, "--target": str, "--profile": str}


def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    if "-h" in arguments or "--help" in arguments:
        print(USAGE, end="")
        return 0
    values = {"--jobs": os.cpu_count() or 1, "--store": os.path.expanduser("~/.cache/btrc/store"), "--keep-days": 30.0,
              "--language": LANGUAGE, "--target": "", "--profile": ""}
    trace, positional, words = False, [], iter(arguments)
    for word in words:
        name, _, value = word.partition("=")
        if word == "--trace":
            trace = True
        elif name in OPTIONS:
            value = value or next(words, "")
            try:
                values[name] = OPTIONS[name](value)
            except ValueError:
                return usage(f"{name} takes a {OPTIONS[name].__name__}, not {value!r}")
        elif word.startswith("-"):
            return usage(f"there's no option {word}")
        else:
            positional.append(word)
    if len(positional) != 2 or positional[0] not in ("build", "run"):
        return usage("give a command, build or run, and a package directory")
    command, package = positional
    result = build(package, values["--store"], values["--jobs"], values["--language"], values["--keep-days"],
                   values["--target"], values["--profile"])
    if trace:
        for step in result.steps:
            print(f"{'ran   ' if step.ran else 'cached'}  {step.stage:<8} {step.name}")
        print(f"{len(result.steps)} jobs, {len(result.ran())} ran ({result.in_workers} in workers), "
              f"{result.lookups} looked up, {result.files_read} files read, {result.seconds * 1000:.1f} ms")
    for diagnostic in result.diagnostics:
        print(diagnostic, file=sys.stderr)
    if result.diagnostics:
        return 1
    if command == "run":
        if result.executable is None:
            print("btrc: this target doesn't produce an executable", file=sys.stderr)
            return 1
        sys.stdout.flush()  # the trace comes before the program's own output
        if os.name == "nt":
            import subprocess
            return subprocess.run([result.executable]).returncode
        os.execv(result.executable, [result.executable])
    return 0


def usage(problem: str) -> int:
    print(f"{USAGE}\nbtrc: {problem}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
