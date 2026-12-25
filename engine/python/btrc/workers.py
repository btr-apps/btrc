"""What runs Python jobs beside the main thread.

A worker is a copy of this process, which has the engine and the language already: it's there after 1 to 3 ms, where
another interpreter needs 150 to load both again. But a copy of a process with several threads can hang, since it has
the locks and the open pipes of threads that it hasn't got. So a build is copied once, before it has a second thread,
and that copy makes the workers when they're needed. On Windows, and in a program that has threads of its own, a worker
is a subinterpreter on its own thread with its own GIL.
"""

import marshal
import os
import threading
from collections.abc import Callable

from .store import Store, changed

MOST = 32  # copies: each takes two of the files that a process can have open, which are 256 on macOS


def send(file, value) -> None:
    data = marshal.dumps(value)
    file.write(len(data).to_bytes(8) + data)
    file.flush()


def receive(file):
    return marshal.loads(file.read(int.from_bytes(file.read(8))))  # an EOFError if the other side has ended


def only(*kept: int) -> None:
    """Closes every file but the standard ones and these: a pipe ends when all processes have closed it."""
    ends = [2, *sorted(kept), max(map(int, os.listdir("/dev/fd"))) + 1]
    for low, high in zip(ends, ends[1:]):
        os.closerange(low + 1, high)


def perform(store: Store, jobs: list[tuple]) -> list[tuple]:
    """Runs jobs where this is called, each `run(given)`, and puts what they make under `key` into the store. For each
    its output, what went wrong, and a file that isn't any more what the build hashed. Somebody can save one before the
    job opens it. Then the output isn't what `key` says, and an error can be about half of a file."""
    def moved(reads: dict) -> str | None:
        return next((path for path, known in reads.items() if changed(path, known)), None)

    done = []
    for run, given, key, damaged, reads in jobs:
        output, wrong = None, ""
        try:
            output = run(given)
            if key and not moved(reads):
                store.write_entry(key, output, damaged)
        except Exception as error:
            wrong = str(error) if isinstance(error, RuntimeError) else f"{type(error).__name__}: {error}"
        done.append((output, wrong, moved(reads)))
    return done


class Copies:
    def __init__(self, count: int, runs: list[Callable], store: Store):
        self.runs, self.store = {run.__name__: run for run in runs}, store
        self.pipes = [(*os.pipe(), *os.pipe()) for _ in range(count)]  # for each worker its jobs, and its answers
        wanted, self.wanted = os.pipe()  # the numbers of the workers that shall start
        self.process = os.fork()
        if self.process == 0:
            try:
                self.serve(wanted)
            finally:
                os._exit(0)
        for file in (wanted, *(end for jobs, _, _, answer in self.pipes for end in (jobs, answer))):
            os.close(file)
        self.files = [(open(tell, "wb"), open(hear, "rb")) for _, tell, hear, _ in self.pipes]

    def serve(self, wanted: int) -> None:
        only(wanted, *(end for jobs, _, _, answer in self.pipes for end in (jobs, answer)))
        while number := os.read(wanted, 1):
            jobs, _, _, answer = self.pipes[number[0]]
            if os.fork() == 0:
                only(jobs, answer)
                return self.work(open(jobs, "rb"), open(answer, "wb"))
            os.close(jobs)
            os.close(answer)  # so its other side ends when the worker does
        while True:  # until it has none left, which is an error
            os.wait()

    def work(self, jobs, answers) -> None:
        while True:
            send(answers, perform(self.store, [(self.runs[name], *job) for name, *job in receive(jobs)]))

    def start(self, number: int) -> Callable:
        """Starts a worker, and returns what runs jobs there."""
        os.write(self.wanted, bytes([number]))
        tell, hear = self.files[number]

        def call(jobs: list[tuple]) -> list[tuple]:
            send(tell, [(run.__name__, *job) for run, *job in jobs])
            return receive(hear)
        return call

    def close(self) -> None:
        for file in (each for pair in self.files for each in pair):
            file.close()
        os.close(self.wanted)
        os.waitpid(self.process, 0)


def copies(count: int, runs: list[Callable], store: Store) -> Copies | None:
    alone = count > 1 and os.name == "posix" and threading.active_count() == 1
    return Copies(min(count, MOST), runs, store) if alone else None
