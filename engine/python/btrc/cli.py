"""`btrc-build` CLI: build, run, check, test, fmt, docs, docs-test, lsp, watch, bundle, debug, live."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import docs, formatter, ide, jobs, live, manifest, packages
from .build import LANGUAGE, ROOT, Inputs, alone, build, executable_on_path
from .reader import LanguageError
from .run import BuildError
from .store import digest

USAGE = """usage: btrc-build <command> <path...> [options]

Commands:
  build <pkg>       Build a package's program, or with --as KIND a library for C. --target names another system, and
                    --processor one of its processors, such as aarch64
  run <pkg>         Build and run a package, with the arguments behind `--`
  check <pkg>       Type-check a package without C compilation or linking
  test <pkg> [arg]  Run the package's program with the arguments, then its fenced doc samples. It fails if objects of the
                    program are left that keep each other, which a debug build lists when it ends
  fmt <path...>     Format source files in place (or verify with --check)
  docs <path...>    Generate Markdown documentation into --out DIR
  docs-test <path>  Compile and run fenced doc samples, which can use Library.Core
  bind <pkg>        Write the C declarations that its bindings keep, from the library's headers
  queries <pkg>     Answer an editor's questions, a line of JSON each
  add <pkg> <where> [version]     Depend on the package in a folder, or in a git repository: the version is a tag or
                    a whole commit, and without one the newest tag like v1.2.3
  update <pkg> [name [version]]   Take another version of one dependency, or the newest one of each
  watch <pkg>       Watch source files and rebuild on changes
  bundle <pkg>      Build and write distributable outputs + bundle.json into --out DIR
  debug <pkg>       Build with debug profile and launch LLDB with generated init script
  live <pkg>        Run with live profile and hot-reload edited functions on save
"""

VAL_OPTS = {"--jobs": int, "--store": str, "--keep-days": float, "--language": str, "--target": str, "--processor": str,
            "--profile": str, "--as": str, "--out": str, "--interval": int, "--max-cycles": int}

TEST_SECONDS = 60


def parse_args(arguments: list[str]) -> tuple[dict, list[str], list[str], list[str], str | None]:
    vals: dict = {"--jobs": os.cpu_count() or 1, "--store": os.path.expanduser("~/.cache/btrc/store"),
                  "--keep-days": 30.0, "--language": LANGUAGE, "--target": "", "--profile": "", "--processor": "",
                  "--as": "", "--out": "", "--interval": 150, "--max-cycles": 0, "--": []}
    flags: set[str] = set()
    deps: list[str] = []
    batches: list[str] = []
    pos: list[str] = []
    it = iter(arguments)
    for word in it:
        has_eq = "=" in word
        name, _, val = word.partition("=")
        if word == "--":  # the rest is for the program
            vals[word] = [*it]
        elif word in ("--trace", "--check", "--run", "--dry-run"):
            flags.add(word)
        elif name == "--dep":
            deps.append(val if has_eq else next(it, ""))
        elif name == "--batch":
            batches.append(val if has_eq else next(it, ""))
        elif name in VAL_OPTS:
            raw = val if has_eq else next(it, "")
            try:
                vals[name] = VAL_OPTS[name](raw)
            except ValueError:
                return vals, pos, deps, batches, f"{name} takes a {VAL_OPTS[name].__name__}, not {raw!r}"
        elif word.startswith("-"):
            return vals, pos, deps, batches, f"unknown option {word}"
        else:
            pos.append(word)
    vals["_flags"] = flags
    return vals, pos, deps, batches, None


def built(pkg: str | Path, vals: dict, profile: str = "", check_only: bool = False, said: list | None = None):
    """Builds `pkg` as the command line's options say, and prints what is wrong with it, unless that is what it `said`
    the last time."""
    if vals["--as"]:
        base = {"language": str(Path(vals["--language"]).resolve()), "identity": "library"}
        target = jobs.target_of({**base, "target": vals["--target"]}, lazy=True)
        if not target.flags_of("name", vals["--as"]):
            kinds = " or ".join(profile for stage, profile in target.stages if stage == "name")
            raise BuildError("E0004", f"--as takes {kinds} for {target.name}, not '{vals['--as']}'")
    res = build(pkg, vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                vals["--target"], vals["--as"] or profile or vals["--profile"], check_only, vals["--processor"])
    for d in res.diagnostics if res.diagnostics != said else ():
        print(d, file=sys.stderr)
    return res


def cmd_fmt(paths: list[str], vals: dict) -> int:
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


def run_samples(paths: list, vals: dict, deps: dict[str, str | Path]) -> list[dict]:
    """Runs the doc samples in `paths`, and prints each one that fails."""
    results = docs.run_samples(paths, vals["--store"], vals["--language"], list(deps.items()), vals["--jobs"])
    for item in results:
        if not item["ok"]:
            print(f"{item['file']}:{item['line']}: doc sample failed: {item['message']}", file=sys.stderr)
    return results


def cmd_test(pkg: str, words: list[str], vals: dict, deps: dict[str, str]) -> int:
    """Runs a package's program with `words`, its output shown as it comes, and then its doc samples. It is a debug
    build, and one that leaves objects of its own that keep each other fails: see `report` in targets/c/runtime.btrd."""
    root = Path(pkg).resolve()
    res = built(root, vals, vals["--profile"] or "debug")
    if res.diagnostics:
        return 1
    workspace = ide.IdeWorkspace(root, vals["--store"], vals["--language"], vals["--target"])
    table, roots = workspace.query(("table",)), workspace.prog.roots
    name, uses = table["packages"][-1], {table["packages"][n]: roots[n] for n in table["uses"][-1]}
    if res.executable is None:
        uses[name] = root
    else:
        code = subprocess.run([res.executable, *words], timeout=TEST_SECONDS,
                              env={**os.environ, "BTRC_REPORT": "fail"}).returncode
        if code:
            print(f"btrc-build: {name} failed: exit code {code}", file=sys.stderr)
            return 1
    results = run_samples([root], vals, uses | deps)
    if res.executable is None and all(each["mode"] == "ignore" for each in results):
        print(f"btrc-build: {name} has nothing to test: no program and no doc samples", file=sys.stderr)
        return 1
    return int(not all(each["ok"] for each in results))


def cmd_bundle(pkg: str, vals: dict) -> int:
    out_dir = Path(vals["--out"] or os.path.join(pkg, "build", "bundle")).resolve()
    profile = vals["--profile"] or "release"
    res = built(pkg, vals, profile)
    if res.diagnostics:
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[dict] = []
    sources = [*filter(None, [res.executable]), *res.outputs]
    for src in sources:
        src_p = Path(src)
        data = src_p.read_bytes()
        dst_p = out_dir / src_p.name
        dst_p.write_bytes(data)
        if res.executable and src == res.executable:
            os.chmod(dst_p, 0o755)
        artifacts.append({"name": dst_p.name, "sha256": digest(data), "bytes": len(data)})
    manifest = {"package": Path(pkg).resolve().name, "target": vals["--target"] or "default",
                "profile": profile, "outputs": artifacts}
    (out_dir / "bundle.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return 0


def cmd_bind(pkg: str, vals: dict) -> int:
    from . import declarations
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


def cmd_debug(pkg: str, vals: dict, batches: list[str]) -> int:
    root = Path(pkg).resolve()
    res = built(root, vals, "debug")
    if res.diagnostics or res.executable is None:
        return 1
    script = root / "build" / "debug.lldb"
    esc_root = str(root).replace("\\", "\\\\").replace('"', '\\"')
    esc_exe = str(res.executable).replace("\\", "\\\\").replace('"', '\\"')
    lines = [f'settings set target.source-map . "{esc_root}"', f'target create "{esc_exe}"', *batches]
    script.write_text("\n".join(lines) + "\n")
    cmd = [executable_on_path("lldb") or "lldb", "-s", str(script)]
    if batches:
        cmd.append("--batch")
    if "--dry-run" in vals["_flags"]:
        print(" ".join(cmd))
        return 0
    return subprocess.run(cmd).returncode


def cmd_dependencies(cmd: str, pkg: str, words: list[str], vals: dict) -> int:
    """Changes what a package depends on, while no build of it runs."""
    from .program import Program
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


def cmd_watch(pkg: str, vals: dict) -> int:
    """Builds again and again. That takes a few milliseconds while no file that the last build read has changed."""
    cycles, limit, said = 0, vals["--max-cycles"], None
    while True:
        res = built(pkg, vals, said=said)
        if not cycles or res.diagnostics != said or any(step.ran for step in res.steps):
            said = res.diagnostics
            if not said and "--run" in vals["_flags"] and res.executable:
                subprocess.run([res.executable], timeout=60)
        cycles += 1
        if limit and cycles >= limit:
            return 0
        time.sleep(vals["--interval"] / 1000.0)


def main(arguments: list[str] | None = None) -> int:
    args = sys.argv[1:] if arguments is None else arguments
    if not args or "-h" in args or "--help" in args:
        print(USAGE, end="")
        return 0
    vals, pos, deps, batches, err = parse_args(args)
    if err is not None or not pos:
        print(f"btrc-build: {err or 'give a command'}", file=sys.stderr)
        return 2
    cmd, rest = pos[0], pos[1:]
    try:
        return dispatch_cmd(cmd, rest, vals, deps, batches, args)
    except (BuildError, LanguageError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"btrc-build: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def dispatch_cmd(cmd: str, rest: list[str], vals: dict, deps: list[str], batches: list[str], args: list[str]) -> int:
    named = dict(d.split("=", 1) for d in deps if "=" in d)
    if cmd in ("build", "run") and len(rest) == 1:
        res = built(rest[0], vals)
        if "--trace" in vals["_flags"]:
            for s in res.steps:
                print(f"{'ran   ' if s.ran else 'cached'}  {s.stage:<8} {s.name}")
        if res.why and not res.outputs:
            print(f"btrc-build: {res.why}", file=sys.stderr)
        elif res.why:
            print(f"btrc-build: this C compiler makes no program for {vals['--target'] or 'the target'}, only the C in "
                  f"{os.path.dirname(res.outputs[0])}: {res.why}\nBTRC_CC names another compiler", file=sys.stderr)
        if res.diagnostics or res.why and (res.outputs or cmd == "run"):
            return 1
        if cmd == "run":
            if res.executable is None:
                print("btrc-build: this target doesn't produce an executable", file=sys.stderr)
                return 1
            return subprocess.run([res.executable, *vals["--"]]).returncode
        return 0
    if cmd == "check" and len(rest) == 1:
        return int(bool(built(rest[0], vals, check_only=True).diagnostics))
    if cmd == "test" and rest:
        return cmd_test(rest[0], rest[1:], vals, named)
    if cmd == "fmt" and rest:
        return cmd_fmt(rest, vals)
    if cmd == "docs" and rest:
        docs.write_docs(rest, vals["--out"] or "docs", vals["--language"])
        return 0
    if cmd == "docs-test" and rest:
        core = {"Library.Core": Path(ROOT, "stdlib", "Core")} if vals["--language"] == LANGUAGE else {}
        return int(not all(each["ok"] for each in run_samples(rest, vals, core | named)))
    if cmd == "bind" and len(rest) == 1:
        return cmd_bind(rest[0], vals)
    if cmd == "queries" and len(rest) == 1:
        ws = ide.IdeWorkspace(rest[0], vals["--store"], vals["--language"], vals["--target"])
        try:
            return ide.serve(ws)
        finally:
            ws.shutdown()
    if cmd == "add" and 2 <= len(rest) <= 3 or cmd == "update" and 1 <= len(rest) <= 3:
        return cmd_dependencies(cmd, rest[0], rest[1:], vals)
    if cmd == "watch" and len(rest) == 1:
        return cmd_watch(rest[0], vals)
    if cmd == "bundle" and len(rest) == 1:
        return cmd_bundle(rest[0], vals)
    if cmd == "debug" and len(rest) == 1:
        return cmd_debug(rest[0], vals, batches)
    if cmd == "live" and len(rest) == 1:
        sess = live.LiveSession(rest[0], vals["--store"], vals["--language"], vals["--target"], vals["--jobs"])
        return sess.run_loop(vals["--interval"], vals["--max-cycles"])
    print(f"btrc-build: invalid command or arguments: {' '.join(args)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
