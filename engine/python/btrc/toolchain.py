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
from functools import partial
from pathlib import Path

from .build import packed, stamp_of
from .store import Store, digest, saved, write

OUTPUT, OBJECT = "{btrc output}", "{btrc object}"  # where a command takes its output file and its objects
UNIT = "btrc__c_file__"  # what a C file is called while it is compiled, so that no object depends on its place
NAMED = f'#line 1 "{UNIT}.c"\n'.encode()  # in front of each file: a debugger's data has its name
ONE = ["-c", "-o", f"{UNIT}.o"]  # how `cc` compiles the only file
SECONDS = 600  # how long a program may take: zig compiles the whole C library of a system when it first needs it
ENDED = {-9: 9, -15: 15, 128 + 9: 9, 128 + 15: 15}  # what a program returns that somebody ended, or a script around it
# A folder for what a tool writes. If a program that the tool left behind still writes there, the folder stays, and the
# build has what it wanted.
scratch = partial(tempfile.TemporaryDirectory, prefix="btrc-", ignore_cleanup_errors=True)
DIRECTORY = "{directory}"  # in a target's @flags too: the folder that the command runs in, which holds its output


def asked(cc: list[str]) -> subprocess.Popen:
    """Starts to ask `cc` what it would run."""
    return subprocess.Popen([*cc, "-###", "-save-temps", "-x", "c", "-", "-o", "program"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, cwd=os.sep, text=True,
                            close_fds=False)


def ask(cc: list[str], store: Store, process: subprocess.Popen | None) -> tuple[list, list]:
    """What `cc` says it would run to compile and link a program (`-###`), with what is in `cc` and in each file and
    folder that it names in place of the path, and those paths. So a `cc` that runs another compiler now, or has
    another SDK, is another compiler, and the same one in another folder isn't. With `-save-temps`, the files between
    the steps have the same names each time. It names no library that the compiler loads, so a build doesn't see that
    only such a library is another one now."""
    started, memory, now = time.time_ns(), store.root / "compilers" / digest(" ".join(cc).encode()), {}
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

    process = process or asked(cc)
    try:
        lines = process.communicate(timeout=SECONDS)[1].splitlines()
    except subprocess.TimeoutExpired:
        process.kill()
        raise Stopped(cc[0]) from None
    names, paths = [line for line in lines if " version " in line], []
    for word in dict.fromkeys([*cc, *(word for line in lines if line.startswith(" ") for word in shlex.split(line))]):
        option, _, place = word.partition("=")
        if not os.path.isabs(word):
            names.append(option if os.path.isabs(place) and not os.path.exists(place) else word)
        elif os.path.exists(word) and os.path.getsize(word):  # the others are zig's own files, new for each question
            paths.append(word)
            names.append([content(path) for path in sorted(each.path for each in os.scandir(word) if each.is_file())]
                         if os.path.isdir(word) else content(word))
    if (now := {path: each for path, each in now.items() if each[0][1] < started}) != known:
        write(memory, packed(now))
    return names, paths


def probe(job: dict) -> bytes:
    """The commands that compile C files and link objects, checked against `cc`,
    each None where only `cc` will do. `ok` is True iff `cc` both compiles and links the target
    probe program with the target's compile and link flags, and `why` is its error otherwise."""
    cc, flags, link_flags, program = job["cc"], job["flags"], job.get("link_flags", []), job["program"]
    ext = job.get("ext") or ""
    sfx = f".{ext}" if ext else ""
    found = {"compile": None, "link": None, "ok": False, "why": ""}
    said: list[str] = []
    with scratch() as directory:
        first, second = Path(directory, "first"), Path(directory, "second")
        first.mkdir()
        second.mkdir()
        stand_in, out_bin = first / "stand-in.o", first / f"out{sfx}"
        prog1, prog2 = first / f"program{sfx}", second / f"program{sfx}"
        stand_in.write_bytes(b"")  # the driver only checks that its inputs exist
        Path(first, f"{UNIT}.c").write_bytes(NAMED + program.encode())
        through_cc, made = fill([*cc, *flags, *ONE], first / UNIT), first / f"{UNIT}.o"
        compiled = Background(lambda: run([*through_cc, f"{UNIT}.c"], made, said))
        compiler = Background(lambda: driver([*through_cc, f"{UNIT}.c"], first))
        linker = Background(lambda: driver([*cc, str(stand_in), *link_flags, "-o", str(out_bin)], first))
        unwrapped = Background(lambda: unwrap(linker.result(), first))  # the program behind a wrapper is faster
        if (wrapped := compiled.result()) is None:
            return json.dumps({**found, "why": first_error(said)}).encode()
        linked = Background(lambda: run([*cc, str(wrapped), *link_flags, "-o", str(prog1)], prog1, said))
        # Tries run in another directory, so a command that depends on where it runs is caught. This one names no
        # output: then it takes several files, and each object is named after its source.
        if (command := compiler.result()) and command[-1:] == [f"{UNIT}.c"] and "-o" in command:
            del command[-1], command[(at := command.index("-o")):at + 2]
            command = [argument.replace(os.path.realpath(first), DIRECTORY) for argument in command]
            with suppress(OSError, Rejected):
                early, job = Early(command), {"command": command, "text": program, "module": "the probe"}
                try:
                    tried = [*compile_c([job] * 2), early.compile(job)]
                finally:
                    early.end()
                made = named(wrapped.read_bytes(), job["module"])
                found["compile"] = command if tried == [made] * 3 else None
        if linked.result() is None:
            return json.dumps({**found, "why": first_error(said)}).encode()
        found["ok"] = True
        for command in (unwrapped.result(), linker.result()):
            link = template(command, {str(stand_in): OBJECT, str(out_bin): OUTPUT})
            # It has the same file name as the reference: an ad-hoc signature contains the file name.
            tried = link and run(fill(link, prog2, [str(wrapped)]), prog2, [])
            if tried and tried.read_bytes() == prog1.read_bytes():
                found["link"] = link
                break
            prog2.unlink(missing_ok=True)
    return json.dumps(found).encode()


class Rejected(RuntimeError):
    """What the C compiler says is wrong with some C."""


class Stopped(RuntimeError):
    """A program took too long, or somebody ended it. That says nothing about the program, so nothing may take it for
    an answer: the whole build ends with it, and the store never has it."""

    def __init__(self, program: str, signal: int = 0):
        super().__init__(f"{program} was ended by signal {signal}, so try again" if signal else
                         f"{program} took longer than {SECONDS} seconds. The computer may just be busy, so try again")


class Background(threading.Thread):
    """A step on its own thread: most of its time is spent waiting on a program."""

    def __init__(self, step):
        super().__init__()
        self.step, self.value, self.stopped = step, None, None
        self.start()

    def run(self) -> None:
        with suppress(OSError, ValueError):
            try:
                self.value = self.step()
            except Stopped as error:
                self.stopped = error

    def result(self):
        self.join()
        if self.stopped:
            raise self.stopped
        return self.value


class Early:
    """A C compiler that starts before there is C for it. Its own start takes longer than a small file, and an edit has
    to be parsed and checked in that time. It gets the file through its input, and the object is the same."""

    def __init__(self, command: list[str]):
        self.command, self.folder = command, scratch()
        self.object = Path(self.folder.name, "0.o")
        self.process = subprocess.Popen(
            [*fill(command, self.object), "-o", self.object.name, "-"], cwd=self.folder.name, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, close_fds=False)

    def compile(self, job: dict) -> bytes:
        with suppress(OSError, ValueError, subprocess.TimeoutExpired):  # it can have ended by itself
            self.process.communicate(NAMED + c_of(job), timeout=SECONDS)
            if self.process.returncode == 0:
                return named(self.object.read_bytes(), job["module"])
        return compile_c([job])[0]  # which says what's wrong

    def end(self) -> None:
        with self.folder, self.process:
            self.process.kill()


def c_of(job: dict) -> bytes:
    return Path(*job["digests"]).read_bytes() if job["text"] is None else job["text"].encode()


def named(made: bytes, module: str) -> bytes:
    """An object in which its C file has a name of its own, from its module: other C with the same code gives the same
    object. Apple's linker takes files of one name for one file, and a debugger finds only the first."""
    return made.replace(UNIT.encode(), digest(module.encode())[:len(UNIT)].encode())


def compile_c(jobs: list[dict]) -> list[bytes]:
    """The object files of some C files, from one start of the compiler, which takes as long as the C of four modules.
    `cc` itself gets one file at a time."""
    with scratch() as directory:
        files = {Path(directory, f"{UNIT}{number or ''}.c"): c_of(job) for number, job in enumerate(jobs)}
        for file, source in files.items():
            file.write_bytes(NAMED + source)
        command = fill(jobs[0]["command"] or [*jobs[0]["cc"], *jobs[0]["flags"], *ONE], Path(directory, UNIT))
        process = start([*command, *(file.name for file in files)], cwd=directory)
        if process.returncode != 0:
            raise Rejected(f"the C compiler rejected {jobs[0]['module']}:\n{process.stderr}")
        return [named(file.with_suffix(".o").read_bytes(), job["module"]) for file, job in zip(files, jobs)]


def compile_shared(job: dict) -> str | None:
    """Compiles generated source files into a library that the program `program` can load while it runs."""
    flags = [each.replace("{program}", job["program"]) for each in job["flags"]]
    process = start([*job["cc"], *flags, *job["sources"], "-o", job["output"]])
    return None if process.returncode == 0 else process.stderr.strip()


def link(job: dict) -> bytes:
    """Links the object files at `objects` into an executable or a library and returns its bytes."""
    with scratch() as directory:
        output = Path(directory) / job["file"]  # a library has the name inside too, and a program looks for that
        if job["archive"]:
            ar = os.environ.get("BTRC_AR") or start([*job["cc"], "-print-prog-name=ar"]).stdout.strip()
            command = [ar, *job["archive"], str(output), *job["digests"]]
        elif job["command"]:
            command = fill(job["command"], output, job["digests"])
        else:
            command = [*job["cc"], *job["digests"], *job["flags"], "-o", str(output)]
        # Else Apple's linker notes when each object was written, and a debugger reads none that was written again.
        process = start([word.replace("{file}", job["file"]) for word in command],
                        env={**os.environ, "ZERO_AR_DATE": "1"})
        if process.returncode != 0:
            raise RuntimeError(f"the linker failed:\n{process.stderr}")
        return output.read_bytes()


def start(command: list[str], cwd: str | Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    """Runs a tool and waits for it. The build's own input isn't the tool's: zig reads all of it when it is asked what
    it would run, and a terminal has no end. With `close_fds=False` Python starts a program without a fork of the
    build, which holds the GIL while the build's memory map is copied. Nothing leaks to the program: Python opens its
    own files so that no program it starts inherits them."""
    try:
        process = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=cwd, env=env,
                                 timeout=SECONDS, close_fds=False)
    except subprocess.TimeoutExpired:
        raise Stopped(command[0]) from None
    return answered(process)


def answered(process: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    if signal := ENDED.get(process.returncode):
        raise Stopped(process.args[0], signal)
    return process


def fill(command: list[str], output: Path, objects: list[str] = ()) -> list[str]:
    filled, directory = [], os.path.realpath(output.parent)
    for argument in command:
        filled += list(objects) if argument == OBJECT else \
            [str(output) if argument == OUTPUT else argument.replace(DIRECTORY, directory)]
    return filled


def template(command: list[str] | None, paths: dict[str, str]) -> list[str] | None:
    """`command` with each path in `paths` replaced by its placeholder, if each appears exactly once."""
    replaced = [paths.get(argument, argument) for argument in command or ()]
    return replaced if all(replaced.count(placeholder) == 1 for placeholder in paths.values()) and not any(
        path in argument for argument in replaced for path in paths) else None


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


def run(command: list[str], output: Path, said: list[str]) -> Path | None:
    """Runs a probe command where its output goes: that file, or None if it failed, with its messages in `said`."""
    process = start(command, cwd=output.parent)
    done = process.returncode == 0 and output.exists()
    said.append(process.stderr or ("" if done else f"{command[0]} returned {process.returncode} and wrote nothing"))
    return output if done else None


def is_script(path: str) -> bool:
    try:
        with open(path, "rb") as file:
            return file.read(2) == b"#!"
    except OSError:
        return False
