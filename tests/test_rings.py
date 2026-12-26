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


if __name__ == "__main__":
    unittest.main()
