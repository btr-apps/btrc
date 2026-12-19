"""Runs the C compiler and the linker, skipping the programs in front of them.

`cc` is often a script that adds flags and runs the clang driver, as Nix's is, and the driver
then runs the compiler proper or the linker, which may be a script too. Every layer is a process
to start. So once per compiler, the build asks the driver what it would run (`-###`), asks Nix's
linker wrapper the same (`NIX_DEBUG`), and tries those commands on a small program. A command is
used only if it gives the same bytes as `cc`; otherwise the build keeps calling `cc`.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import tempfile
import threading
from pathlib import Path

OUTPUT, OBJECT = "{btrc output}", "{btrc object}"  # where a command takes its output file and its objects
PROGRAM = "int main(void) {\n\treturn 0;\n}\n"


def probe(job: dict) -> bytes:
    """The commands that compile C from standard input and link objects, checked against `cc`,
    each None where only `cc` will do."""
    cc, flags = job["cc"], job["flags"]
    found = {"compile": None, "link": None}
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        first, second = Path(directory, "first"), Path(directory, "second")
        first.mkdir()
        second.mkdir()
        wrapped = first / "probe.o"
        reference, compiler = both(lambda: run([cc, *flags, "-x", "c", "-", "-c", "-o", str(wrapped)], first, PROGRAM),
                                   lambda: driver([cc, *flags, "-x", "c", "-", "-c", "-o", str(first / "out.o")], first))
        if reference is None:
            return json.dumps(found).encode()

        def check_compile() -> None:
            # The try runs in another directory, so a command that depends on where it runs is caught.
            compile = template(compiler, {str(first / "out.o"): OUTPUT})
            if compile and same(wrapped, run(fill(compile, second / "probe.o"), second, PROGRAM)):
                found["compile"] = compile

        def check_link() -> None:
            program, linker = both(lambda: run([cc, str(wrapped), "-o", str(first / "program")], first),
                                   lambda: driver([cc, str(wrapped), "-o", str(first / "out")], first))
            if program is None:
                return
            for command in (unwrap(linker, first), linker):
                link = template(command, {str(wrapped): OBJECT, str(first / "out"): OUTPUT})
                if link and same(program, run(fill(link, second / "program", [str(wrapped)]), second)):
                    found["link"] = link
                    return

        both(check_compile, check_link)
    return json.dumps(found).encode()


def both(first, second) -> tuple:
    """Runs two probe steps at once, since each mostly waits on a program, and returns both results."""
    results = [None]
    thread = threading.Thread(target=lambda: results.__setitem__(0, second()))
    thread.start()
    try:
        return first(), thread.join() or results[0]
    finally:
        thread.join()


def compile_c(job: dict) -> bytes:
    """Compiles one C file, read from standard input, and returns the object file."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        output = Path(directory) / "module.o"
        command = fill(job["command"], output) if job["command"] else \
            [job["cc"], *job["flags"], "-x", "c", "-", "-c", "-o", str(output)]
        process = subprocess.run(command, input=job["c"], capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise RuntimeError(f"the C compiler rejected {job['module']}:\n{process.stderr}")
        return output.read_bytes()


def link(job: dict) -> bytes:
    """Links the object files at `objects` into an executable and returns its bytes."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        output = Path(directory) / "program"
        command = fill(job["command"], output, job["objects"]) if job["command"] else \
            [job["cc"], *job["objects"], "-o", str(output)]
        process = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise RuntimeError(f"the linker failed:\n{process.stderr}")
        return output.read_bytes()


def fill(command: list[str], output: Path, objects: list[str] = ()) -> list[str]:
    filled = []
    for argument in command:
        filled += list(objects) if argument == OBJECT else [str(output) if argument == OUTPUT else argument]
    return filled


def template(command: list[str] | None, places: dict[str, str]) -> list[str] | None:
    """`command` with each path in `places` replaced by its placeholder, if each appears exactly once."""
    if command is None:
        return None
    replaced = [places.get(argument, argument) for argument in command]
    if any(replaced.count(placeholder) != 1 for placeholder in places.values()):
        return None
    if any(path in argument for argument in replaced for path in places):
        return None
    return replaced


def driver(command: list[str], directory: Path) -> list[str] | None:
    """The one command the clang driver would run for `command`."""
    process = subprocess.run([*command, "-###"], capture_output=True, text=True, cwd=directory, timeout=120)
    commands = [shlex.split(line) for line in process.stderr.splitlines() if line.startswith(' "')]
    return commands[0] if process.returncode == 0 and len(commands) == 1 else None


def unwrap(command: list[str] | None, directory: Path) -> list[str] | None:
    """If `command` runs Nix's linker wrapper, the command the wrapper runs, read from the report
    it writes when NIX_DEBUG is set."""
    if command is None or not is_script(command[0]):
        return None
    process = subprocess.run(command, capture_output=True, text=True, cwd=directory, timeout=120,
                             env={**os.environ, "NIX_DEBUG": "1"})
    if process.returncode != 0:
        return None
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


def run(command: list[str], directory: Path, stdin: str | None = None) -> Path | None:
    """Runs a probe command; the output file it names, or None if it failed."""
    process = subprocess.run(command, input=stdin, capture_output=True, text=True, cwd=directory, timeout=120)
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
