"""What a main thread that must not wait has for its work: timers, queues that start no threads, and objects that only jobs
have.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_timer
"""

import unittest

from test_soundness import Programs

IMPORTS = """
import Library.Core.Concurrency.{Atomic, AtomicSlot, JobQueue, JobTable, MainQueue, Parallel, Timer};
import Library.Core.Time.Clock;

/// Waits until `isSo`, at most ten seconds.
bool waitFor(Function<bool()> isSo) {
	i64 end = Clock.monotonicNanos() + 10000000000;
	while (!isSo() && Clock.monotonicNanos() < end) { MainThread.waitForValues(1000000); }
	return isSo();
}
"""


class TimerTests(Programs):
    def test_a_timer_calls_once_for_each_time_that_it_is_set_and_not_before(self):
        self.prints(
            ["true 1 true", "1", "2", "2", "2"],
            "Atomic<i64> calls = Atomic<i64>(0);",
            "Atomic<i64> at = Atomic<i64>(0);",
            "Timer timer = Timer(() => { at.set(Clock.monotonicNanos()); calls.add(1); });",
            "i64 begin = Clock.monotonicNanos();",
            "timer.setAfter(20000000);",
            'Console.print(f"{waitFor(() => calls.get() == 1)} {calls.get()} {at.get() - begin >= 20000000}");',
            # The later time counts, in both directions.
            "timer.setAfter(1000000);",
            "timer.setAfter(3600000000000);",
            "Clock.sleepMillis(30);",
            "i64 early = calls.get();",
            # The timer may have been due just before it was set again.
            "Console.print(early == 2 ? 1 : early);",
            "i64 before = calls.get();",
            "timer.setAfter(1000000);",
            "waitFor(() => calls.get() > before);",
            "Console.print(calls.get() - before + 1);",
            "timer.setAfter(3600000000000);",
            "timer.clear();",
            "Clock.sleepMillis(5);",
            "Console.print(calls.get() - before + 1);",
            # A time that is over is due at once, and one that never comes doesn't overflow.
            "timer.setAfter(I64_MAX);",
            "Clock.sleepMillis(5);",
            "Console.print(calls.get() - before + 1);",
            before=IMPORTS)

    def test_a_timer_that_has_ended_never_calls_again(self):
        self.prints(
            ["0"],
            "Atomic<i64> late = Atomic<i64>(0);",
            "for (i64 i = 0; i < 2000; i += 1) {",
            "\tAtomic<bool> isOver = Atomic<bool>(false);",
            "\tif (true) {",
            "\t\tTimer timer = Timer(() => { if (isOver.get()) { late.add(1); } });",
            "\t\ttimer.setAfter(i % 50 * 1000);",
            "\t\tClock.sleepNanos(i % 7 * 5000);",
            "\t}",
            "\tisOver.set(true);",
            "}",
            "Clock.sleepMillis(5);",
            "Console.print(late.get());",
            before=IMPORTS)

    def test_many_threads_set_many_timers(self):
        self.prints(
            ["true"],
            "Vector<Atomic<i64>> calls = [];",
            "Vector<Timer> timers = [];",
            "for (i64 i = 0; i < 64; i += 1) {",
            "\tAtomic<i64> count = Atomic<i64>(0);",
            "\tcalls.push(count);",
            "\ttimers.push(Timer(() => { count.add(1); }));",
            "}",
            "Parallel.forRange(0, 6400, (i64 i) => { timers[i % 64].setAfter(i % 100 * 1000); });",
            "Console.print(waitFor(() => {",
            "\tfor count in calls { if (count.get() == 0) { return false; } }",
            "\treturn true;",
            "}));",
            before=IMPORTS)


class MainThreadWorkTests(Programs):
    def test_a_handler_makes_a_queue_whose_jobs_run_once_the_threads_are_there(self):
        self.prints(
            ["true 5050", "true"],
            "i64 sum = 0;",
            "MainQueue<i64> results = MainQueue<i64>((number) => { sum += number; });",
            "UnstartedJobQueue<i64> jobs = made(results.sender);",
            "for (i64 i = 1; i <= 100; i += 1) { jobs.add(i); }",
            'Console.print(f"{waitFor(() => sum == 5050)} {sum}");',
            "jobs.close();",
            "Console.print(jobs.add(1).isNone);",
            before=IMPORTS + """
/// A handler can't wait, and so it can't start threads.
@ui UnstartedJobQueue<i64> made(MainSender<i64> sender) {
	return UnstartedJobQueue<i64>(JobGroup(), 128, (i64 number, RunningJob job) => { sender.send(number); });
}
""")

    def test_an_object_of_a_table_ends_in_the_job_that_lets_go_of_it(self):
        self.prints(
            ["true", "true 40 0", "false true"],
            # Each queue adds to an object of its own, in 40 tables' places at once.
            "Vector<JobQueue<i64>> queues = [];",
            "Vector<i64> numbers = [];",
            "Atomic<i64> done = Atomic<i64>(0);",
            "Atomic<i64> right = Atomic<i64>(0);",
            "for (i64 i = 0; i < 40; i += 1) {",
            "\ti64 number = newJobNumber();",
            "\tnumbers.push(number);",
            "\tqueues.push(JobQueue<i64>(JobGroup(1), 128, (i64 step, RunningJob job) => {",
            "\t\tKept kept = Places.all.tryTake(number) || Kept();",
            "\t\tkept.sum += step;",
            "\t\tif (step < 100) { Places.all.put(number, kept); return; }",
            "\t\tright.add(kept.sum == 5050 ? 1 : 0);",
            "\t\tdone.add(1);",
            "\t}));",
            "}",
            "for (i64 step = 1; step <= 100; step += 1) { for queue in queues { queue.add(step); } }",
            "Console.print(waitFor(() => done.get() == 40));",
            'Console.print(f"{waitFor(() => Kept.open.get() == 0)} {right.get()} {Kept.open.get()}");',
            "Places.all.put(numbers[0], Kept());",
            "Places.all.put(numbers[1], Kept());",
            'Console.print(f"{Places.all.tryTake(numbers[1]) == null} {Places.all.tryTake(numbers[1]) == null}");',
            "Places.all.tryTake(numbers[0]);",
            before=IMPORTS + """
class Kept {
	static Atomic<i64> open = Atomic<i64>(0);
	public i64 sum = 0;
	public Kept() { Kept.open.add(1); }
	@send ~Kept() { Kept.open.add(-1); }
}

class Places {
	static JobTable<Kept> all = JobTable<Kept>();
}
""")


if __name__ == "__main__":
    unittest.main()
