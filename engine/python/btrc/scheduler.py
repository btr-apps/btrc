"""Runs jobs.

The main thread asks for jobs. Each thread of the pool stands for a processor: it runs the jobs that start an outside
program, like the C compiler, and has a worker (see workers.py) for those that run Python. The main thread runs a job
itself if no other waits, and helps until there are workers if those have to load the engine first.

A thread first takes a program for which others wait, then Python, the latest stage first, and then files for the C
compiler. A start of that compiler takes as long as the C of four modules, so the files wait while there is Python to
run, and then share starts. A thread needs the GIL to take jobs and to pass their output back, and can wait for it as
long as a check takes, so a worker takes several checks at once too.
"""

import heapq
import os
import queue
import threading
import time
from collections.abc import Callable
from functools import cache, partial

from .store import Store
from .workers import Copies, Started, perform

STAGES = ("probe", "bind", "parse", "check", "compile", "link")
PROGRAM, PYTHON, SHARED = range(3)  # the kinds of jobs, in the order in which a thread takes them
GROUP = 4  # how many jobs a worker takes at most
FILES = 8  # how many one start of the C compiler gets: more save little, and a build waits for the last ones
MOST = 60  # jobs at once: a build has four pipes for each, and a process on macOS can have 256 files open
LOADING = 0.1  # seconds that jobs have to take before workers start that aren't copies, about as long as their start


class Again(Exception):
    """A file that the build read is another one now, so the build starts again."""


class Job:
    """One job: `run(input)`, unless the cache has its output under `key`."""
    __slots__ = ("stage", "label", "run", "input", "key", "kind", "cache", "reads", "several", "token")

    def __init__(self, stage: str, label: str, run: Callable[[dict], bytes], input: dict, key: str = "",
                 process: bool = False, cache: bool = True, reads: dict | None = None,
                 several: Callable[[list[dict]], list[bytes]] | None = None):
        self.stage, self.label, self.run, self.input, self.key = stage, label, run, input, key
        self.kind = SHARED if several else PROGRAM if process else PYTHON
        self.cache = cache  # whether the output is cached under `key` once it runs
        self.reads = reads or {}  # the files that it opens itself, with their stamps and the hashes that `key` has
        self.several = several  # does what `run` does for the inputs of several jobs with one start of the program
        self.token = None  # whatever the caller needs back with the output

    def __lt__(self, other: Job) -> bool:
        return (self.kind, -STAGES.index(self.stage), self.label) < (
            other.kind, -STAGES.index(other.stage), other.label)


class Pool:
    def __init__(self, store: Store, jobs: int, setup: str, runs: list[Callable] = ()):
        self.store, self.jobs = store, jobs
        self.direct = partial(perform, store)  # runs jobs where it is called
        self.setup, self.runs = setup, runs  # what a worker runs first if it's no copy, and the jobs that it can do
        self.made: Copies | Started | None = None  # what starts the workers
        self.ready: list[Job] = []  # a heap of the jobs that nobody has started
        self.lock = threading.Condition()
        self.completions: queue.SimpleQueue = queue.SimpleQueue()
        self.running = 0  # jobs queued or running
        self.threads: list[threading.Thread] = []
        self.idle = 0  # threads that wait for a job
        self.stopping = False
        self.spent = {stage: [0.0, 0] for stage in STAGES}  # seconds and jobs this build, by stage
        self.in_workers = 0  # jobs the workers ran

    def submit(self, job: Job) -> None:
        self.running += 1
        with self.lock:
            heapq.heappush(self.ready, job)
            self.lock.notify()

    def next(self, wait: bool) -> tuple[Job, bytes] | None:
        """A job that has finished, and its output. With `wait`, one that this thread runs or waits for, and None when
        nothing is queued or running."""
        if wait and self.running:
            if self.shared and self.made is None:  # an edit often needs no thread, and this has to be before the first
                self.copied = os.name == "posix" and threading.active_count() == 1
                self.made = Copies(self.jobs, self.runs, self.store) if self.copied else Started(self.setup)
            for number in range(len(self.threads), min(self.running, self.jobs) if self.shared else 0):
                self.threads.append(threading.Thread(target=self.serve, args=(number,), name=f"btrc job {number + 1}"))
                self.threads[-1].start()
            if jobs := self.take(main=True):
                self.execute(jobs, self.direct)
        elif wait or self.completions.empty():
            return None
        return self.handle(*self.completions.get())

    @property
    def shared(self) -> bool:
        """Whether there are jobs for more than the main thread."""
        return min(self.running, self.jobs) > 1

    def may(self, job: Job, main: bool) -> bool:
        """Whether the main thread or another one can run a job now."""
        if main and self.shared:
            return job.kind == PYTHON and (len(self.ready) == 1 or not (self.copied or self.in_workers))
        return main or self.copied or job.kind != PYTHON or sum(took for took, _ in self.spent.values()) > LOADING

    def take(self, main: bool) -> list[Job]:
        """The next jobs for a thread, which waits for them. The main thread gets one, or none."""
        with self.lock:
            while not self.stopping and not (self.ready and self.may(self.ready[0], main)):
                if main:
                    return []
                self.idle += 1
                self.lock.wait()
                self.idle -= 1
            if self.stopping:
                return []
            kind, waiting = self.ready[0].kind, len(self.ready)
            most = min(-(-waiting // (self.idle + 1)), FILES) if kind == SHARED else (
                min(waiting // (2 * self.jobs), GROUP) if kind == PYTHON and not main else 1)
            jobs = [heapq.heappop(self.ready)]
            while len(jobs) < most and self.ready[0].kind == kind:
                jobs.append(heapq.heappop(self.ready))
            if main:
                self.lock.notify_all()  # what is next now can be for one of them
            return jobs

    def execute(self, jobs: list[Job], python: Callable[[list[tuple]], list[tuple]]) -> None:
        started, first = time.perf_counter(), jobs[0]
        call = python if first.kind == PYTHON else partial(self.together, first.several) if jobs[1:] else self.direct
        parts = [(job.run, job.input, job.cache and job.key, job.key in self.store.damaged, job.reads) for job in jobs]
        try:
            done = call(parts)
        except Exception as lost:  # the worker, and not one of the jobs
            done = [(None, f"its worker has ended ({type(lost).__name__}: {lost})", None)] * len(jobs)
        seconds = (time.perf_counter() - started) / len(jobs)
        for job, result in zip(jobs, done):
            self.completions.put((job, seconds, *result))

    def together(self, several: Callable, jobs: list[tuple]) -> list[tuple]:
        try:
            outputs = several([given for _, given, *_ in jobs])
        except Exception:  # each alone says which of them is wrong
            return self.direct(jobs)
        return self.direct([(lambda _, made=made: made, *rest) for made, (_, *rest) in zip(outputs, jobs)])

    def handle(self, job: Job, seconds: float, output: bytes, wrong: str, moved: str | None) -> tuple[Job, bytes]:
        self.running -= 1
        if moved:
            raise Again(moved)
        if wrong:
            raise RuntimeError(f"{job.stage} {job.label}: {wrong}")
        self.spent[job.stage][0] += seconds
        self.spent[job.stage][1] += 1
        return job, output

    def serve(self, number: int) -> None:
        """What a thread does."""
        worker = cache(partial(self.made.start, number))  # it starts when it gets its first job
        while jobs := self.take(main=False):
            self.execute(jobs, lambda parts: worker()(parts))
            with self.lock:
                self.in_workers += len(jobs) * (jobs[0].kind == PYTHON)

    def stop(self) -> None:
        with self.lock:
            self.stopping = True
            self.lock.notify_all()
        for thread in self.threads:
            thread.join()
        if self.made:
            self.made.close()
        if log := os.environ.get("BTRC_JOB_TIMES"):  # a file to which each build adds what its jobs took, by stage
            with open(log, "a") as file:
                file.write("".join(f"{stage}\t{seconds:.4f}\t{count}\n"
                                   for stage, (seconds, count) in self.spent.items() if count))
