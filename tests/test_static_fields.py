"""Static fields that are made when a program first uses them, because their values are no data.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_static_fields
"""

import unittest

from test_fixed_arrays import Programs


class FirstUse(Programs):
    def test_a_field_is_made_once_when_something_reads_it(self):
        self.prints("""import Library.Core.Concurrency.Task;

class MimeType {
	private static Map<string, string> byExtension = {"html": "text/html", "css": "text/css"};
	public static string forPath(string extension) { return MimeType.byExtension[extension] || "unknown"; }
}
struct Row { public string name = ""; public Vector<i32> all = []; }
class Table {
	public static Vector<i32> all = [Table.of(1), Table.of(2)];
	public static Vector<string> names = MimeType.forPath("css").split("/");
	public static i32? some = Table.of(4);
	public static Row[2] rows = [Row("b", [3]), Row("c", [4, 5])];
	public static (i32, string) unread = (Table.of(5), "d");
	public static i32 of(i32 a) { Console.print(f"of {a}"); return a * 10; }
}
i64 count(Vector<i32> list) { return list.length; }

void main() {
	Console.print("start");
	Console.print(MimeType.forPath("css") + " " + MimeType.forPath("png"));
	Console.print(f"{Table.all.length} {Table.all[1]}");
	i32 sum = 0;
	for each in Table.all { sum += each; }
	Console.print(f"{sum} {Table.names[0]} {Table.some || 0} {Table.some || 1} {Table.rows[1].name} {count(Table.rows[1].all)}");
	VoidTask reading = spawn(() => { Console.print(MimeType.forPath("html")); });
	reading.join();
}
""", ["start", "text/css unknown", "of 1", "of 2", "2 20", "of 4", "30 text 40 40 c 2", "text/html"])

    def test_threads_that_come_at_once_get_one_value(self):
        self.prints("""import Library.Core.Concurrency.Atomic;
import Library.Core.Concurrency.Task;

class Slow {
	public static Vector<i64> all = Slow.make();
	public static Atomic<i64> made = Atomic<i64>(0);
	static Vector<i64> make() {
		Slow.made.add(1);
		Vector<i64> list = [];
		for (i64 i = 0; i < 100000; i += 1) { list.push(i); }
		return list;
	}
}

void main() {
	Vector<Task<i64>> tasks = [];
	for (i32 i = 0; i < 8; i += 1) { tasks.push(spawn(() => { return Slow.all[99999] + Slow.all.length; })); }
	i64 sum = 0;
	for each in tasks { sum += each.join(); }
	Console.print(f"{sum} {Slow.made.get()}");
}
""", ["1599992 1"])

    def test_a_value_that_cannot_be_made_is_tried_again(self):
        self.prints("""import Library.Core.Error;

class Table {
	public static i32 tries = 0;
	public static Vector<i32> all = [Table.next()];
	static i32 next() {
		Table.tries += 1;
		if (Table.tries < 3) { throw StateError(f"try {Table.tries}"); }
		return Table.tries;
	}
}

void main() {
	for (i32 i = 0; i < 4; i += 1) {
		try { Console.print(f"{Table.all[0]}"); } catch (StateError e) { Console.print(e.message()); }
	}
}
""", ["try 1", "try 2", "3", "3"])

    def test_realtime_code_cannot_wait_for_a_field(self):
        self.reports("""class Table { public static Vector<i32> all = [1, 2]; }
@realtime i64 count() { return Table.all.length; }
void main() {}
""", ["Main.btrc:2:37: E0136: 'count' forbids 'throws', reached 'throws' via count > Table.all > Vector.push",
      "Main.btrc:2:37: E0136: 'count' forbids 'allocates', reached 'allocates' via count > Table.all",
      "Main.btrc:2:37: E0136: 'count' forbids 'blocks', reached 'blocks' via count > Table.all"])

    def test_nothing_changes_what_every_thread_can_have(self):
        why = "every thread can have 'all' from its first use on"
        leave = f"{why}, so leave that to @send code"
        self.reports("""class Node { public i32 a = 1; public i32 now() { return self.a; } }
class Table {
	public static Vector<i32> all = [1, 2];
	public static Vector<Node> nodes = [Node()];
	public static Vector<i32> given() { return Table.all; }
}
class Holder { public Vector<i32> all = []; }
void a() { Table.all.push(3); }
void b() { Vector<i32> mine = Table.all; mine[0] = 1; }
void c() { Table.all = [3]; }
void d() { Holder h = Holder(); h.all = Table.all; }
void e() { Vector<i32> kept = []; var f = () => { kept = Table.all; }; f(); kept.push(1); }
void f() { var get = () => Table.all; get().push(3); }
void g() { Node first = Table.nodes[0]; first.a = 3; }
void main() {}
""", [f"Main.btrc:5:38: E0136: this can't leave the function: {why}",
      f"Main.btrc:8:21: E0136: 'a' reaches a write to an object via a > Vector.push: {leave}",
      f"Main.btrc:9:50: E0136: 'b' reaches a write to an object via b > Vector.operator []=: {leave}",
      "Main.btrc:10:17: E0108: 'all' is one value for all threads, so it can't be assigned: a field of an object can",
      f"Main.btrc:11:39: E0136: a write to an object isn't allowed here: {leave}",
      f"Main.btrc:12:56: E0136: this can't leave the function: {why}",
      f"Main.btrc:13:33: E0136: this can't leave the function: {why}",
      f"Main.btrc:14:49: E0136: a write to an object isn't allowed here: {leave.replace('all', 'nodes')}"])


if __name__ == "__main__":
    unittest.main()
