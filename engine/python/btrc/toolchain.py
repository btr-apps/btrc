"""Runs the C compiler and the linker, skipping the programs in front of them.

`cc` is often a script that adds flags and runs the clang driver, as Nix's is, and the driver
then runs the compiler proper or the linker, which may be a script too. Every layer is a process
to start. So once per compiler, the build asks the driver what it would run (`-###`), asks Nix's
linker wrapper the same (`NIX_DEBUG`), and tries those commands on a small program, which the
target's file has (@probe). A command is used only if it gives the same bytes as `cc`; otherwise
the build keeps calling `cc`.
"""

import hashlib
import json
import os
import shlex
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path

from .build import packed, stamp_of
from .store import Store, digest, saved

OUTPUT, OBJECT = "{btrc output}", "{btrc object}"  # where a command takes its output file and its objects
DIRECTORY = "{directory}"  # in a target's @flags too: the folder that the command runs in, which holds its output


def asked(cc: str) -> subprocess.Popen:
    """Starts to ask `cc` what it would run."""
    return subprocess.Popen([cc, "-###", "-save-temps", "-x", "c", "-", "-o", "program"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, cwd=os.sep, text=True,
                            close_fds=False)


def ask(cc: str, store: Store, process: subprocess.Popen | None) -> tuple[list, list]:
    """What `cc` says it would run to compile and link a program (`-###`), with what is in `cc` and in each file and
    folder that it names in place of the path, and those paths. So a `cc` that runs another compiler now, or has
    another SDK, is another compiler, and the same one in another folder isn't. With `-save-temps`, the files between
    the steps have the same names each time. It names no library that the compiler loads, so a build doesn't see that
    only such a library is another one now."""
    started, memory, now = time.time_ns(), store.root / "compilers" / digest(cc.encode()), {}
    known = saved(store.root, "compilers", memory.name) or {}

    def content(path: str) -> list:
        """A file's name and the hash of what is in it. A compiler is large, so the store has the hash of a file that
        is as it was."""
        stamp = [*stamp_of(path), os.stat(path).st_dev]
        now[path] = known.get(path)
        if now[path] is None or now[path][0] != stamp:
            with open(path, "rb") as file:
                now[path] = [stamp, hashlib.file_digest(file, "sha256").hexdigest()]
        return [os.path.basename(path), now[path][1]]

    lines = (process or asked(cc)).communicate(timeout=120)[1].splitlines()
    names, paths = [line for line in lines if " version " in line], []
    for word in dict.fromkeys([cc, *(word for line in lines if line.startswith(" ") for word in shlex.split(line))]):
        if not os.path.isabs(word):
            names.append(word)
        elif os.path.exists(word):  # what isn't there is what it would write: zig has a new name for that each time
            paths.append(word)
            names.append([content(path) for path in sorted(each.path for each in os.scandir(word) if each.is_file())]
                         if os.path.isdir(word) else content(word))
    if (now := {path: each for path, each in now.items() if each[0][1] < started}) != known:
        store.write(memory, packed(now), replace=True)
    return names, paths


def probe(job: dict) -> bytes:
    """The commands that compile C from standard input and link objects, checked against `cc`,
    each None where only `cc` will do. `ok` is True iff `cc` both compiles and links the target
    probe program with the target's compile and link flags, and `why` is its error otherwise."""
    cc, flags, link_flags, program = job["cc"], job["flags"], job.get("link_flags", []), job["program"]
    ext = job.get("ext") or ""
    sfx = f".{ext}" if ext else ""
    found = {"compile": None, "several": False, "link": None, "ok": False, "why": ""}
    said: list[str] = []
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        first, second = Path(directory, "first"), Path(directory, "second")
        first.mkdir()
        second.mkdir()
        wrapped, stand_in = first / "probe.o", first / "stand-in.o"
        out_bin, prog1, prog2 = first / f"out{sfx}", first / f"program{sfx}", second / f"program{sfx}"
        stand_in.write_bytes(b"")  # the driver only checks that its inputs exist
        through_cc = [cc, *flags, "-x", "c", "-", "-c", "-o", OUTPUT]
        compiled = Background(lambda: run(fill(through_cc, wrapped), first, program, said))
        compiler = Background(lambda: driver(fill(through_cc, first / "out.o"), first))
        linkers = Background(lambda: candidates(
            driver([cc, str(stand_in), *link_flags, "-o", str(out_bin)], first), first))
        if compiled.result() is None:
            return json.dumps({**found, "why": first_error(said)}).encode()
        linked = Background(lambda: run([cc, str(wrapped), *link_flags, "-o", str(prog1)], first, said=said))
        # Tries run in another directory, so a command that depends on where it runs is caught.
        compile = template(compiler.result(), {str(first / "out.o"): OUTPUT})
        compile = compile and [argument.replace(os.path.realpath(first), DIRECTORY) for argument in compile]
        if compile and same(wrapped, run(fill(compile, second / "probe.o"), second, program)):
            found["compile"] = compile
            with suppress(OSError, RuntimeError):
                both = compile_several([{"command": compile, "text": program}] * 2)
                found["several"] = both == [wrapped.read_bytes()] * 2
        if linked.result() is None:
            return json.dumps({**found, "why": first_error(said)}).encode()
        found["ok"] = True
        for command in linkers.result():
            link = template(command, {str(stand_in): OBJECT, str(out_bin): OUTPUT})
            # It has the same file name as the reference: an ad-hoc signature contains the file name.
            if link and same(linked.result(), run(fill(link, prog2, [str(wrapped)]), second)):
                found["link"] = link
                break
            prog2.unlink(missing_ok=True)
    return json.dumps(found).encode()


class Background:
    """A step on its own thread: most of its time is spent waiting on a program."""

    def __init__(self, step):
        self.value = None
        self.thread = threading.Thread(target=self.run, args=(step,))
        self.thread.start()

    def run(self, step) -> None:
        try:
            self.value = step()
        except (OSError, subprocess.SubprocessError, ValueError):
            self.value = None

    def result(self):
        self.thread.join()
        return self.value


def candidates(linker: list[str] | None, directory: Path) -> list[list[str]]:
    """Ways to link, fastest first: the program behind the linker wrapper, then the wrapper."""
    return [command for command in (unwrap(linker, directory), linker) if command is not None]


def compile_c(job: dict) -> bytes:
    """Compiles one C file, read from standard input, and returns the object file."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        output = Path(directory) / "module.o"
        command = fill(job["command"] or [job["cc"], *job["flags"], "-x", "c", "-", "-c", "-o", OUTPUT], output)
        process = start(command, source_of(job), cwd=directory)
        if process.returncode != 0:
            raise RuntimeError(f"the C compiler rejected {job['module']}:\n{process.stderr}")
        return output.read_bytes()


def compile_several(jobs: list[dict]) -> list[bytes]:
    """The same for several files with one start of the compiler, which takes as long as the C of four modules."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        for number, job in enumerate(jobs):
            Path(directory, f"{number}.c").write_text(source_of(job))
        command = fill(jobs[0]["command"], Path(directory, "none"))
        output = command.index("-o")  # without one, each object is named after its source
        process = start([*command[:output], *command[output + 2:-1], *(f"{number}.c" for number in range(len(jobs)))],
                        cwd=directory)
        if process.returncode != 0:
            raise RuntimeError(process.stderr)
        return [Path(directory, f"{number}.o").read_bytes() for number in range(len(jobs))]


def source_of(job: dict) -> str:
    return job["text"] if job["text"] is not None else Path(*job["digests"]).read_text()


def compile_shared(job: dict) -> str | None:
    """Compiles a generated module source file into a library that the program `program` can load while it runs."""
    flags = [each.replace("{program}", job["program"]) for each in job["flags"]]
    process = start([job["cc"], *flags, job["source"], "-o", job["output"]])
    return None if process.returncode == 0 else process.stderr.strip()


def link(job: dict) -> bytes:
    """Links the object files at `objects` into an executable or a library and returns its bytes."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        output = Path(directory) / job["file"]  # a library has the name inside too, and a program looks for that
        if job["archive"]:
            ar = os.environ.get("BTRC_AR") or start([job["cc"], "-print-prog-name=ar"]).stdout.strip()
            command = [ar, *job["archive"], str(output), *job["digests"]]
        elif job["command"]:
            command = fill(job["command"], output, job["digests"])
        else:
            command = [job["cc"], *job["digests"], *job["flags"], "-o", str(output)]
        process = start([word.replace("{file}", job["file"]) for word in command])
        if process.returncode != 0:
            raise RuntimeError(f"the linker failed:\n{process.stderr}")
        return output.read_bytes()


def start(command: list[str], stdin: str = "", cwd: str | Path | None = None,
          env: dict | None = None) -> subprocess.CompletedProcess:
    """Runs a tool and waits for it. The build's own input isn't the tool's: zig reads all of it when it is asked what
    it would run, and a terminal has no end. With `close_fds=False` Python starts a program without a fork of the
    build, which holds the GIL while the build's memory map is copied. Nothing leaks to the program: Python opens its
    own files so that no program it starts inherits them."""
    return subprocess.run(command, input=stdin, capture_output=True, text=True, cwd=cwd, env=env, timeout=120,
                          close_fds=False)


def fill(command: list[str], output: Path, objects: list[str] = ()) -> list[str]:
    filled, directory = [], os.path.realpath(output.parent)
    for argument in command:
        filled += list(objects) if argument == OBJECT else \
            [str(output) if argument == OUTPUT else argument.replace(DIRECTORY, directory)]
    return filled


def template(command: list[str] | None, paths: dict[str, str]) -> list[str] | None:
    """`command` with each path in `paths` replaced by its placeholder, if each appears exactly once."""
    if command is None:
        return None
    replaced = [paths.get(argument, argument) for argument in command]
    if any(replaced.count(placeholder) != 1 for placeholder in paths.values()):
        return None
    if any(path in argument for argument in replaced for path in paths):
        return None
    return replaced


def driver(command: list[str], directory: Path) -> list[str] | None:
    """The one command the clang driver would run for `command`."""
    process = start([*command, "-###"], cwd=directory)
    commands = [shlex.split(line) for line in process.stderr.splitlines() if line.startswith(' "')]
    return commands[0] if process.returncode == 0 and len(commands) == 1 else None


def unwrap(command: list[str] | None, directory: Path) -> list[str] | None:
    """If `command` runs Nix's linker wrapper, the command the wrapper runs, read from the report
    it writes when NIX_DEBUG is set."""
    if command is None or not is_script(command[0]):
        return None
    # The wrapper reports before it runs the linker, so the report is complete even when the link
    # fails, as it does on the empty stand-in object.
    process = start(command, cwd=directory, env={**os.environ, "NIX_DEBUG": "1"})
    sections, program, current = {}, None, None
    for line in process.stderr.splitlines():
        if line.endswith(":") and " flags" in line and " to " in line:  # as in "extra flags before to /…/ld:"
            current = line[:line.index(" to ")].replace(" flags", "")
            program = line[line.index(" to ") + 4:-1]
            sections[current] = []
        elif current is not None and line.startswith("  "):
            if line[2:] != "''":
                sections[current].append(line[2:])
        else:
            current = None
    if "original" not in sections or program is None or is_script(program):
        return None
    return [program, *sections.get("extra before", []), *sections["original"], *sections.get("extra after", [])]


def first_error(said: list[str]) -> str:
    lines = "\n".join(said).strip().splitlines()
    return next((line for line in lines if "error" in line), "".join(lines[:1]))


def run(command: list[str], directory: Path, stdin: str = "", said: list[str] | None = None) -> Path | None:
    """Runs a probe command; the output file it names, or None if it failed, with its messages in `said`."""
    process = start(command, stdin, directory)
    if said is not None:
        said.append(process.stderr)
    output = Path(command[command.index("-o") + 1]) if "-o" in command else None
    return output if process.returncode == 0 and output is not None and output.exists() else None


def same(first: Path, second: Path | None) -> bool:
    return second is not None and first.read_bytes() == second.read_bytes()


def is_script(path: str) -> bool:
    try:
        with open(path, "rb") as file:
            return file.read(2) == b"#!"
    except OSError:
        return False
