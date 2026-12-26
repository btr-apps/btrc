"""The rings between threads: each has its ends, and one thread at a time can use an end."""

import re
import unittest

from test_soundness import Programs

IMPORTS = "import Library.Core.Concurrency.{MPSCRing, Parallel, SPSCRing, Task};\n"
# The functions whose names begin with `wrong` don't build, and the others do.
USES = IMPORTS + """
class Ends {
	public SPSCWriter<i64> writer;
	public SPSCReader<i64> reader;
	public Ends(SPSCRing<i64> ring) { self.writer = ring.takeWriter(); self.reader = ring.takeReader(); }
}
void wrongWriters(SPSCRing<i64> ring) {
	SPSCWriter<i64> writer = ring.takeWriter();
	VoidTask one = spawn(() => { writer.tryPush(1); });
	VoidTask two = spawn(() => { writer.tryPush(2); });
	one.join();
	two.join();
}
void wrongMeanwhile(SPSCRing<i64> ring) {
	SPSCWriter<i64> writer = ring.takeWriter();
	VoidTask one = spawn(() => { writer.tryPush(1); });
	writer.tryPush(2);
	one.join();
}
void wrongAlias(SPSCRing<i64> ring) {
	SPSCWriter<i64> writer = ring.takeWriter();
	SPSCWriter<i64> other = writer;
	VoidTask one = spawn(() => { writer.tryPush(1); });
	other.tryPush(2);
	one.join();
}
void wrongDropped(SPSCRing<i64> ring) {
	SPSCWriter<i64> writer = ring.takeWriter();
	spawn(() => { writer.tryPush(1); });
	writer.tryPush(2);
}
void wrongGiven(SPSCWriter<i64> writer) {
	spawn(() => { writer.tryPush(1); });
}
void wrongLoop(SPSCRing<i64> ring, Vector<i64> all) {
	SPSCWriter<i64> writer = ring.takeWriter();
	parallel for each in all { writer.tryPush(each); }
}
void wrongReaders(MPSCRing<i64> ring) {
	MPSCReader<i64> reader = ring.takeReader();
	VoidTask one = spawn(() => { reader.tryPop(); });
	reader.tryPop();
	one.join();
}
void wrongTogether(SPSCRing<i64> ring) {
	Ends both = Ends(ring);
	VoidTask one = spawn(() => { both.writer.tryPush(1); });
	both.reader.tryPop();
	one.join();
}
void fineTogether(Ends both) {
	VoidTask one = spawn(() => { both.writer.tryPush(1); });
	one.join();
	both.writer.tryPush(2);
}
void fineDropped(SPSCRing<i64> ring) {
	SPSCWriter<i64> writer = ring.takeWriter();
	SPSCReader<i64> reader = ring.takeReader();
	spawn(() => { writer.tryPush(1); });
	reader.tryPop();
}
void fineMany(MPSCRing<i64> ring, Vector<i64> all) {
	parallel for each in all { ring.tryPush(each); }
}
"""


class Rings(Programs):
    def test_one_thread_at_a_time_has_an_end(self):
        source = USES
        workspace = self.program(('Console.print("ok");',), source, "Gallery", {})
        found = workspace.build().diagnostics
        lines = (workspace.package / "Program.btrc").read_text().splitlines()
        wrong = set()
        for each in found:
            self.assertIn("error E0136", each)
            above = lines[:int(each.split(":")[1])]
            wrong.add(next(match[1] for line in reversed(above) if (match := re.match(r"void (\w+)\(", line))))
        self.assertEqual(set(re.findall(r"void (wrong\w+)\(", source)), wrong, found)

    def test_an_end_is_given_once(self):
        self.prints(["the ring's writer was taken already", "the ring's reader was taken already",
                     "the ring's reader was taken already"], """
            SPSCRing<i64> one = SPSCRing<i64>(2);
            MPSCRing<i64> many = MPSCRing<i64>(2);
            one.takeWriter();
            one.takeReader();
            many.takeReader();
            try { one.takeWriter(); } catch (IError error) { Console.print(error.message()); }
            try { one.takeReader(); } catch (IError error) { Console.print(error.message()); }
            try { many.takeReader(); } catch (IError error) { Console.print(error.message()); }""", before=IMPORTS)

    def test_every_item_comes_once_and_in_order(self):
        self.prints(["true", "true", "0", "true", "true"], """
            SPSCRing<i64> ring = SPSCRing<i64>(8);
            SPSCWriter<i64> writer = ring.takeWriter();
            SPSCReader<i64> reader = ring.takeReader();
            Console.print(ring.capacity == 8 && reader.isEmpty && reader.availableRead == 0 && writer.availableWrite == 8 && !writer.isFull);
            VoidTask pushing = spawn(() => { for (i64 i = 0; i < 200000; i += 1) { while (!writer.tryPush(i)) {} } });
            i64 next = 0;
            i64 wrong = 0;
            while (next < 200000) {
                i64? seen = reader.tryPeek();
                i64? item = reader.tryPop();
                if (item != null) {
                    if (item != next || seen != null && seen != item) { wrong += 1; }
                    next += 1;
                }
            }
            pushing.join();
            Console.print(reader.isEmpty && writer.availableWrite == 8);
            Console.print(wrong);
            // Each producer has its own sequence. A repeated item must not hide a missing one.
            i64 producers = 1000;
            i64 perProducer = 100;
            MPSCRing<i64> many = MPSCRing<i64>(8);
            MPSCReader<i64> taken = many.takeReader();
            Task<bool> reading = spawn(() => {
                MemoryRange<i64> received = MemoryRange.allocate<i64>(producers);
                received.fill(0);
                i64 total = producers * perProducer;
                i64 sum = 0;
                bool ordered = true;
                for (i64 got = 0; got < total; got += 1) {
                    i64? item = taken.tryPop();
                    while (item == null) { item = taken.tryPop(); }
                    i64 value = item || 0;
                    i64 worker = value / perProducer;
                    if (value < 0 || worker >= producers || value % perProducer != received[worker]) {
                        ordered = false;
                    } else {
                        received[worker] += 1;
                    }
                    sum += value;
                }
                return ordered && sum == total * (total - 1) / 2;
            });
            Parallel.forRange(0, producers, (i64 worker) => {
                for (i64 i = 0; i < perProducer; i += 1) { while (!many.tryPush(worker * perProducer + i)) {} }
            });
            Console.print(reading.join());
            Console.print(taken.isEmpty && taken.availableRead == 0);""", before=IMPORTS)

    def test_every_reader_gets_all_that_every_thread_puts_in(self):
        self.prints(["true", "false 6 4 5 true", "0 0 100000 100000"], """
            BroadcastRing small = BroadcastRing(6);
            BroadcastReader early = small.newReader();
            for (i64 i = 0; i < 12; i += 1) { small.tryPush(i64x4(i, i, i, i)); }
            BroadcastReader late = small.newReader();
            Console.print(small.capacity == 8 && late.tryPop() == null);
            // Of the twelve the last four are left for whoever was away.
            Vec4<i64>? first = early.tryPop();
            i64 rest = 0;
            while (early.tryPop() != null) { rest += 1; }
            small.tryPush(i64x4(5, 0, 0, 0));
            Vec4<i64>? both = late.tryPop();
            Console.print(f"{first == null} {early.missCount - 2} {rest + 1} {both == null ? 0 : both.x} {early.tryPop() != null}");
            // Four threads put items in, and two read. A reader that misses some says how many, and the others come whole and in order.
            BroadcastRing ring = BroadcastRing(1024);
            Vector<Task<(i64, i64)>> readers = [];
            for (i64 i = 0; i < 2; i += 1) {
                BroadcastReader reader = ring.newReader();
                readers.push(spawn(() => {
                    MemoryRange<i64> next = MemoryRange.allocate<i64>(4);
                    next.fill(0);
                    i64 wrong = 0;
                    i64 count = 0;
                    while (count + reader.missCount < 100000) {
                        Vec4<i64>? item = reader.tryPop();
                        if (item != null) {
                            count += 1;
                            wrong += item.x < 0 || item.x > 3 || item.y < next[Math.clamp(item.x, 0, 3)] || item.z != item.x + item.y || item.w != item.x * item.y ? 1 : 0;
                            next[Math.clamp(item.x, 0, 3)] = item.y + 1;
                        }
                    }
                    return (wrong, count + reader.missCount);
                }));
            }
            Parallel.forRange(0, 4, (i64 thread) => {
                for (i64 i = 0; i < 25000; i += 1) { while (!ring.tryPush(i64x4(thread, i, thread + i, thread * i))) {} }
            });
            var (wrongOne, countOne) = readers[0].join();
            var (wrongTwo, countTwo) = readers[1].join();
            Console.print(f"{wrongOne} {wrongTwo} {countOne} {countTwo}");""", before=IMPORTS.replace("{MPSC", "{BroadcastRing, MPSC"))


if __name__ == "__main__":
    unittest.main()
