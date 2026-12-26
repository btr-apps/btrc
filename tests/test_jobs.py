"""The queue of jobs: their order while they are moved and taken back, handles, closing, and what it costs."""

import tempfile
import unittest
from pathlib import Path

from shared_tools import thread_sanitizer
from test_build import run_program
from test_soundness import Programs

HELPERS = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.{Atomic, JobQueue, Mutex, Parallel};
import Library.Core.Memory.Runtime;


class Ends {
	Atomic<i64> ends;
	public Ends(Atomic<i64> ends) { self.ends = ends; }
	public ~Ends() { self.ends.add(1); }
	@send public void keep() {}
}

struct TileJob { Ends owner; i64 at; }

/// A job that the model knows of.
class Known {
	public Handle<i64> handle;
	public i64 number;
	public i64 priority;
	public i64 distance;
	public Known(Handle<i64> handle, i64 number, i64 priority, i64 distance) {
		self.handle = handle;
		self.number = number;
		self.priority = priority;
		self.distance = distance;
	}
	public bool isBefore(Known other) {
		if (self.priority != other.priority) { return self.priority < other.priority; }
		return self.distance != other.distance ? self.distance < other.distance : self.number < other.number;
	}
}

JobPriority priorityOf(i64 n) {
	return n == 0 ? JobPriority.Critical : n == 1 ? JobPriority.Visible : n == 2 ? JobPriority.Prefetch : JobPriority.Background;
}

/// A queue whose jobs wait until the gate opens.
class Held {
	public JobGroup group;
	private Atomic<i64> gate;
	public Mutex<Vector<i64>> ran;
	public JobQueue<i64> jobs;
	public Held(i64 capacity) {
		Atomic<i64> gate = Atomic<i64>(0);
		Mutex<Vector<i64>> ran = Mutex<Vector<i64>>([]);
		JobGroup group = JobGroup(1, 2);
		self.gate = gate;
		self.ran = ran;
		self.group = group;
		self.jobs = JobQueue<i64>(group, capacity, (i64 number, RunningJob job) => {
			if (number < 0) {
				gate.set(1);
				while (gate.get() == 1) {}
				return;
			}
			ran.lock().value.push(number);
		});
		self.jobs.add(-1, JobPriority.Critical);
		// The slot is free when the handler starts.
		while (gate.get() == 0) {}
	}
	public void finish() {
		self.gate.set(2);
		while (self.group.waitingCount > 0 || self.group.doneCount == 0) {}
		self.jobs.close();
	}
}

bool againstModel(u64 seed) {
	u64 state = seed;
	i64 capacity = 40;
	Held held = Held(capacity);
	Vector<Known> all = [];
	Vector<Handle<i64>> old = [];
	i64 number = 0;
	bool isFine = true;
	for (i64 step = 0; step < 600; step += 1) {
		state = state * 6364136223846793005 + 1442695040888963407;
		i64 what = i64(state >> 33) % 10;
		i64 pick = i64(state >> 40) % 1000;
		i64 priority = i64(state >> 50) % 4;
		i64 distance = i64(state >> 53) % 8;
		if (what < 5) {
			Handle<i64> made = held.jobs.add(number, priorityOf(priority), distance);
			isFine = isFine && made.isNone == (all.length == capacity);
			if (!made.isNone) { all.push(Known(made, number, priority, distance)); }
			number += 1;
		} else if (what < 8 && all.length > 0) {
			Known one = all[pick % all.length];
			isFine = isFine && held.jobs.move(one.handle, priorityOf(priority), distance);
			one.priority = priority;
			one.distance = distance;
		} else if (all.length > 0) {
			i64 at = pick % all.length;
			isFine = isFine && held.jobs.cancel(all[at].handle) && !held.jobs.cancel(all[at].handle);
			old.push(all[at].handle);
			all.removeAt(at);
		}
		if (old.length > 0) {
			Handle<i64> gone = old[pick % old.length];
			isFine = isFine && !held.jobs.move(gone, JobPriority.Critical) && !held.jobs.cancel(gone);
		}
		isFine = isFine && held.group.waitingCount == all.length;
	}
	held.finish();
	Vector<i64> ran = held.ran.lock().value.clone();
	isFine = isFine && ran.length == all.length;
	for (i64 at = 0; at < ran.length && at < all.length; at += 1) {
		i64 first = 0;
		for (i64 other = 1; other < all.length; other += 1) {
			if (all[first].number < 0 || all[other].number >= 0 && all[other].isBefore(all[first])) { first = other; }
		}
		isFine = isFine && all[first].number == ran[at];
		all[first].number = -1;
	}
	return isFine;
}

/// Each job runs once, or a cancel of it returned true once.
bool byThreads(i64 rounds) {
	JobGroup group = JobGroup(4);
	i64 count = 4;
	Atomic<i64> ran = Atomic<i64>(0);
	Atomic<i64> ends = Atomic<i64>(0);
	Atomic<i64> given = Atomic<i64>(0);
	Atomic<i64> takenBack = Atomic<i64>(0);
	JobQueue<TileJob> jobs = JobQueue<TileJob>(group, 64, (TileJob tile, RunningJob job) => { ran.add(1); });
	Parallel.forRange(0, count, (i64 worker) => {
		u64 state = u64(worker) * 77 + 5;
		Vector<Handle<TileJob>> mine = [];
		for (i64 round = 0; round < rounds; round += 1) {
			state = state * 6364136223846793005 + 1442695040888963407;
			i64 what = i64(state >> 33) % 8;
			if (what < 3 || mine.length == 0) {
				Handle<TileJob> made = jobs.add(TileJob(Ends(ends), round), priorityOf(what % 4), i64(state >> 50) % 100);
				given.add(1);
				if (made.isNone) { takenBack.add(1); } else { mine.push(made); }
			} else if (what < 6) {
				jobs.move(mine[i64(state >> 40) % mine.length], priorityOf(what - 3), i64(state >> 50) % 100);
			} else {
				i64 at = i64(state >> 40) % mine.length;
				if (jobs.cancel(mine[at])) { takenBack.add(1); }
				mine.removeAt(at);
			}
		}
	});
	while (group.waitingCount > 0) { runNextJob(); }
	jobs.close();
	bool isFine = ran.get() + takenBack.get() == given.get() && ends.get() == given.get();
	if (!isFine) { Console.print(f"ran {ran.get()} back {takenBack.get()} given {given.get()} ended {ends.get()} waiting {group.waitingCount}"); }
	return isFine;
}

i64 countFine(i64 rounds, Function<bool(i64)> isFine) {
	i64 fine = 0;
	for (i64 round = 1; round <= rounds; round += 1) { fine += isFine(round) ? 1 : 0; }
	return fine;
}
"""


# Each job holds its queue. If one stayed in a queue that has closed, neither would end, and the group would count it as waiting for ever.
CLOSING = """
import Library.Core.Concurrency.Task;
import Library.Core.Time.Clock;

class Turn {
	private JobQueue<Turn> queue;
	private Tally tally;
	private bool goesBack;
	private Ends ends;
	@send Turn(JobQueue<Turn> queue, Tally tally, bool goesBack) {
		self.queue = queue;
		self.tally = tally;
		self.goesBack = goesBack;
		self.ends = tally.make();
	}
	@send void give() {
		self.tally.given.add(1);
		if (self.queue.add(self).isNone) { self.tally.refused.add(1); }
	}
	@send void run() {
		if (self.goesBack) { self.give(); }
	}
}

class Tally {
	const Atomic<i64> given = Atomic<i64>(0);
	const Atomic<i64> refused = Atomic<i64>(0);
	const Atomic<i64> made = Atomic<i64>(0);
	const Atomic<i64> ended = Atomic<i64>(0);
	Tally() {}
	@send Ends make() {
		self.made.add(1);
		return Ends(self.ended);
	}
}

/// The queues of a hundred rounds, which are open at once.
class Rounds {
	const Vector<JobGroup> groups = [];
	const Vector<JobQueue<Turn>> queues = [];
	const Vector<Atomic<i64>> came = [];
	Rounds(Tally tally) {
		for (i64 round = 0; round < 100; round += 1) {
			Ends ofQueue = tally.make();
			Atomic<i64> cameNow = Atomic<i64>(0);
			JobGroup group = JobGroup();
			self.groups.push(group);
			self.came.push(cameNow);
			self.queues.push(JobQueue<Turn>(group, 64, (Turn turn, RunningJob _job) => {
				cameNow.add(1);
				turn.run();
				ofQueue.keep();
			}));
		}
	}
}

/// Gives jobs to the queue of each round until it has closed.
@send void giveToEach(Rounds all, Tally tally, Atomic<i64> closed) {
	for (i64 round = 0; round < 100; round += 1) {
		if (closed.get() <= round) { all.came[round].add(1); }
		while (closed.get() <= round) { Turn(all.queues[round], tally, false).give(); }
	}
}

/// Closes a queue in each round, up to a microsecond after a job has come: from two threads, which go on to the next queue then, or from
/// one of `turns` jobs that go back after each run. Prints how many jobs and queues are left, how many jobs the groups still count as
/// waiting, and how many times more jobs were given than the groups and the handles say.
void closeWhileJobsCome(i64 rounds, i64 turns, bool fromThreads) {
	Tally tally = Tally();
	i64 waiting = 0;
	i64 counted = 0;
	for (i64 done = 0; done < rounds; done += 100) {
		Rounds all = Rounds(tally);
		Atomic<i64> closed = Atomic<i64>(fromThreads ? 0 : 100);
		VoidTask first = spawn(() => giveToEach(all, tally, closed));
		VoidTask second = spawn(() => giveToEach(all, tally, closed));
		for (i64 round = 0; round < 100; round += 1) {
			for (i64 i = 0; i < turns; i += 1) { Turn(all.queues[round], tally, true).give(); }
			while (all.came[round].get() == 0) {}
			// Another moment in each round.
			i64 until = Clock.monotonicNanos() + (done + round) * 37 % 1000;
			while (Clock.monotonicNanos() < until) {}
			all.queues[round].close();
			closed.add(1);
		}
		first.join();
		second.join();
		for group in all.groups {
			waiting += group.waitingCount;
			counted += group.doneCount + group.droppedCount;
		}
	}
	for (i64 wait = 0; wait < 500 && tally.ended.get() < tally.made.get(); wait += 1) { Clock.sleepMillis(10); }
	Console.print(f"{tally.made.get() - tally.ended.get()} {waiting} {tally.given.get() - counted - tally.refused.get()}");
}
"""


class Jobs(Programs):
    def program(self, lines, before, corpus, modules):
        return super().program(lines, HELPERS + before, corpus, modules)

    def test_moved_and_cancelled_jobs_run_in_the_order_of_a_model(self):
        self.prints(["200"], "Console.print(countFine(200, (i64 seed) => againstModel(u64(seed) * 7919)));")

    def test_each_job_runs_or_is_cancelled_once(self):
        self.prints(["20"], "Console.print(countFine(20, (i64 round) => byThreads(20000)));")

    def test_a_cancelled_job_frees_its_room_and_its_object(self):
        self.prints(["true", "true", "2", "true", "false", "false", "false"], """
            Atomic<i64> ends = Atomic<i64>(0);
            Held held = Held(1);
            JobQueue<TileJob> tiles = JobQueue<TileJob>(held.group, 1, (TileJob tile, RunningJob job) => {});
            Handle<TileJob> tile = tiles.add(TileJob(Ends(ends), 1));
            Console.print(tiles.add(TileJob(Ends(ends), 2)).isNone);
            Console.print(tiles.cancel(tile));
            Console.print(ends.get());
            Handle<TileJob> again = tiles.add(TileJob(Ends(ends), 3));
            Console.print(again.slot == tile.slot);
            Console.print(tiles.move(tile, JobPriority.Critical) || tiles.cancel(tile));
            Console.print(held.jobs.cancel(Handle<i64>(again.bits)));
            Console.print(tiles.cancel(Handle<TileJob>()));
            held.finish();""")

    def test_a_moved_job_belongs_to_the_lanes_generation_of_now(self):
        # Job 1 goes stale in the queue. Job 3 arrives stale. Only job 4 can use the last slot.
        self.prints(["true", "true", "2", "2", "4", "2"], """
            Held held = Held(3);
            held.jobs.add(1, JobPriority.Background, 0, 1);
            Handle<i64> renewed = held.jobs.add(2, JobPriority.Background, 5, 1);
            i64 old = held.group.generation(1);
            i64 now = held.group.startGeneration(1);
            Console.print(held.jobs.move(renewed, JobPriority.Visible));
            Console.print(held.jobs.add(3, JobPriority.Critical, 0, 1, old).isNone);
            held.jobs.add(4, JobPriority.Background, 0, 1, now);
            held.finish();
            Console.print(held.ran.lock().value.length);
            Console.print(held.ran.lock().value[0]);
            Console.print(held.ran.lock().value[1]);
            Console.print(held.group.droppedCount);""")

    def test_jobs_and_ranges_allocate_nothing(self):
        self.prints(["0", "0"], """
            Held held = Held(2);
            Handle<i64> one = held.jobs.add(2);
            i64 before = Runtime.allocationCount();
            for (i64 i = 0; i < 1000; i += 1) {
                held.jobs.move(one, JobPriority.Visible, i);
                held.jobs.cancel(one);
                one = held.jobs.add(2, JobPriority.Prefetch, i);
            }
            Console.print(Runtime.allocationCount() - before);
            held.finish();
            Atomic<i64> sum = Atomic<i64>(0);
            @send Function<void(i64)> add = (i64 i) => { sum.add(i); };
            for (i64 i = 0; i < 100; i += 1) { Parallel.forRange(0, 1000, add); }
            before = Runtime.allocationCount();
            for (i64 i = 0; i < 100; i += 1) { Parallel.forRange(0, 1000, add); }
            Console.print(Runtime.allocationCount() - before);""")

    def test_closing_ends_the_jobs_that_run(self):
        """`close` waits for them, except in a job of the same queue, which would wait for itself."""
        self.prints(["true", "true", "1", "0"], """
            Atomic<i64> running = Atomic<i64>(0);
            Atomic<i64> done = Atomic<i64>(0);
            JobQueue<i64> slow = JobQueue<i64>(JobGroup(2), 8, (i64 number, RunningJob job) => {
                running.add(1);
                Clock.sleepMillis(20);
                done.add(1);
            });
            for (i64 i = 0; i < 8; i += 1) { slow.add(i); }
            while (running.get() == 0) {}
            slow.close();
            Console.print(done.get() == running.get());
            Console.print(slow.add(1).isNone);

            JobGroup group = JobGroup(1);
            Mutex<Vector<JobQueue<i64>>> queues = Mutex<Vector<JobQueue<i64>>>([]);
            JobQueue<i64> own = JobQueue<i64>(group, 8, (i64 number, RunningJob job) => {
                MutexGuard<Vector<JobQueue<i64>>> guard = queues.lock();
                for mine in guard.value { mine.close(); }
            });
            {
                // The first job waits for the list until both are there.
                MutexGuard<Vector<JobQueue<i64>>> guard = queues.lock();
                guard.value.push(own);
                own.add(1);
                own.add(2);
            }
            while (group.waitingCount > 0 || group.doneCount == 0) {}
            Console.print(group.doneCount + group.droppedCount - 1);
            Console.print(group.waitingCount);
            queues.lock().value.clear();""", before="import Library.Core.Time.Clock;")

    def test_no_job_stays_in_a_queue_that_closes_while_it_comes(self):
        """From a job of the queue, and from threads outside."""
        self.prints(["0 0 0", "0 0 0"], "closeWhileJobsCome(500, 8, false);", "closeWhileJobsCome(500, 0, true);", before=CLOSING)

    def test_the_thread_sanitizer_finds_nothing_while_queues_close(self):
        with tempfile.TemporaryDirectory() as folder, thread_sanitizer(self, Path(folder)):
            workspace = self.program(("closeWhileJobsCome(500, 8, true);",), CLOSING, "Gallery", {})
            workspace.store = Path(folder) / "store"
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            done = run_program(result.executable, seconds=200)
        self.assertEqual((done.stdout.split(), done.stderr, done.returncode), (["0"] * 3, "", 0))

    def test_places_of_queues_are_used_again(self):
        self.prints(["3000", "1000", "too many queues of jobs are open: there is room for 1024", "1025"], """
            Atomic<i64> ran = Atomic<i64>(0);
            for (i64 i = 0; i < 3000; i += 1) {
                JobQueue<i64> one = JobQueue<i64>(JobGroup(), 1, (i64 number, RunningJob job) => { ran.add(number); });
                one.add(1);
                while (ran.get() <= i) { runNextJob(); }
                one.close();
            }
            Console.print(ran.get());
            JobGroup group = JobGroup();
            Vector<JobQueue<i64>> all = [];
            for (i64 i = 0; i < 1000; i += 1) {
                all.push(JobQueue<i64>(group, 1, (i64 number, RunningJob job) => { ran.add(number); }));
            }
            for each in all { each.add(1); }
            while (ran.get() < 4000) { runNextJob(); }
            Console.print(ran.get() - 3000);
            Function<JobQueue<i64>()> more = () => JobQueue<i64>(group, 1, (i64 number, RunningJob job) => {});
            while (all.length < 1024) { all.push(more()); }
            try { more(); } catch (StateError e) { Console.print(e.message()); }
            all[500].close();
            all.push(more());
            Console.print(all.length);""")


if __name__ == "__main__":
    unittest.main()
