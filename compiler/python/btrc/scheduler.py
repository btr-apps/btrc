"""Runs units of work as soon as their inputs are ready.

The main thread runs units from the start. Python units can also go to workers, each a
subinterpreter on its own thread with its own GIL, but a worker starts only when the queued work is
estimated to take longer than starting one. Both costs are measured on this machine and kept in the
store; the first time, with nothing measured, one worker starts to measure them. Units that run an
outside program, like the C compiler, wait on plain threads. So more workers never make a build
much slower than one.

Waiting units are taken deepest stage first: finishing a module's checks starts its C compile
sooner, and the C compiler is the slowest part of a build.
"""

from __future__ import annotations

import heapq
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from .store import Store

STAGES = ("parse", "check", "compile", "link")


@dataclass(eq=False)
class Task:
    stage: str
    order: tuple  # its place among tasks of the same stage, for the queue and the trace
    label: Callable[[], str]
    prepare: Callable[[], tuple[str, Callable[[], dict] | None] | None]  # its key and job, once its inputs are done
    finish: Callable[[bytes | None], None]
    unit: Callable[[dict], bytes] | None  # None for a lookup: a miss finishes with None instead of running anything
    process: bool = False  # runs an outside program
    keeps: bool = True  # the scheduler keeps its output under its key; otherwise `finish` keeps it
    waiting: int = 0
    then: list[Task] = field(default_factory=list)
    done: bool = False
    ran: bool = False
    skipped: bool = False
    key: str = ""
    job: dict | None = None

    def __lt__(self, other: Task) -> bool:
        return (-STAGES.index(self.stage), self.order) < (-STAGES.index(other.stage), other.order)


def direct(unit: Callable[[dict], bytes], job: dict) -> bytes:
    return unit(job)


class Scheduler:
    def __init__(self, store: Store, jobs: int, setup: str):
        self.store = store
        self.jobs = jobs
        self.setup = setup  # what a worker runs first: imports and the language
        self.tasks: list[Task] = []
        self.startable: deque[Task] = deque()  # inputs done, not yet looked up
        self.ready: list[Task] = []  # a heap of Python units nobody has started
        self.queued = dict.fromkeys(STAGES, 0)  # how many of `ready` are in each stage
        self.lock = threading.Condition()
        self.completions: queue.SimpleQueue = queue.SimpleQueue()
        self.outside: queue.SimpleQueue = queue.SimpleQueue()  # units that run an outside program
        self.unfinished = 0
        self.running = 0  # units queued or running
        self.workers: list[threading.Thread] = []
        self.waiters: list[threading.Thread] = []  # threads that wait on outside programs
        self.stopping = False
        self.spent = {stage: [0.0, 0] for stage in STAGES}  # seconds and units this build, by stage
        self.warmups: list[float] = []
        self.in_workers = 0  # units the workers ran

    def add(self, task: Task, after: list[Task] = ()) -> Task:
        """Adds a task that starts once every task in `after` is done."""
        self.tasks.append(task)
        self.unfinished += 1
        self.wait_for(task, after)
        if task.waiting == 0:
            self.startable.append(task)
        return task

    def wait_for(self, task: Task, others: list[Task]) -> None:
        """Makes a task that hasn't started wait for `others` too."""
        for other in others:
            if not other.done:
                task.waiting += 1
                other.then.append(task)

    def run(self) -> None:
        try:
            while self.unfinished:
                while not self.completions.empty():
                    self.handle(*self.completions.get())
                if self.startable:
                    self.start(self.startable.popleft())
                    continue
                self.grow()
                task = self.take(wait=False)
                if task is not None:
                    self.handle(*self.execute(task, direct))
                elif self.running:
                    self.handle(*self.completions.get())
                else:
                    raise RuntimeError("the build is waiting for work that can never start")
        finally:
            self.stop()

    def steps(self) -> list[Task]:
        """Every unit that ran or was found in the store, in the order the trace lists them."""
        return sorted((task for task in self.tasks if not task.skipped and task.unit is not None),
                      key=lambda task: (STAGES.index(task.stage), task.order))

    # Running units

    def start(self, task: Task) -> None:
        prepared = task.prepare()
        if prepared is None:
            task.skipped = True
            return self.complete(task, None)
        task.key, make_job = prepared
        output = self.store.find(task.key) if task.key else None
        if output is not None or task.unit is None:
            return self.complete(task, output)
        task.ran, task.job = True, make_job()
        self.running += 1
        if task.process and self.jobs > 1:
            self.outside.put(task)
            if len(self.waiters) < self.jobs:
                waiter = threading.Thread(target=self.wait_on_programs, name=f"btrc waiter {len(self.waiters) + 1}")
                self.waiters.append(waiter)
                waiter.start()
        else:
            with self.lock:
                heapq.heappush(self.ready, task)
                self.queued[task.stage] += 1
                self.lock.notify()

    def execute(self, task: Task, call: Callable) -> tuple:
        started = time.perf_counter()
        try:
            return task, call(task.unit, task.job), None, time.perf_counter() - started
        except Exception as error:
            return task, None, error, time.perf_counter() - started

    def handle(self, task: Task | None, output: bytes | None, error: Exception | None, seconds: float) -> None:
        if task is None:  # a worker is ready, `seconds` after it started
            self.warmups.append(seconds)
            return
        self.running -= 1
        if error is not None:
            raise RuntimeError(f"{task.stage} {task.label()}: {error}") from error
        self.spent[task.stage][0] += seconds
        self.spent[task.stage][1] += 1
        self.complete(task, output)

    def complete(self, task: Task, output: bytes | None) -> None:
        task.done = True
        self.unfinished -= 1
        if task.ran and task.keeps:
            self.store.keep(task.key, output)
        task.finish(output)
        for other in task.then:
            other.waiting -= 1
            if other.waiting == 0:
                self.startable.append(other)

    def take(self, wait: bool) -> Task | None:
        with self.lock:
            while wait and not self.ready and not self.stopping:
                self.lock.wait()
            if not self.ready:
                return None
            task = heapq.heappop(self.ready)
            self.queued[task.stage] -= 1
            return task

    def wait_on_programs(self) -> None:
        while (task := self.outside.get()) is not None:
            self.completions.put(self.execute(task, direct))

    # Workers

    def grow(self) -> None:
        """Starts a worker when the queued Python work would take longer than starting one."""
        if len(self.workers) + 1 >= self.jobs:
            return
        with self.lock:
            queued = sum(self.queued.values())
            work = sum(count * self.cost(stage) for stage, count in self.queued.items())
        warmup = self.store.costs.get("warmup")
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
            while (task := self.take(wait=True)) is not None:
                self.completions.put(self.execute(task, interpreter.call))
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
