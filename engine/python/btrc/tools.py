"""The parts of btrc that are programs in btrc: the packages in tools/. One is built when something first needs it, and
then it's kept in the store. It gets files and arguments, and what it makes is in files or is what it prints. One that
does the same for many inputs stays open instead and answers requests: see `ask`.
"""

import os
import subprocess
import sys
import threading
from collections.abc import Iterable

from .build import ENGINE, ROOT, build, executable_on_path, sources
from .run import BuildError
from .store import digest, keep, key

FOLDER = os.path.join(ROOT, "tools")
OPEN: dict[tuple, subprocess.Popen] = {}  # the tools that answer requests, by their store, their name and who asks
LOCKS: dict[tuple, threading.Lock] = {}  # and what keeps two requests to one of them apart


class Refused(Exception):
    """What a tool can't do, in its own words."""


def store_of(store) -> str:
    """The store that has the tools: the build's own, or the one in BTRC_TOOL_STORE. Tests that each have an empty store
    share that one, so that they don't all build the same tools."""
    return os.path.realpath(os.environ.get("BTRC_TOOL_STORE") or store)


def tool_files(names: Iterable[str] = ()) -> list[str]:
    """The files of the packages with these names, or of all tools. What a job makes of a tool's answer depends on
    them."""
    return [path for folder in sorted(each.path for each in os.scandir(FOLDER) if each.is_dir() and (
        not names or each.name in names)) for path in sources(folder, folder, ("",))]


def tool(store, name: str) -> str:
    """The program of tools/<name>, for this computer. An installed btrc has it in built/, see flake.nix, and a checkout
    builds it when something first needs it. The store has a copy of tools/ in which it's built: btrc's own
    folder can be one where nobody writes, and a tool can use the packages beside it. A build that has something to do
    is a process of its own, because the build of another package can be what asks."""
    if os.path.isfile(there := os.path.join(ROOT, "built", name)):
        return there
    store, wants = store_of(store), os.environ.get("BTRC_TOOL", "").split()  # the tools that wait for this one
    if name in wants:
        raise BuildError("E0900", f"tools/{wants[-1]} can't be built from a package that needs tools/{name}")
    files = {}
    for path in tool_files():
        with open(path, "rb") as file:
            files[os.path.relpath(path, FOLDER).replace(os.sep, "/")] = file.read()
    home = os.path.join(store, "tools", key("tools", sorted((path, digest(data)) for path, data in files.items())))
    if not os.path.isdir(home):
        keep(home, files)
    os.utime(home)  # so that the store keeps it
    if (known := build(os.path.join(home, name), store, profile="release", only_look=True)) and known.executable:
        return known.executable
    # SDKROOT and BTRC_CC can be for another system, which is what the package that asks is built for.
    other = {"SDKROOT", *(["BTRC_CC", "BTRC_AR"] if executable_on_path("cc") else [])}
    made = subprocess.run([sys.executable, "-B", "-S", "-m", "btrc.build", os.path.join(home, name), store],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          env={**{each: value for each, value in os.environ.items() if each not in other},
                               "PYTHONPATH": os.path.dirname(ENGINE), "BTRC_TOOL": " ".join([*wants, name])})
    if made.returncode:
        raise BuildError("E0900", f"tools/{name} can't be built:\n{made.stderr.strip()}")
    return made.stdout.strip()


def ask(store, name: str, *parts: bytes) -> list[bytes]:
    """What a tool answers to one request. It starts at the first one and ends when its input does, with this process,
    so a worker and the editor pay for one start. The other side is in tools/tool-requests, which says what a message is
    made of."""
    where = store_of(store), name, os.getpid()  # a worker is a copy of the build, and has its own
    with LOCKS.setdefault(where, threading.Lock()):
        if where not in OPEN:
            OPEN[where] = subprocess.Popen([tool(store, name)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE)
        process = OPEN[where]

        def read(count: int) -> bytes:
            if len(data := process.stdout.read(count)) < count:
                raise EOFError
            return data

        def number() -> int:
            return int.from_bytes(read(4), "little")

        try:
            for data in (len(parts).to_bytes(4, "little"), *(each for part in parts for each in (
                    len(part).to_bytes(4, "little"), part))):
                process.stdin.write(data)
            process.stdin.flush()
            answer = [read(number()) for _ in range(number())]
        except (OSError, EOFError):
            said = OPEN.pop(where).communicate()[1].decode(errors="replace").strip()
            raise BuildError("E0900", f"tools/{name} ended before it answered: {said or process.returncode}") from None
    if answer[0]:
        raise Refused(*(each.decode() for each in answer))
    return answer[1:]
