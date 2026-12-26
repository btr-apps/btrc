"""A limit for what a test waits for, which counts only time in which nothing is built: on a machine with much other work, a build that
takes a minute can take an hour."""

import contextlib
import json
import queue
import socket
import subprocess
import time
from pathlib import Path


class Patience:
    """Lasts as long as files come into a store or into the build of a package, and then so many seconds."""

    def __init__(self, store: str | Path, build: Path | None = None, seconds: int = 300):
        self.store, self.build, self.seconds = Path(store), build, seconds
        self.end = time.monotonic() + seconds

    def quiet(self) -> float:
        """How many seconds ago the last file came."""
        last = 0.0
        for each in (*self.store.glob("*/*"), *(self.build.rglob("*") if self.build else ())):
            with contextlib.suppress(FileNotFoundError):
                last = max(last, each.stat().st_mtime)
        return time.time() - last

    def is_over(self) -> bool:
        if time.monotonic() < self.end:
            return False
        rest = self.seconds - self.quiet()
        self.end = time.monotonic() + rest
        return rest <= 0


def connection_of(process: subprocess.Popen, listener: socket.socket, seconds: float) -> socket.socket:
    """The connection that a program of the test makes to `listener`. If it ends without one, the test fails with what the program said."""
    listener.settimeout(0.2)
    end = time.monotonic() + seconds
    while True:
        ended = process.poll()
        with contextlib.suppress(TimeoutError):
            wire = listener.accept()[0]
            wire.settimeout(seconds)
            return wire
        if ended is not None or time.monotonic() > end:
            process.kill()
            output, errors = process.communicate()
            raise AssertionError(f"the program made no connection. {'It still ran' if ended is None else f'It ended with {ended}'} and said "
                                 f"{output!r} and {errors!r}")


def next_message(messages: queue.Queue, environment: dict[str, str]):
    """The next thing that a server says, whose engine has the store of this environment."""
    patience = Patience(json.loads(environment["BTRC_ENGINE"])[-1])
    while not patience.is_over():
        with contextlib.suppress(queue.Empty):
            return messages.get(timeout=1)
    raise AssertionError(f"nothing was said or built for {patience.seconds} seconds")
