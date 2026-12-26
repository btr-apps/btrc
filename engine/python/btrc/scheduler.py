"""Runs jobs.

The main thread asks for jobs, and runs them itself while few are waiting. With more it only hands them out to workers
(see workers.py), which each have a thread here. Jobs that run an outside program, like the C compiler, wait on threads
too.

A worker's thread needs the GIL to take jobs and to pass their output back, and can wait for it as long as a check
takes. So a worker takes several jobs at once.

Queued jobs are taken latest stage first: finishing a module's checks starts its C compile sooner, and the C compiler is
the slowest part of a build. A probe of the toolchain comes last, since nothing waits for it.
"""

import heapq
import os
import queue
import threading
import time
from collections.abc import Callable
from contextlib import closing
from functools import partial

from .store import Store
from .workers import Copies, perform

STAGES = ("probe", "bind", "parse", "check", "compile", "link")
GROUP = 4  # how many jobs a worker takes at most
FILES = 8  # how many one start of the C compiler gets: more save little, and a build waits for the last ones
MOST = 60  # jobs at once: a build has four pipes for each, and a process on macOS can have 256 files open
LOADING = 40  # how many checks take as long as the start of a worker that has to load the engine


class Again(Exception):
    """A file that the build read is another one now, so the build starts again."""


class Job:
    """One job: `run(input)`, unless the cache has its output under `key`."""
    __slots__ = ("stage", "label", "run", "input", "key", "process", "cache", "reads", "several", "token")

    def __init__(self, stage: str, label: str, run: Callable[[dict], bytes], input: dict, key: str = "",
                 process: bool = False, cache: bool = True, reads: dict | None = None,
                 several: Callable[[list[dict]], list[bytes]] | None = None):
        self.stage, self.label, self.run, self.input, self.key = stage, label, run, input, key
        self.process = process  # runs an outside program
        self.cache = cache  # whether the output is cached under `key` once it runs
        self.reads = reads or {}  # the files that it opens itself, with their stamps and the hashes that `key` has
        self.several = several  # does what `run` does for the inputs of several jobs with one start of the program
        self.token = None  # whatever the caller needs back with the output

    def __lt__(self, other: Job) -> bool:
        return (-STAGES.index(self.stage), self.label) < (-STAGES.index(other.stage), other.label)


class Pool:
    def __init__(self, store: Store, jobs: int, setup: str, runs: list[Callable] = ()):
        self.store = store
        self.direct = partial(perform, store)  # runs jobs where it is called
        self.jobs = jobs
        self.setup = setup  # what a worker runs first if it's no copy: imports and the language
        alone = jobs > 1 and os.name == "posix" and threading.active_count() == 1
        self.copies = Copies(jobs, runs, store) if alone else None
        self.ready: list[Job] = []  # a heap of Python jobs nobody has started
        self.lock = threading.Condition()
        self.completions: queue.SimpleQueue = queue.SimpleQueue()
        self.outside: list[Job] = []  # jobs that run an outside program and that nobody has started
        self.programs = threading.Condition()  # guards `outside` and `shared`
        self.shared = 0  # programs that run for jobs with `several`
        self.running = 0  # jobs queued or running
        self.python = 0  # those of them that run Python
        self.workers: list[threading.Thread] = []
        self.idle = 0  # workers waiting for a job
        self.waiters: list[threading.Thread] = []  # threads that wait on outside programs
        self.stopping = False
        self.spent = {stage: [0.0, 0] for stage in STAGES}  # seconds and jobs this build, by stage
        self.in_workers = 0  # jobs the workers ran

    def submit(self, job: Job) -> None:
        self.running += 1
        if job.process and self.jobs > 1:
            with self.programs:
                self.outside.append(job)
                self.programs.notify()
            if len(self.waiters) < self.jobs:
                self.begin(self.waiters, self.wait_on_programs, "waiter")
        else:
            self.python += not job.process
            with self.lock:
                heapq.heappush(self.ready, job)
                self.lock.notify()

    def next(self, wait: bool) -> tuple[Job, bytes] | None:
        """A job that has finished, and its output. With `wait`, one that this thread runs or waits for, and None when
        nothing is queued or running."""
        if wait and self.running:
            self.grow()
            if not self.idle and not (self.copies and self.workers) and (jobs := self.take(wait=False)):
                self.execute(jobs, self.direct)
        elif wait or self.completions.empty():
            return None
        return self.handle(*self.completions.get())

    def execute(self, jobs: list[Job], call: Callable[[list[tuple]], list[tuple]]) -> None:
        started = time.perf_counter()
        parts = [(job.run, job.input, job.cache and job.key, job.key in self.store.damaged, job.reads) for job in jobs]
        try:
            done = call(parts)
        except Exception as lost:  # the worker, and not one of the jobs
            done = [(None, f"{type(lost).__name__}: {lost}", None)] * len(jobs)
        seconds = (time.perf_counter() - started) / len(jobs)
        for job, result in zip(jobs, done):
            self.completions.put((job, seconds, *result))

    def handle(self, job: Job, seconds: float, output: bytes, wrong: str, moved: str | None) -> tuple[Job, bytes]:
        self.running -= 1
        if not job.process:
            self.python -= 1
            if self.python < self.jobs and self.outside:
                with self.programs:
                    self.programs.notify_all()
        if moved:
            raise Again(moved)
        if wrong:
            raise RuntimeError(f"{job.stage} {job.label}: {wrong}")
        self.spent[job.stage][0] += seconds
        self.spent[job.stage][1] += 1
        return job, output

    def take(self, wait: bool) -> list[Job]:
        """The next jobs for a worker, or one for the main thread. A worker gets fewer when not many are left."""
        with self.lock:
            while wait and not self.ready and not self.stopping:
                self.idle += 1
                self.lock.wait()
                self.idle -= 1
            most = min(len(self.ready) // (2 * self.jobs), GROUP) if wait else 1
            return [heapq.heappop(self.ready) for _ in range(max(most, 1))] if self.ready else []

    def begin(self, threads: list, run: Callable[[int], None], what: str) -> None:
        thread = threading.Thread(target=run, args=(len(threads),), name=f"btrc {what} {len(threads) + 1}")
        threads.append(thread)
        thread.start()

    def wait_on_programs(self, _: int) -> None:
        while jobs := self.take_programs():
            self.execute(jobs, partial(self.together, jobs[0].several) if len(jobs) > 1 else self.direct)
            with self.programs:
                self.shared -= jobs[0].several is not None

    def together(self, several: Callable, jobs: list[tuple]) -> list[tuple]:
        try:
            outputs = several([given for _, given, *_ in jobs])
        except Exception:  # each alone says which of them is wrong
            return self.direct(jobs)
        return self.direct([(lambda _, made=made: made, *rest) for made, (_, *rest) in zip(outputs, jobs)])

    def take_programs(self) -> list[Job]:
        """The jobs of the next program to start. Those that can share one wait while every processor has Python to run,
        except for a few programs, and then the processors that are free divide them."""
        with self.programs:
            while not self.stopping:
                free = max(self.jobs - self.python, self.jobs // 4, 1) - self.shared
                alone = next((job for job in self.outside if not job.several), None)
                share = min(-(-len(self.outside) // free), FILES) if free > 0 else 0
                jobs = [alone] if alone else self.outside[:share]
                if jobs:
                    self.shared += not alone
                    self.outside = [job for job in self.outside if job not in jobs]
                    return jobs
                self.programs.wait()
        return []

    # Workers

    def grow(self) -> None:
        """Starts a worker for each job that waits, or for as many jobs as take longer than its start."""
        each = 1 if self.copies else LOADING
        while len(self.workers) < self.jobs - (not self.copies) and len(self.ready) > max(len(self.workers), 1) * each:
            self.begin(self.workers, self.work, "worker")

    def work(self, number: int) -> None:
        if self.copies:
            return self.serve(self.copies.start(number))
        from concurrent import interpreters
        with closing(interpreters.create()) as interpreter:
            interpreter.exec(self.setup)
            self.serve(lambda jobs: self.direct([(partial(interpreter.call, run), *job) for run, *job in jobs]))

    def serve(self, call: Callable[[list[tuple]], list[tuple]]) -> None:
        while jobs := self.take(wait=True):
            self.execute(jobs, call)
            with self.lock:
                self.in_workers += len(jobs)

    def stop(self) -> None:
        with self.lock, self.programs:
            self.stopping = True
            self.lock.notify_all()
            self.programs.notify_all()
        for thread in self.workers + self.waiters:
            thread.join()
        if self.copies:
            self.copies.close()
        if log := os.environ.get("BTRC_JOB_TIMES"):  # a file to which each build adds what its jobs took, by stage
            with open(log, "a") as file:
                file.write("".join(f"{stage}\t{seconds:.4f}\t{count}\n"
                                   for stage, (seconds, count) in self.spent.items() if count))
