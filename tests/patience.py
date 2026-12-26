"""A limit for what a test waits for, which counts only time in which nothing is built: on a machine with much other work, a build that
takes a minute can take an hour."""

import contextlib
import json
import queue
import time
from pathlib import Path


class Patience:
    """Lasts as long as files come into a store or into the build of a package, and then so many seconds."""

    def __init__(self, store: str | Path, build: Path | None = None, seconds: int = 300):
        self.store, self.build, self.seconds = Path(store), build, seconds
        self.last, self.end = 0, time.monotonic() + seconds

    def built(self) -> int:
        """When the last file came."""
        last = 0
        for each in (*self.store.glob("*/*"), *(self.build.rglob("*") if self.build else ())):
            with contextlib.suppress(FileNotFoundError):
                last = max(last, each.stat().st_mtime_ns)
        return last

    def is_over(self) -> bool:
        if time.monotonic() < self.end:
            return False
        before, self.last, self.end = self.last, self.built(), time.monotonic() + self.seconds
        return before == self.last


def next_message(messages: queue.Queue, environment: dict[str, str]):
    """The next thing that a server says, whose engine has the store of this environment."""
    patience = Patience(json.loads(environment["BTRC_ENGINE"])[-1])
    while not patience.is_over():
        with contextlib.suppress(queue.Empty):
            return messages.get(timeout=1)
    raise AssertionError(f"nothing was said or built for {patience.seconds} seconds")
