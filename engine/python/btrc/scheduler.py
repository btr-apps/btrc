"""Runs jobs.

The main thread asks for jobs, and runs them itself while few are waiting. With more it only hands them out to workers
(see workers.py), which each have a thread here. Jobs that run an outside program, like the C compiler, wait on threads
too.

A worker's thread needs the GIL to take jobs and to pass their output back. A thread that runs Python gives its GIL to
one that waits only every switch interval: 5 ms unless a program sets it, which is as long as a check takes. So that
interval is short while a build has workers, and a worker takes several jobs at once.

Queued jobs are taken latest stage first: finishing a module's checks starts its C compile sooner, and the C compiler is
the slowest part of a build. A probe of the toolchain comes last, since nothing waits for it.
"""

import heapq
import os
import queue
import sys
import threading
import time
from collections.abc import Callable
from functools import partial

from .store import Store
from .workers import Copies, perform

STAGES = ("probe", "bind", "parse", "check", "compile", "link")
INTERVAL = 0.0001  # the switch interval while a build has workers, in seconds
GROUP = 4  # how many jobs a worker takes at most
FILES = 8  # how many one start of the C compiler gets: more save little, and a build waits for the last ones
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
    def __init__(self, store: Store, jobs: int, setup: str, copies: Copies | None = None):
        self.store = store
        self.jobs = jobs
        self.setup = setup  # what a worker runs first if it's no copy: imports and the language
        self.copies = copies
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
        self.spent = {stage: [0.0, 0] for stage in (*STAGES, "worker")}  # seconds and jobs this build, by stage
        self.in_workers = 0  # jobs the workers ran
        self.interval = sys.getswitchinterval()  # the program's own, which `stop` puts back

    def submit(self, job: Job) -> None:
        self.running += 1
        if job.process and self.jobs > 1:
            with self.programs:
                self.outside.append(job)
                self.programs.notify()
            if len(self.waiters) < self.jobs:
                waiter = threading.Thread(target=self.wait_on_programs, name=f"btrc waiter {len(self.waiters) + 1}")
                self.waiters.append(waiter)
                waiter.start()
        else:
            self.python += not job.process
            with self.lock:
                heapq.heappush(self.ready, job)
                self.lock.notify()

    def finished(self) -> tuple[Job, bytes] | None:
        """A job that has finished elsewhere, and its output."""
        return None if self.completions.empty() else self.handle(*self.completions.get())

    def next(self) -> tuple[Job, bytes] | None:
        """A finished job and its output: one that this thread runs, or one that it waits for. None when nothing is
        queued or running."""
        if not self.running:
            return None
        self.grow()
        if not self.idle and not (self.copies and self.workers) and (jobs := self.take(wait=False)):
            self.execute(jobs, self.direct)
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

    def direct(self, jobs: list[tuple]) -> list[tuple]:
        return perform(self.store, jobs)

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

    def wait_on_programs(self) -> None:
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
        most = len(self.copies.files) if self.copies else self.jobs - 1
        while len(self.workers) < most and len(self.ready) > max(len(self.workers), 1) * each:
            sys.setswitchinterval(INTERVAL)
            number = len(self.workers)
            worker = threading.Thread(target=self.work, args=(number,), name=f"btrc worker {number + 1}")
            self.workers.append(worker)
            worker.start()

    def work(self, number: int) -> None:
        started, interpreter = time.perf_counter(), None
        try:
            if self.copies:
                call = self.copies.start(number)
            else:
                from concurrent import interpreters
                interpreter = interpreters.create()
                interpreter.exec(self.setup)

                def call(jobs: list[tuple]) -> list[tuple]:
                    return self.direct([(partial(interpreter.call, run), *job) for run, *job in jobs])
            with self.lock:
                self.spent["worker"] = [self.spent["worker"][0] + time.perf_counter() - started, number + 1]
            while jobs := self.take(wait=True):
                self.execute(jobs, call)
                with self.lock:
                    self.in_workers += len(jobs)
        finally:
            if interpreter:
                interpreter.close()

    def begin_stop(self) -> None:
        """Signals workers and waiters to exit so they can close in parallel with saving build state."""
        with self.lock:
            self.stopping = True
            self.lock.notify_all()
        with self.programs:
            self.programs.notify_all()

    def stop(self) -> None:
        self.begin_stop()
        for thread in self.workers + self.waiters:
            thread.join()
        if self.copies:
            self.copies.close()
        sys.setswitchinterval(self.interval)
        if log := os.environ.get("BTRC_JOB_TIMES"):  # a file to which each build adds what its jobs took, by stage
            with open(log, "a") as file:
                file.write("".join(f"{stage}\t{seconds:.4f}\t{count}\n"
                                   for stage, (seconds, count) in self.spent.items() if count))
