"""Threads that wait for long: what waits in Core doesn't wake the processor again and again.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_long_sleep
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import native_sdks
from btrc.build import build
from manifests import manifest

# A thread that wakes up and has nothing to do goes to sleep again, which the system counts.
HEADER = """#include <stdint.h>
#include <sys/resource.h>
static inline int64_t sleeps(void) {
	struct rusage used;
	(void)getrusage(RUSAGE_SELF, &used);
	return used.ru_nvcsw;
}
"""

# 20 threads that wait for a change, one that another thread joins, the pool after some work, and a timer for the next hour. Each of
# them has allocated before, so with the heap of Core each has something to give back.
ASLEEP = """import Library.Core.Concurrency.{Atomic, Mutex, Task, Timer};
import Library.Core.Time.Clock;
import Asleep.Raw;

i64 madeBy(i64 number) {
	Vector<string> texts = [];
	for (i64 each = 0; each < 2000; each += 1) { texts.push(f"{number} and {each}"); }
	return texts.length;
}

void main() {
	Mutex<bool> isOver = Mutex<bool>(false);
	CondVar changed = CondVar();
	Vector<Task<i64>> tasks = [];
	for (i64 number = 0; number < 20; number += 1) {
		i64 own = number;
		tasks.push(spawn(() => {
			i64 made = madeBy(own);
			MutexGuard<bool> guard = isOver.lock();
			while (!guard.value) { changed.wait(guard); }
			return made;
		}));
	}
	Task<i64> first = tasks[0];
	Task<i64> joining = spawn(() => madeBy(20) + first.join());
	Atomic<i64> counted = Atomic<i64>(0);
	Vector<i64> numbers = [];
	for (i64 each = 0; each < 64; each += 1) { numbers.push(each); }
	parallel for each in numbers { counted.add(madeBy(each)); }
	Timer timer = Timer(() => {});
	timer.setAfter(3600000000000);
	Clock.sleepMillis(5000);
	i64 before = sleeps();
	Clock.sleepMillis(10000);
	i64 after = sleeps();
	Console.print(after - before <= 3 ? "asleep" : f"woken up {after - before} times in 10 seconds");
	isOver.lock().value = true;
	changed.wakeAll();
	i64 all = joining.join();
	for (i64 number = 1; number < 20; number += 1) { all += tasks[number].join(); }
	Console.print(all);
}
"""


class LongSleep(unittest.TestCase):
    def test_a_program_at_rest_sleeps(self):
        """With the heap of the system, and on Linux also with the one of Core, whose threads wake up three times at first."""
        for heap in ("the system's", "Core's")[:1 + sys.platform.startswith("linux")]:
            with self.subTest(heap), tempfile.TemporaryDirectory(prefix="btrc-asleep-") as name:
                folder = Path(name)
                package = folder / "Asleep"
                package.mkdir()
                (package / "raw.h").write_text(HEADER)
                (package / "Program.btrc").write_text(ASLEEP)
                (package / "btrc.toml").write_text(manifest("Asleep", "Library.Core", native=True) + (
                    '\n[[native.bindings]]\nmodule = "Asleep.Raw"\nconventions = "posix"\nheader = ["raw.h"]\nsymbols = ["sleeps"]\n'))
                with mock.patch.dict(os.environ, native_sdks.musl(self, folder) if heap == "Core's" else {}):
                    result = build(package, folder / "store", jobs=4)
                self.assertEqual([], result.diagnostics)
                done = subprocess.run([result.executable], capture_output=True, text=True, timeout=300)
                self.assertEqual(["asleep", "42000"], done.stdout.splitlines(), done.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
