"""`btrc-build` CLI: build, run, check, test, fmt, docs, docs-test, lsp, watch, bundle, debug, live.

A build that changes nothing takes less time than the imports that the other commands need, so each command has its own.
"""

import os
import sys

from .build import ENGINE, LANGUAGE, Inputs, alone, build

USAGE = """usage: btrc-build <command> <path...> [options]

Commands:
  build <pkg>       Build a package's program, or with --as KIND a library for C. --target names another system, and
                    --processor one of its processors, such as aarch64
  run <pkg>         Build and run a package, with the arguments behind `--`
  check <pkg>       Type-check a package without C compilation or linking
  test <pkg> [arg]  Run the package's program with the arguments, then its fenced doc samples. It fails if objects of
                    the program are left that keep each other, which a debug build lists when it ends
  fmt <path...>     Format source files in place (or verify with --check)
  docs <path...>    Generate Markdown documentation into --out DIR
  docs-test <path>  Compile and run fenced doc samples, which can use Library.Core
  bind <pkg>        Write the C declarations that its bindings keep, from the library's headers
  lsp               Run the language server, which an editor starts
  queries [pkg]     Answer the questions of the language server or another tool, a line of JSON each
  add <pkg> <where> [version]     Depend on the package in a folder, or in a git repository: the version is a tag or
                    a whole commit, and without one the newest tag like v1.2.3
  update <pkg> [name [version]]   Take another version of one dependency, or the newest one of each
  watch <pkg>       Watch source files and rebuild on changes
  bundle <pkg>      Build and write distributable outputs + bundle.json into --out DIR
  debug <pkg>       Build with debug profile and launch LLDB with generated init script
  live <pkg>        Run with live profile and hot-reload edited functions on save

Options:
  --jobs N          Workers (default: every core)
  --store DIR       The cache directory (default: ~/.cache/btrc/store)
  --keep-days N     How long the cache keeps results that no package's last build used (default: 30)
  --language DIR    The btrd files that define the language the package is written in (default: btrc)
  --target NAME     The target to build for (default: the one for this computer)
  --profile NAME    Build profile (default, debug, release, live)
  --trace           List every job and whether it ran or came from the cache
"""

VAL_OPTS = {"--jobs": int, "--store": str, "--keep-days": float, "--language": str, "--target": str, "--processor": str,
            "--profile": str, "--as": str}

ENGINE_OPTIONS = ("--jobs", "--store", "--keep-days", "--language", "--target")
TOOLS = {"docs": "btrc-docs", "docs-test": "btrc-docs", "test": "btrc-docs", "lsp": "btrc-editor", "live": "btrc-dev",
         "watch": "btrc-dev", "debug": "btrc-dev", "bundle": "btrc-dev"}


def divided(arguments: list[str]) -> tuple[list[str], list[str]]:
    """The engine's options in a command line, and all its other words. What is behind `--` is for a program."""
    end = arguments.index("--") if "--" in arguments else len(arguments)
    options, words, rest = [], [], iter(arguments[:end])
    for word in rest:
        if word in ENGINE_OPTIONS:
            options += [word, next(rest, "")]
        else:
            (options if word.partition("=")[0] in ENGINE_OPTIONS else words).append(word)
    return options, words + arguments[end:]


def start(command: list[str], own: bool, variables: dict[str, str] | None = None) -> int:
    """Runs a program. It takes the place of a process of its `own`, and gets its signals."""
    sys.stdout.flush()  # what the build says comes before the program's own output
    if own and os.name != "nt":
        os.execve(command[0], command, variables or os.environ)
    import subprocess
    return subprocess.run(command, env=variables).returncode


def run_tool(words: list[str], options: list[str], own: bool) -> int:
    """Runs a command that is a program of tools/. The program asks the engine, which it starts as BTRC_ENGINE says."""
    import json
    from . import tools
    vals, _, wrong = parse_args(options)
    if wrong is not None:
        print(f"btrc-build: {wrong}", file=sys.stderr)
        return 2
    command = [tools.tool(vals["--store"], TOOLS[words[0]]), *(words[1:] if words[0] == "lsp" else words)]
    engine = [sys.executable, "-B", "-S", "-m", "btrc.cli", *options]
    variables = {**os.environ, "PYTHONPATH": os.path.dirname(ENGINE), "BTRC_ENGINE": json.dumps(engine)}
    return start(command, own, variables)


def parse_args(arguments: list[str]) -> tuple[dict, list[str], str | None]:
    vals: dict = {"--jobs": os.cpu_count() or 1, "--store": os.path.expanduser("~/.cache/btrc/store"),
                  "--keep-days": 30.0, "--language": LANGUAGE, "--target": "", "--profile": "", "--processor": "",
                  "--as": "", "--": []}
    flags: set[str] = set()
    pos: list[str] = []
    it = iter(arguments)
    for word in it:
        has_eq = "=" in word
        name, _, val = word.partition("=")
        if word == "--":  # the rest is for the program
            vals[word] = [*it]
        elif word in ("--trace", "--check"):
            flags.add(word)
        elif name in VAL_OPTS:
            raw = val if has_eq else next(it, "")
            try:
                vals[name] = VAL_OPTS[name](raw)
            except ValueError:
                return vals, pos, f"{name} takes a {VAL_OPTS[name].__name__}, not {raw!r}"
        elif word.startswith("-"):
            return vals, pos, f"unknown option {word}"
        else:
            pos.append(word)
    vals["_flags"] = flags
    return vals, pos, None


def built(pkg: str, vals: dict, check_only: bool = False):
    """Builds `pkg` as the command line's options say, and prints what is wrong with it."""
    profile = vals["--profile"]
    if vals["--as"]:
        from .ide import library_profile
        profile = library_profile(vals["--as"], os.path.realpath(vals["--language"]), vals["--target"])
    res = build(pkg, vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                vals["--target"], profile, check_only, vals["--processor"])
    for d in res.diagnostics:
        print(d, file=sys.stderr)
    return res


def cmd_fmt(paths: list[str], vals: dict) -> int:
    from pathlib import Path
    from . import formatter, jobs
    loaded = jobs.language({"language": str(Path(vals["--language"]).resolve()), "identity": "fmt"})
    suffix = f".{loaded.name}"
    check_only = "--check" in vals["_flags"]
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            files += [c for c in sorted(p.rglob(f"*{suffix}")) if "build" not in c.relative_to(p).parts]
        else:
            files.append(p)
    dirty = 0
    for f in files:
        try:
            _, changed = formatter.format_file(f, vals["--language"], write=not check_only)
        except formatter.FormatError as err:
            print(f"{f}:{err}", file=sys.stderr)
            return 1
        if changed:
            dirty += 1
            if check_only:
                print(f"needs formatting: {f}", file=sys.stderr)
    return 1 if (check_only and dirty) else 0


def cmd_bind(pkg: str, vals: dict) -> int:
    from pathlib import Path
    from . import declarations, ide
    workspace = ide.IdeWorkspace(pkg, vals["--store"], vals["--language"], vals["--target"])
    try:
        files = declarations.bind(workspace)
    finally:
        workspace.shutdown()
    inside = [(name, path) for path, (_, rows) in files.items() for name, text in rows.items() if not text]
    for name, path in inside:
        print(f"{path}: the headers have no '{name}' that a library could have", file=sys.stderr)
    for path, (comment, rows) in files.items() if not inside else ():
        Path(path).write_text(declarations.written(comment, rows))
        print(f"{path}: {len(rows)} declarations")
    return int(bool(inside))


def cmd_dependencies(cmd: str, pkg: str, words: list[str], vals: dict) -> int:
    """Changes what a package depends on, while no build of it runs."""
    from . import jobs, manifest, packages
    from .program import Program
    from .run import BuildError
    root, lock = os.path.realpath(pkg), None
    if not os.path.isfile(os.path.join(root, manifest.MANIFEST)):
        raise BuildError("E0004", f"{pkg} has no {manifest.MANIFEST}")
    try:
        lock = alone(root)
        run = Program(root, vals["--store"], 1, Inputs(root, os.path.realpath(vals["--language"])), 0, None)
        run.identify()
        run.language, run.stdlib, run.folders = jobs.language(run.base), manifest.stdlib_packages(), {}
        print("\n".join((packages.add if cmd == "add" else packages.update)(run, *words)))
    finally:
        if lock is not None:
            os.close(lock)
    return 0


def failures() -> tuple:
    """What a command reports in one line. Python only asks when something was raised."""
    from subprocess import TimeoutExpired
    from .reader import LanguageError
    from .run import BuildError
    return BuildError, LanguageError, OSError, TimeoutExpired


def main(arguments: list[str] | None = None) -> int:
    """Runs a command: that of this process, or `arguments`."""
    args = sys.argv[1:] if arguments is None else arguments
    options, words = divided(args)
    try:
        if words and words[0] in TOOLS:
            return run_tool(words, options, arguments is None)
        if not args or "-h" in args or "--help" in args:
            print(USAGE, end="")
            return 0
        vals, pos, err = parse_args(args)
        if err is not None or not pos:
            print(f"btrc-build: {err or 'give a command'}", file=sys.stderr)
            return 2
        return dispatch_cmd(pos[0], pos[1:], vals, args, arguments is None)
    except failures() as exc:
        print(f"btrc-build: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def dispatch_cmd(cmd: str, rest: list[str], vals: dict, args: list[str], own: bool) -> int:
    if cmd in ("build", "run") and len(rest) == 1:
        res = built(rest[0], vals)
        if "--trace" in vals["_flags"]:
            for s in res.steps:
                print(f"{'ran   ' if s.ran else 'cached'}  {s.stage:<8} {s.name}")
            print(f"{len(res.steps)} jobs, {len(res.ran())} ran ({res.in_workers} in workers), "
                  f"{res.lookups} looked up, {res.files_read} files read, {res.seconds * 1000:.1f} ms")
        if res.why:
            print(f"btrc-build: this C compiler makes no program for {vals['--target'] or 'the target'}, only the C in "
                  f"{os.path.dirname(res.outputs[0])}: {res.why}\nBTRC_CC names another compiler", file=sys.stderr)
        if res.diagnostics or res.why:
            return 1
        if cmd == "run":
            if res.executable is None:
                print("btrc-build: this target doesn't produce an executable", file=sys.stderr)
                return 1
            return start([res.executable, *vals["--"]], own)
        return 0
    if cmd == "check" and len(rest) == 1:
        return int(bool(built(rest[0], vals, check_only=True).diagnostics))
    if cmd == "fmt" and rest:
        return cmd_fmt(rest, vals)
    if cmd == "bind" and len(rest) == 1:
        return cmd_bind(rest[0], vals)
    if cmd == "queries" and len(rest) < 2:
        from . import ide
        ws = ide.IdeWorkspace(rest[0] if rest else "", vals["--store"], vals["--language"], vals["--target"],
                              vals["--jobs"], vals["--keep-days"])
        try:
            return ide.serve(ws)
        finally:
            ws.shutdown()
    if cmd == "add" and 2 <= len(rest) <= 3 or cmd == "update" and 1 <= len(rest) <= 3:
        return cmd_dependencies(cmd, rest[0], rest[1:], vals)
    print(f"btrc-build: invalid command or arguments: {' '.join(args)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
