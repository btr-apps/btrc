"""Runs units of work.

The main thread runs units while no worker is free to. Python units can also go to workers, each a
subinterpreter on its own thread with its own GIL, but a worker starts only when the queued work is
estimated to take longer than starting one. Both costs are measured on this machine and kept in the
store; with nothing measured yet, one worker starts, and its start sets the pace for the rest of the
build. Units that run an outside program, like the C compiler, wait on plain threads. So more
workers never make a build much slower than one.

Queued units are taken deepest stage first: finishing a module's checks starts its C compile
sooner, and the C compiler is the slowest part of a build. A probe of the toolchain comes last,
since nothing waits for it.
"""

from __future__ import annotations

import heapq
import queue
import threading
import time
from collections.abc import Callable

from .store import Store

STAGES = ("probe", "parse", "check", "compile", "link")


class Job:
    """A unit of work: run `unit` on `job`, unless the store holds its output under `key`."""
    __slots__ = ("stage", "label", "unit", "job", "key", "process", "keep", "token")

    def __init__(self, stage: str, label: str, unit: Callable[[dict], bytes], job: dict, key: str = "",
                 process: bool = False, keep: bool = True):
        self.stage, self.label, self.unit, self.job, self.key = stage, label, unit, job, key
        self.process = process  # runs an outside program
        self.keep = keep  # whether the output is kept under `key` once it runs
        self.token = None  # whatever the caller needs back with the output

    def __lt__(self, other: Job) -> bool:
        return (-STAGES.index(self.stage), self.label) < (-STAGES.index(other.stage), other.label)


def direct(unit: Callable[[dict], bytes], job: dict) -> bytes:
    return unit(job)


class Pool:
    def __init__(self, store: Store, jobs: int, setup: str):
        self.store = store
        self.jobs = jobs
        self.setup = setup  # what a worker runs first: imports and the language
        self.ready: list[Job] = []  # a heap of Python units nobody has started
        self.queued = dict.fromkeys(STAGES, 0)  # how many of `ready` are in each stage
        self.lock = threading.Condition()
        self.completions: queue.SimpleQueue = queue.SimpleQueue()
        self.outside: queue.SimpleQueue = queue.SimpleQueue()  # units that run an outside program
        self.running = 0  # units queued or running
        self.workers: list[threading.Thread] = []
        self.idle = 0  # workers waiting for a unit
        self.waiters: list[threading.Thread] = []  # threads that wait on outside programs
        self.stopping = False
        self.spent = {stage: [0.0, 0] for stage in STAGES}  # seconds and units this build, by stage
        self.warmups: list[float] = []
        self.in_workers = 0  # units the workers ran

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
        """One finished unit and its output: one that finished elsewhere, or one this thread runs.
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
        started = time.perf_counter()
        try:
            return job, call(job.unit, job.job), None, time.perf_counter() - started
        except Exception as error:
            return job, None, error, time.perf_counter() - started

    def handle(self, job: Job | None, output: bytes | None, error: Exception | None, seconds: float):
        if job is None:  # a worker is ready, `seconds` after it started
            self.warmups.append(seconds)
            return None
        self.running -= 1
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
            queued = sum(self.queued.values())
            work = sum(count * self.cost(stage) for stage, count in self.queued.items())
        warmup = sum(self.warmups) / len(self.warmups) if self.warmups else self.store.costs.get("warmup")
        if warmup is None:
            wanted = queued > 1 and not self.workers
        else:
            wanted = work / (len(self.workers) + 1) > warmup
        if wanted:
            worker = threading.Thread(target=self.work, name=f"btrc worker {len(self.workers) + 1}")
            self.workers.append(worker)
            worker.start()

    def cost(self, stage: str) -> float:
        seconds, count = self.spent[stage]
        return seconds / count if count else self.store.costs.get(stage, 0.0)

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

    def stop(self) -> None:
        with self.lock:
            self.stopping = True
            self.lock.notify_all()
        for _ in self.waiters:
            self.outside.put(None)
        for thread in self.workers + self.waiters:
            thread.join()
        if self.warmups:
            self.store.costs["warmup"] = sum(self.warmups) / len(self.warmups)
        for stage in ("parse", "check"):
            if self.spent[stage][1]:
                self.store.costs[stage] = self.cost(stage)
