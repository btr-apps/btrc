"""`btrc-build` CLI: build, run, check, test, fmt, docs, docs-test, lsp, watch, bundle, debug, live."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import docs, formatter, ide, jobs, live, reader
from .build import LANGUAGE, build, executable_on_path
from .reader import LanguageError
from .run import BuildError
from .store import digest

USAGE = """usage: btrc-build <command> <path...> [options]

Commands:
  build <pkg>       Build a package
  run <pkg>         Build and run a package
  check <pkg>       Type-check a package without C compilation or linking
  test <pkg>        Run package tests and fenced doc samples
  fmt <path...>     Format source files in place (or verify with --check)
  docs <path...>    Generate Markdown documentation into --out DIR
  docs-test <path>  Compile and run fenced doc samples
  lsp <pkg>         Run the stdio language server
  watch <pkg>       Watch source files and rebuild on changes
  bundle <pkg>      Build and write distributable outputs + bundle.json into --out DIR
  debug <pkg>       Build with debug profile and launch LLDB with generated init script
  live <pkg>        Run with live profile and hot-reload edited functions on save
"""

VAL_OPTS = {"--jobs": int, "--store": str, "--keep-days": float, "--language": str, "--target": str,
            "--profile": str, "--out": str, "--interval": int, "--max-cycles": int}


def parse_args(arguments: list[str]) -> tuple[dict, list[str], list[str], list[str], str | None]:
    vals: dict = {"--jobs": os.cpu_count() or 1, "--store": os.path.expanduser("~/.cache/btrc/store"),
                  "--keep-days": 30.0, "--language": LANGUAGE, "--target": "", "--profile": "",
                  "--out": "", "--interval": 150, "--max-cycles": 0}
    flags: set[str] = set()
    deps: list[str] = []
    batches: list[str] = []
    pos: list[str] = []
    it = iter(arguments)
    for word in it:
        has_eq = "=" in word
        name, _, val = word.partition("=")
        if word in ("--trace", "--check", "--run", "--dry-run"):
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


def cmd_check(pkg: str, vals: dict) -> int:
    res = build(pkg, vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                vals["--target"], vals["--profile"], check_only=True)
    for d in res.diagnostics:
        print(d, file=sys.stderr)
    return 1 if res.diagnostics else 0


def cmd_fmt(paths: list[str], vals: dict) -> int:
    loaded = jobs.language({"language": str(Path(vals["--language"]).resolve()), "identity": "fmt"})
    suffix = f".{loaded.name}"
    check_only = "--check" in vals["_flags"]
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            files += [c for c in sorted(p.rglob(f"*{suffix}")) if "build" not in c.parts]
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


def package_deps(root: Path) -> list[tuple[str, str]]:
    """Reads declared `dependency` entries and their `@path` folders from `package.btrd`."""
    pkg_file = root / "package.btrd"
    if not pkg_file.exists():
        return []
    out: list[tuple[str, str]] = []
    for decl in reader.read(pkg_file, "package.btrd"):
        if decl.keyword == "dependency" and (ann := decl.annotation("path")) is not None:
            out.append((decl.name, os.path.realpath(root / ann.text())))
    return out


def cmd_test(pkg: str, vals: dict, raw_deps: list[str]) -> int:
    root = Path(pkg).resolve()
    dep_map = dict(package_deps(root))
    for d in raw_deps:
        if "=" in d:
            k, v = d.split("=", 1)
            dep_map[k] = v
    res = build(root, vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                vals["--target"], vals["--profile"])
    if res.diagnostics:
        for d in res.diagnostics:
            print(d, file=sys.stderr)
        return 1
    if res.executable is not None:
        proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            print(proc.stderr or f"executable exited with {proc.returncode}", file=sys.stderr)
            return proc.returncode
    results = docs.run_samples([root], vals["--store"], vals["--language"], list(dep_map.items()), vals["--jobs"])
    failed = [r for r in results if not r["ok"]]
    for item in failed:
        print(f"{item['file']}:{item['line']}: doc sample failed: {item['message']}", file=sys.stderr)
    return 1 if failed else 0


def cmd_bundle(pkg: str, vals: dict) -> int:
    out_dir = Path(vals["--out"] or os.path.join(pkg, "build", "bundle")).resolve()
    profile = vals["--profile"] or "release"
    res = build(pkg, vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                vals["--target"], profile)
    for d in res.diagnostics:
        print(d, file=sys.stderr)
    if res.diagnostics:
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[dict] = []
    sources = [res.executable] if res.executable else list(res.outputs)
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


def cmd_debug(pkg: str, vals: dict, batches: list[str]) -> int:
    root = Path(pkg).resolve()
    res = build(root, vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                vals["--target"], "debug")
    for d in res.diagnostics:
        print(d, file=sys.stderr)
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


def cmd_watch(pkg: str, vals: dict) -> int:
    root = Path(pkg).resolve()
    loaded = jobs.language({"language": str(Path(vals["--language"]).resolve()), "identity": "watch"})
    suffix = f".{loaded.name}"
    last: dict[str, tuple[int, int]] | None = None
    cycles, limit = 0, vals["--max-cycles"]
    while True:
        snap = live.snapshot_sources(root, suffix)
        if snap != last:
            last = snap
            res = build(root, vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                        vals["--target"], vals["--profile"])
            for d in res.diagnostics:
                print(d, file=sys.stderr)
            if not res.diagnostics and "--run" in vals["_flags"] and res.executable:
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
    except (BuildError, LanguageError, OSError) as exc:
        print(f"btrc-build: {exc}", file=sys.stderr)
        return 1


def dispatch_cmd(cmd: str, rest: list[str], vals: dict, deps: list[str], batches: list[str], args: list[str]) -> int:
    if cmd in ("build", "run") and len(rest) == 1:
        res = build(rest[0], vals["--store"], vals["--jobs"], vals["--language"], vals["--keep-days"],
                    vals["--target"], vals["--profile"])
        if "--trace" in vals["_flags"]:
            for s in res.steps:
                print(f"{'ran   ' if s.ran else 'cached'}  {s.stage:<8} {s.name}")
        for d in res.diagnostics:
            print(d, file=sys.stderr)
        if res.diagnostics:
            return 1
        if cmd == "run":
            if res.executable is None:
                print("btrc-build: this target doesn't produce an executable", file=sys.stderr)
                return 1
            return subprocess.run([res.executable]).returncode
        return 0
    if cmd == "check" and len(rest) == 1:
        return cmd_check(rest[0], vals)
    if cmd == "test" and len(rest) == 1:
        return cmd_test(rest[0], vals, deps)
    if cmd == "fmt" and rest:
        return cmd_fmt(rest, vals)
    if cmd == "docs" and rest:
        docs.write_docs(rest, vals["--out"] or "docs", vals["--language"])
        return 0
    if cmd == "docs-test" and rest:
        dep_pairs = [(d.split("=", 1)[0], d.split("=", 1)[1]) for d in deps if "=" in d]
        results = docs.run_samples(rest, vals["--store"], vals["--language"], dep_pairs, vals["--jobs"])
        failed = [r for r in results if not r["ok"]]
        for item in failed:
            print(f"{item['file']}:{item['line']}: {item['message']}", file=sys.stderr)
        return 1 if failed else 0
    if cmd == "lsp" and len(rest) == 1:
        ws = ide.IdeWorkspace(rest[0], vals["--store"], vals["--language"], vals["--target"])
        try:
            return ide.serve(ws)
        finally:
            ws.shutdown()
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
