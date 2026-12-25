"""Runs jobs.

The main thread runs jobs while no worker is free to. Python jobs can also go to workers, each a
subinterpreter on its own thread with its own GIL, but a worker starts only when the queued work is
estimated to take longer than starting one. Both costs are measured on this machine and saved in
the cache; with nothing measured yet, one worker starts, and how long it takes to start decides
for the rest of the build. Jobs that run an outside program, like the C compiler, wait on plain
threads. So more workers never make a build much slower than one.

A worker's thread needs the main interpreter's GIL to start, and again to take each job and pass
its output back. A thread that runs Python gives its GIL to one that waits only every switch
interval: 5 ms unless a program sets it, which is as long as ten checks take. So that interval is
short while a build has workers.

Queued jobs are taken latest stage first: finishing a module's checks starts its C compile
sooner, and the C compiler is the slowest part of a build. A probe of the toolchain comes last,
since nothing waits for it.
"""

import heapq
import os
import queue
import sys
import threading
import time
from collections.abc import Callable

from .store import Store, changed

STAGES = ("probe", "bind", "parse", "check", "compile", "link")
INTERVAL = 0.0001  # the switch interval while a build has workers, in seconds
DEFAULT_WARMUP, DEFAULT_COST = 0.04, 0.002  # estimates before a fresh store has measured this machine


class Again(Exception):
    """A file that the build read is another one now, so the build starts again."""


class Job:
    """One job: `run(input)`, unless the cache has its output under `key`."""
    __slots__ = ("stage", "label", "run", "input", "key", "process", "cache", "reads", "token")

    def __init__(self, stage: str, label: str, run: Callable[[dict], bytes], input: dict, key: str = "",
                 process: bool = False, cache: bool = True, reads: dict | None = None):
        self.stage, self.label, self.run, self.input, self.key = stage, label, run, input, key
        self.process = process  # runs an outside program
        self.cache = cache  # whether the output is cached under `key` once it runs
        self.reads = reads or {}  # the files that it opens itself, with their stamps and the hashes that `key` has
        self.token = None  # whatever the caller needs back with the output

    def __lt__(self, other: Job) -> bool:
        return (-STAGES.index(self.stage), self.label) < (-STAGES.index(other.stage), other.label)


def direct(run: Callable[[dict], bytes], input: dict) -> bytes:
    return run(input)


class Pool:
    def __init__(self, store: Store, jobs: int, setup: str):
        self.store = store
        self.jobs = jobs
        self.setup = setup  # what a worker runs first: imports and the language
        self.ready: list[Job] = []  # a heap of Python jobs nobody has started
        self.queued = dict.fromkeys(STAGES, 0)  # how many of `ready` are in each stage
        self.lock = threading.Condition()
        self.completions: queue.SimpleQueue = queue.SimpleQueue()
        self.outside: queue.SimpleQueue = queue.SimpleQueue()  # jobs that run an outside program
        self.running = 0  # jobs queued or running
        self.workers: list[threading.Thread] = []
        self.idle = 0  # workers waiting for a job
        self.waiters: list[threading.Thread] = []  # threads that wait on outside programs
        self.stopping = False
        self.spent = {stage: [0.0, 0] for stage in STAGES}  # seconds and jobs this build, by stage
        self.warmups: list[float] = []
        self.in_workers = 0  # jobs the workers ran
        self.interval = sys.getswitchinterval()  # the program's own, which `stop` puts back

    def submit(self, job: Job) -> None:
        self.running += 1
        if job.process and self.jobs > 1:
            self.outside.put(job)
            if len(self.waiters) < self.jobs:
                waiter = threading.Thread(target=self.wait_on_programs, name=f"btrc waiter {len(self.waiters) + 1}")
                self.waiters.append(waiter)
                waiter.start()
        else:
            with self.lock:
                heapq.heappush(self.ready, job)
                self.queued[job.stage] += 1
                self.lock.notify()

    def next(self) -> tuple[Job, bytes] | None:
        """One finished job and its output: one that finished elsewhere, or one this thread runs.
        None when nothing is queued or running."""
        while True:
            if not self.completions.empty():
                finished = self.handle(*self.completions.get())
            elif self.running == 0:
                return None
            else:
                self.grow()
                job = None if self.idle else self.take(wait=False)
                finished = self.handle(*self.execute(job, direct)) if job else self.handle(*self.completions.get())
            if finished is not None:
                return finished

    def execute(self, job: Job, call: Callable) -> tuple:
        started, output, error = time.perf_counter(), None, None
        try:
            output = call(job.run, job.input)
        except Exception as raised:
            error = raised
        # Somebody can save a file after the build hashed it and before the job opened it. Then the output isn't what
        # `key` says, and an error can be about half of a file.
        for path, known in job.reads.items():
            if changed(path, known):
                error = Again(path)
        return job, output, error, time.perf_counter() - started

    def handle(self, job: Job | None, output: bytes | None, error: Exception | None, seconds: float):
        if job is None:  # a worker is ready, `seconds` after it started
            self.warmups.append(seconds)
            return None
        self.running -= 1
        if isinstance(error, Again):
            raise error
        if error is not None:
            raise RuntimeError(f"{job.stage} {job.label}: {error}") from error
        self.spent[job.stage][0] += seconds
        self.spent[job.stage][1] += 1
        return job, output

    def take(self, wait: bool) -> Job | None:
        with self.lock:
            while wait and not self.ready and not self.stopping:
                self.idle += 1
                self.lock.wait()
                self.idle -= 1
            if not self.ready:
                return None
            job = heapq.heappop(self.ready)
            self.queued[job.stage] -= 1
            return job

    def wait_on_programs(self) -> None:
        while (job := self.outside.get()) is not None:
            self.completions.put(self.execute(job, direct))

    # Workers

    def grow(self) -> None:
        """Starts a worker when the queued Python work would take longer than starting one."""
        if len(self.workers) + 1 >= self.jobs:
            return
        with self.lock:
            work = sum(count * self.cost(stage) for stage, count in self.queued.items())
        warmup = sum(self.warmups) / len(self.warmups) if self.warmups else self.store.costs.get(
            "warmup", DEFAULT_WARMUP)
        if work / (len(self.workers) + 1) > warmup:
            sys.setswitchinterval(INTERVAL)
            worker = threading.Thread(target=self.work, name=f"btrc worker {len(self.workers) + 1}")
            self.workers.append(worker)
            worker.start()

    def cost(self, stage: str) -> float:
        seconds, count = self.spent[stage]
        return seconds / count if count else self.store.costs.get(stage, DEFAULT_COST)

    def work(self) -> None:
        from concurrent import interpreters
        started = time.perf_counter()
        interpreter = interpreters.create()
        try:
            interpreter.exec(self.setup)
            self.completions.put((None, None, None, time.perf_counter() - started))
            while (job := self.take(wait=True)) is not None:
                self.completions.put(self.execute(job, interpreter.call))
                with self.lock:
                    self.in_workers += 1
        finally:
            interpreter.close()

    def begin_stop(self) -> None:
        """Signals workers and waiters to exit so they can close in parallel with saving build state."""
        if self.stopping:
            return
        with self.lock:
            self.stopping = True
            self.lock.notify_all()
        for _ in self.waiters:
            self.outside.put(None)

    def finish_stop(self) -> None:
        for thread in self.workers + self.waiters:
            thread.join()
        sys.setswitchinterval(self.interval)
        if self.warmups:
            self.store.costs["warmup"] = sum(self.warmups) / len(self.warmups)
        for stage in ("bind", "parse", "check"):
            if self.spent[stage][1]:
                self.store.costs[stage] = self.cost(stage)
        if log := os.environ.get("BTRC_JOB_TIMES"):  # a file to which each build adds what its jobs took, by stage
            with open(log, "a") as file:
                file.write("".join(f"{stage}\t{seconds:.4f}\t{count}\n" for stage, (seconds, count) in (
                    *self.spent.items(), ("worker", (sum(self.warmups), len(self.warmups)))) if count))

    def stop(self) -> None:
        self.begin_stop()
        self.finish_stop()
