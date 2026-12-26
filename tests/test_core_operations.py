"""The operations of `Library.Core` that programs would write themselves: each gives what a plain loop does.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_operations
"""

import unittest

import test_core_containers

LISTS = """
bool isSortedBy(Vector<string> values) {
	for (i64 i = 1; i < values.length; i += 1) {
		if (values[i].length < values[i - 1].length) { return false; }
	}
	return true;
}
void run() {
	Random random = Random(11);
	for (i64 count = 0; count < 200; count += 1) {
		Vector<i64> numbers = [];
		Vector<string> texts = [];
		for (i64 i = 0; i < count; i += 1) {
			numbers.push(random.nextRange(0, count));
			texts.push("a".repeat(random.nextRange(0, 9)) + f"{i + 1000}");
		}
		i64 wanted = random.nextRange(0, count + 1);
		i64 first = -1;
		Vector<i64> left = [];
		for (i64 i = 0; i < count; i += 1) {
			if (first < 0 && numbers[i] == wanted) { first = i; }
			if (numbers[i] % 3 != 1) { left.push(numbers[i]); }
		}
		check("indexOf", numbers.indexOf(wanted) == first && numbers.memoryRange().indexOf(wanted) == first);
		check("removeWhere", numbers.removeWhere((each) => each % 3 == 1) == count - left.length && same(numbers, left));
		numbers.sort();
		i64 below = 0;
		for each in numbers { below += each < wanted ? 1 : 0; }
		check("lowerBound", numbers.lowerBound(wanted) == below && numbers.lowerBoundBy((each) => each < wanted) == below);
		check("lowerBoundBy", Math.lowerBoundBy(3, 3 + numbers.length, (at) => numbers[at - 3] < wanted) == below + 3);
		i64 capacity = numbers.capacity;
		numbers.truncate(numbers.length + 1);
		check("truncate to more", numbers.length == left.length);
		numbers.truncate(numbers.length / 2);
		check("truncate", numbers.length == left.length / 2 && numbers.capacity == capacity);
		numbers.makeRoom(100);
		check("makeRoom", numbers.capacity >= numbers.length + 100 && numbers.length == left.length / 2);
		Vector<string> sorted = texts.clone();
		sorted.sortByKey((text) => text.length);
		Vector<string> stable = texts.clone();
		stable.sortBy((a, b) => a.length - b.length);
		check("sortByKey", isSortedBy(sorted) && same(sorted, stable));
	}
	Vector<i64> halves = [1, 2, 3, 4, 5, 6];
	try {
		halves.removeWhere((each) => { if (each == 4) { throw StateError("four"); } return each % 2 == 1; });
	} catch (StateError error) {
		Console.print(f"{halves}");
	}
	try {
		halves.removeWhere((each) => { halves.push(each); return true; });
	} catch (IError error) {
		Console.print(f"{halves}");
	}
	Vector<Item> items = [];
	for (i64 id = 1; id <= 5; id += 1) { items.push(Item(id, (id) => { Console.print(f"{id}: {ids(items)}"); })); }
	items.removeWhere((item) => item.id % 2 == 0);
	Console.print("removed");
	items.truncate(1);
	Console.print("truncated");
	items.clear();
}
"""

BYTES = """
i64 plainCompare(MemoryRange<u8> a, MemoryRange<u8> b) {
	for (i64 i = 0; i < Math.min(a.length, b.length); i += 1) {
		if (a[i] != b[i]) { return a[i] < b[i] ? -1 : 1; }
	}
	return a.length - b.length;
}
i64 sign(i64 number) { return number < 0 ? -1 : number > 0 ? 1 : 0; }
u32 plainCRC(MemoryRange<u8> bytes, u32 width, u32 polynomial) {
	u32 top = u32(1) << (width - 1);
	u32 crc = 0;
	for byte in bytes {
		crc ^= u32(byte) << (width - 8);
		for (i64 bit = 0; bit < 8; bit += 1) { crc = (crc & top) != 0 ? (crc << 1) ^ polynomial : crc << 1; }
		crc &= (top << 1) - 1;
	}
	return crc;
}
void run() {
	Random random = Random(7);
	MemoryRange<u8> all = MemoryRange.allocate<u8>(200);
	for (i64 round = 0; round < 3000; round += 1) {
		// Few different values, so that most ranges begin with the same ones.
		i64 kinds = round % 2 == 0 ? 2 : 256;
		if (round % 50 < 2) { for (i64 i = 0; i < all.length; i += 1) { all[i] = u8(random.nextRange(0, kinds) / (kinds == 2 ? 2 : 1)); } }
		all[random.nextRange(0, 200)] = u8(random.nextRange(0, kinds));
		i64 from = random.nextRange(0, 100);
		i64 other = random.nextRange(0, 100);
		MemoryRange<u8> a = all.subrange(from, random.nextRange(0, 100));
		MemoryRange<u8> b = all.subrange(other, random.nextRange(0, 100));
		check("compare", sign(a.compare(b)) == sign(plainCompare(a, b)) && a.compare(a.clone()) == 0);
		check("==", (a == b) == (plainCompare(a, b) == 0) && a == a.clone());
		string text = string.fromSystemBytes(a);
		string its = string.fromSystemBytes(b);
		check("strings", (text == its) == (a == b) && (text < its) == (plainCompare(a, b) < 0) && text == string.fromSystemBytes(a.clone()));
		bool starts = b.length >= a.length && b.sliceTo(a.length) == a;
		bool ends = b.length >= a.length && b.sliceFrom(b.length - a.length) == a;
		check("startsWith", its.startsWith(text) == starts && its.endsWith(text) == ends);
		check("CRC8", u32(CRC8.compute(a)) == plainCRC(a, 8, 0x07));
		CRC16 sum = CRC16();
		sum.update(a.sliceTo(a.length / 3));
		sum.update(a.sliceFrom(a.length / 3));
		check("CRC16", u32(CRC16.compute(a)) == plainCRC(a, 16, 0x8005) && sum.finish() == CRC16.compute(a));
	}
	// Short texts of few bytes, some of them above 127, so that many begin alike and some are the same.
	Vector<u8> few = [0, 1, 255];
	for (i64 round = 0; round < 5000; round += 1) {
		MemoryRange<u8> a = MemoryRange.allocate<u8>(random.nextRange(0, 10));
		MemoryRange<u8> b = MemoryRange.allocate<u8>(random.nextRange(0, 10));
		for (i64 i = 0; i < a.length; i += 1) { a[i] = few[random.nextRange(0, 3) * (round >> i & 1)]; }
		for (i64 i = 0; i < b.length; i += 1) { b[i] = random.nextRange(0, 5) > 0 && i < a.length ? a[i] : few[random.nextRange(0, 3)]; }
		string text = string.fromSystemBytes(a);
		string its = string.fromSystemBytes(b);
		check("short", (text < its) == (plainCompare(a, b) < 0) && (its < text) == (plainCompare(b, a) < 0) && (text == its) == (a == b));
		check("short start", its.startsWith(text) == (b.length >= a.length && b.sliceTo(a.length) == a));
	}
	MemoryRange<u8> zeros = MemoryRange.allocate<u8>(40);
	zeros[37] = 9;
	Console.print(f"{zeros.indexOf(9)} {zeros.indexOf(9, 38)} {zeros.indexOf(0, 37)} {zeros.indexOf(3)}");
	MemoryRange<u8> grown = zeros.grown(41);
	Console.print(f"{grown.length} {grown[37]} {zeros.grown(40).length} {zeros.grown(100).length}");
	Console.print(f"{CRC16.compute("123456789".toBytes())} {CRC8.compute("123456789".toBytes())}");

	string text = "Aé€😀";
	Console.print(Hex.encode(UTF8.encodeUTF16BE(text)));
	check("UTF-16", UTF8.decodeUTF16BE(UTF8.encodeUTF16BE(text)) == text && UTF8.decodeUTF16LE(UTF8.encodeUTF16LE(text)) == text);
	Console.print(UTF8.decodeUTF16BE(Hex.decode("0041d800dc00d8000042dc0000"), true));
	Vector<string> parts = ["d800", "dc00", "d8000041", "00"];
	for broken in parts {
		try {
			Console.print(UTF8.decodeUTF16BE(Hex.decode(broken)));
		} catch (FormatError error) {
			Console.print(error.message());
		}
	}
}
"""

QUEUES = """
void run() {
	Random random = Random(3);
	Deque<u8> queue = Deque<u8>();
	Vector<u8> plain = [];
	u8 next = 0;
	for (i64 round = 0; round < 2000; round += 1) {
		MemoryRange<u8> more = MemoryRange.allocate<u8>(random.nextRange(0, 40));
		for (i64 i = 0; i < more.length; i += 1) { more[i] = next; next = u8((i64(next) + 1) % 251); plain.push(more[i]); }
		queue.pushBackRange(more);
		MemoryRange<u8> some = MemoryRange.allocate<u8>(random.nextRange(0, 40));
		i64 count = queue.popFrontRange(some);
		check("popFrontRange", count == Math.min(some.length, plain.length));
		for (i64 i = 0; i < count; i += 1) { check("its bytes", some[i] == plain[i]); }
		plain = plain.sliceFrom(count);
		check("the rest", queue.length == plain.length && (plain.isEmpty || queue[0] == plain[0] && queue.last() == plain.last()));
	}
	HandleTable<string> names = HandleTable<string>();
	HandleMap<string, i64> sizes = HandleMap<string, i64>();
	for (i64 i = 0; i < 6; i += 1) {
		Handle<string> name = names.insert(f"{i}");
		if (i % 2 == 1) { sizes[name] = i; }
	}
	string seen = "";
	for size in sizes.slots { seen += size == null ? "- " : f"{size} "; }
	Console.print(seen);
}
"""

BYTE_QUEUE = """
/// A queue that a stream fills and a reader empties, beside a list with the same bytes.
void compare(i64 seed, i64 capacity, i64 limit, i64 most) {
	Random random = Random(u64(seed));
	ByteQueue queue = ByteQueue(capacity, limit);
	Vector<u8> plain = [];
	check("the first memory", queue.capacity == capacity && queue.isEmpty);
	for (i64 round = 0; round < 5000; round += 1) {
		i64 asked = random.nextRange(0, Math.min(most, limit - plain.length) + 1);
		MemoryRange<u8> room = queue.room(asked);
		check("room", room.length >= asked && queue.capacity <= limit);
		i64 came = random.nextRange(0, asked + 1);
		for (i64 i = 0; i < came; i += 1) { room[i] = u8(random.nextRange(97, 100)); plain.push(room[i]); }
		// What is taken between `room` and `keep` doesn't disturb what comes in.
		i64 early = random.nextRange(0, queue.length + 1);
		check("take", queue.take(early) == plain.memoryRange().sliceTo(early));
		queue.keep(came);
		plain = plain.sliceFrom(early);
		check("waiting", queue.waiting() == plain.memoryRange() && queue.length == plain.length);
		string text = string.fromBytes(plain.memoryRange());
		for mark in ["a", "abc", "ccab"] {
			i64 from = random.nextRange(0, 3) * random.nextRange(0, 9);
			i64 place = from > text.length ? -1 : text.indexOf(mark, from);
			check("find", (queue.find(mark, from) || -1) == place && (queue.find(mark, from) || -1) == place);
		}
		i64 used = round % 40 == 0 ? plain.length : random.nextRange(0, plain.length + 1) / 2;
		if (round % 3 == 0) {
			MemoryRange<u8> some = MemoryRange.allocate<u8>(used + round % 2);
			i64 count = Math.min(some.length, plain.length);
			check("moveTo", queue.moveTo(some) == count && some.sliceTo(count) == plain.memoryRange().sliceTo(count));
			used = count;
		} else {
			queue.drop(used);
		}
		plain = plain.sliceFrom(used);
	}
}

/// Asked after each byte, `find` gives the place as soon as the whole mark is there, also when bytes were taken in between.
void findAsItComes() {
	ByteQueue queue = ByteQueue(4);
	string text = "x\\r\\r\\n\\r\\nrest";
	for (i64 i = 0; i < text.length; i += 1) {
		queue.push(text.toBytes().subrange(i, 1));
		if (i == 0) { queue.drop(1); }
		check("a mark in parts", queue.find("\\r\\n\\r\\n") == (i < 5 ? null : 1));
	}
}

bool refuses(Function<void()> call) {
	try { call(); } catch (StateError error) { return true; } catch (IndexError error) { return true; }
	return false;
}

void run() {
	compare(1, 0, I64_MAX, 40);
	compare(2, 33290, 33290, 16645);
	compare(3, 7, 90, 30);
	findAsItComes();
	ByteQueue secret = ByteQueue(8, limit = 100);
	secret.push("password".toBytes());
	MemoryRange<u8> before = secret.waiting(4);
	before[0] = 80;
	secret.push("s".toBytes());
	check("the old memory is wiped", before[0] == 0 && before[3] == 0);
	MemoryRange<u8> now = secret.waiting();
	check("changed in place", string.fromBytes(now) == "Passwords");
	check("limit", refuses(() => { secret.room(92); }) && secret.length == 9 && secret.room(91).length == 91);
	check("too many", refuses(() => { secret.drop(10); }) && refuses(() => { secret.take(-1); }) && refuses(() => { secret.keep(92); }) && refuses(() => { secret.waiting(10); }) && refuses(() => { secret.room(-1); }));
	secret.wipe();
	check("wipe", secret.isEmpty && now[0] == 0 && secret.find("a") == null);
	secret.push("all".toBytes());
	MemoryRange<u8> own = secret.takeAll();
	secret.push("new".toBytes());
	check("takeAll", string.fromBytes(own) == "all" && string.fromBytes(secret.waiting()) == "new");
	Mutex<ByteQueue> shared = Mutex<ByteQueue>(ByteQueue(16));
	VoidTask adding = spawn(() => { shared.lock().value.push("from a thread".toBytes()); });
	adding.join();
	Console.print(string.fromBytes(shared.lock().value.waiting()));
}
"""

NUMBERS = """
void run() {
	f32 zero = 0.0;
	f32 none = zero / zero;
	f32 most = f32(1.0) / zero;
	Console.print(f"{Math.isFinite(f64(1.5))} {Math.isFinite(none)} {Math.isFinite(most)} {Math.isFinite(-most)} {Math.isFinite(f32(3.0e38))}");
	Console.print(f"{Math.isFiniteVec2(f32x2(1.0, 2.0))} {Math.isFiniteVec2(f32x2(1.0, none))} {Math.isFiniteVec3(f32x3(most, 1.0, 2.0))}");
	Console.print(f"{Math.isFiniteVec4(f32x4(1.0, 2.0, 3.0, 4.0))} {Math.isFiniteVec4(f32x4(1.0, 2.0, 3.0, -most))}");
	Console.print(f"{Math.alignUp(0, 16)} {Math.alignUp(1, 16)} {Math.alignUp(16, 16)} {Math.alignUp(4097, 4096)} {Math.alignUp(7, 1)}");
}
"""

CHECKS = """
void check(string what, bool isRight) {
	if (!isRight) { throw StateError(what); }
}
bool same<T : IEquatable>(Vector<T> a, Vector<T> b) {
	return a.memoryRange() == b.memoryRange();
}
"""


class CoreOperations(test_core_containers.Containers):
    def test_lists(self):
        self.prints(["[2, 4, 5, 6]", "[2, 4, 5, 6]", "4: 1 3 5 ", "2: 1 3 5 ", "removed", "3: 1 ", "5: 1 ", "truncated", "1: "],
                    "Math.Random", CHECKS + LISTS)

    def test_bytes(self):
        lost = "half of a UTF-16 surrogate pair is missing"
        self.prints(["37 -1 38 -1", "80 9 40 100", "65256 244", "004100e920acd83dde00", "A\U00010000\ufffdB\ufffd\ufffd",
                     lost, lost, lost, "UTF-16 has an even number of bytes"],
                    "Bytes.CRC8 Bytes.CRC16 Bytes.Hex Math.Random Text.UTF8", CHECKS + BYTES)

    def test_queues_and_slots(self):
        self.prints(["- 1 - 3 - 5 "], "Collections.Deque Collections.Handle Collections.HandleMap Collections.HandleTable Math.Random",
                    CHECKS + QUEUES)

    def test_bytes_that_wait_are_one_range(self):
        self.prints(["from a thread"], "Bytes.ByteQueue Concurrency.Mutex Concurrency.Task Math.Random", CHECKS + BYTE_QUEUE)

    def test_numbers(self):
        self.prints(["true false false false true", "true false false", "true false", "0 16 16 8192 7"], "", NUMBERS)


if __name__ == "__main__":
    unittest.main()
