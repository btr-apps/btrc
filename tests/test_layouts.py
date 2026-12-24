"""How types lie in memory and in files: structs with a `@layout`, offsets of fields, and how large a value can be.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_layouts
"""

import unittest

from btrc import templates
from btrc.loader import load
from test_build import ROOT
from test_fixed_arrays import Programs


class Records(Programs):
    def test_a_record_is_read_and_written_with_nothing_between_its_fields(self):
        self.prints("""import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteReader;
import Library.Core.Bytes.ByteWriter;
import Library.Core.MemoryRange;
@layout(little) public struct ZipEnd { public u32 signature = 0x06054B50; public u16 disk = 0; public u8 kind = 0; public u32 offset = 0; }
@layout(big) struct Udp { public u16 source = 0; public u16 target = 0; public i64 wide = 0; public f32 half = 0.5; public u8[3] tail = [0; 3]; public u16[2] words = [0; 2]; public ZipEnd inner = ZipEnd(); }
void show(MemoryRange<u8> bytes) {
	string text = "";
	for each in bytes { text += f"{each} "; }
	Console.print(text);
}
void main() {
	ZipEnd end = ZipEnd(disk = 258, kind = 7, offset = 0x01020304);
	ByteWriter writer = ByteWriter();
	writer.writeU8(255);
	writer.write(end);
	MemoryRange<u8> bytes = writer.toMemoryRange();
	show(bytes);
	Console.print(f"{Bytes.sizeOf<ZipEnd>()} {bytes.length}");
	ZipEnd again = bytes.read<ZipEnd>(1);
	Console.print(f"{again == end} {again.offset == 0x01020304}");
	Udp packet = Udp(source = 1, target = 2, wide = -2, tail = [1, 2, 3], words = [4, 5], inner = end);
	MemoryRange<u8> room = MemoryRange.allocate<u8>(Bytes.sizeOf<Udp>() + 3);
	room.write(3, packet);
	show(room);
	Console.print(f"{Bytes.sizeOf<Udp>()}");
	ByteReader reader = ByteReader(room.sliceFrom(3));
	Udp back = reader.read<Udp>();
	Console.print(f"{back == packet} {back.wide} {back.half} {back.words[1]} {back.inner.disk} {reader.isEOF}");
	try { room.write(4, packet); } catch (FormatError e) { Console.print(e.message()); }
	try { Console.print(bytes.read<ZipEnd>(2).disk); } catch (FormatError e) { Console.print(e.message()); }
	try { Console.print(bytes.read<ZipEnd>(-1).disk); } catch (FormatError e) { Console.print(e.message()); }
}
""", ["255 80 75 5 6 2 1 7 4 3 2 1 ", "11 12", "true true",
      "0 0 0 0 1 0 2 255 255 255 255 255 255 255 254 63 0 0 0 1 2 3 0 4 0 5 80 75 5 6 2 1 7 4 3 2 1 ", "34",
      "true -2 0.5 5 258 true", *["a record reaches past the end of the bytes"] * 3])

    def test_a_field_without_a_layout_is_an_error(self):
        needs = "E0103: '@layout' is for numbers, arrays of them and structs that have it too, and"
        for source, error in (
            ("@layout(little) struct Track { u16 number = 0; string title = \"\"; }", f"1:24: {needs} 'title' is string"),
            ("@layout(big) struct Outer { Plain[2] plain = [Plain(); 2]; }\nstruct Plain { u8 a = 0; }",
             f"1:21: {needs} 'plain' is Plain[2]"),
            ("@layout(big) @layout(little) struct Outer { u16 number = 0; }",
             "1:14: E0122: '@layout' is already on this declaration"),
            ("@layout(big) class Outer { u16 number = 0; }", "1:1: E0122: '@layout' is for a value type declaration"),
        ):
            with self.subTest(source):
                self.reports(f"{source}\nvoid main() {{ }}\n", [f"Main.btrc:{error}"])

    def test_only_a_struct_with_a_layout_is_read_from_bytes(self):
        self.reports("""struct Plain { public u8 a = 0; }
void main() { Console.print("ab".toBytes().read<Plain>().a); }
""", ["Main.btrc:2:49: E0103: expected a record, found Plain"])
        self.reports("""void main() { Console.print("ab".toBytes().read<u16>()); }
""", ["Main.btrc:1:49: E0103: expected a record, found u16"])

    def test_the_words_of_a_layout_are_free_names(self):
        self.prints("""@align(16) @layout(big) struct Outer { u16 little = 0; public static i64 count = 3; }
void main() {
	i64 big = 5;
	i64 layout = 6;
	Console.print(f"{big} {layout} {Outer.count} {@alignOf<Outer>()} {"ab".toBytes().read<Outer>().little}");
}""", ["5 6 3 16 24930"])

    def test_realtime_code_reads_and_writes_a_record(self):
        self.prints("""import Library.Core.MemoryRange;

@layout(little) struct Header { public u8 id = 0; public u16 length = 0; }

@realtime i32 roundTrip(MemoryRange<u8> bytes, i64 at) {
	if (!bytes.tryWrite(at, Header(7, 300))) { return -1; }
	Header? found = bytes.tryRead<Header>(at);
	return found == null ? -2 : i32(found.id) + i32(found.length);
}

void main() {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(8);
	Console.print(f"{roundTrip(bytes, 5)} {roundTrip(bytes, 6)} {roundTrip(bytes, -1)}");
	Console.print(f"{bytes[5]} {bytes[6]} {bytes[7]} {bytes.tryRead<Header>(6) == null}");
}
""", ["307 -1 -1", "7 44 1 true"])


class Sizes(Programs):
    """A large array is part of an object or a constant, never on a thread's stack."""

    def test_an_array_too_large_for_the_stack_or_for_any_place(self):
        advice = "16384 is the most on the stack: put it in an object's field, or use a MemoryRange"
        self.reports("""struct Page { public string[1000] names = [""; 1000]; public f32[60][40] rows = [[0.0; 40]; 60]; }
Page make() { return Page(); }
void show(Page page) {}
void main() {
	f32[4096] fine = [0.0; 4096];
	f32[4097] taps = [fine[0]; 4097];
	show(make());
}
""", [f"Main.btrc:2:6: E0103: 'make' takes 17600 bytes, and {advice}",
      f"Main.btrc:3:16: E0103: 'page' takes 17600 bytes, and {advice}",
      f"Main.btrc:6:12: E0103: 'taps' takes 16388 bytes, and {advice}"])
        self.reports("""class Big { public f32[536870912] taps = [0.0; 536870912]; public f64[268435455] fine = [0.0; 268435455]; }
class Rows { public u8[4294967296][4294967296] all = [[0; 4294967296]; 4294967296]; }
void main() {}
""", ["Main.btrc:1:35: E0103: 'taps' takes 2147483648 bytes, and 2147483647 is the most a type can have",
      "Main.btrc:2:48: E0103: 'all' takes 18446744073709551616 bytes, and 2147483647 is the most a type can have"])

    def test_how_much_an_enum_and_an_empty_struct_take(self):
        self.prints("""enum Color { red, green }
enum Tag : u8 { a, b }
enum Shape { one(i32[3000] points), other(i32[3000] points), none }
void main() {
	Color[4096] colors = [Color.green; 4096];
	Tag[16384] tags = [Tag.b; 16384];
	Shape shape = Shape.one([7; 3000]);
	Console.print(f"{i32(colors[4095])} {i32(tags[16383])}");
}
""", ["1 1"])
        advice = "16384 is the most on the stack: put it in an object's field, or use a MemoryRange"
        self.reports("""enum Color { red, green }
enum Shape { one(i32 point), other(i32[5000] points) }
struct Nothing { }
void enums() { Color[4097] colors = [Color.green; 4097]; }
void cases() { Shape shape = Shape.one(7); }
void main() { Nothing[16385] all = [Nothing(); 16385]; }
""", [f"Main.btrc:2:14: E0103: 'one' takes 20000 bytes, and {advice}",
      f"Main.btrc:4:28: E0103: 'colors' takes 16388 bytes, and {advice}",
      f"Main.btrc:5:22: E0103: 'shape' takes 20000 bytes, and {advice}",
      f"Main.btrc:6:30: E0103: 'all' takes 16385 bytes, and {advice}"])

    def test_a_large_array_in_an_object_a_constant_and_a_type(self):
        self.prints("""const u8[20000] TABLE = [7; 20000];
class Page { public static u8[40000] marks = [1; 40000]; public u8[40000] own = [2; 40000]; }
void main() {
	var page = Page();
	Page.marks[3] = 9;
	page.own[39999] += 1;
	Console.print(f"{TABLE[19999]} {Page.marks[3]} {page.own[39999]}");
}
""", ["7 9 3"])

    def test_a_thread_that_runs_out_of_stack_stops_there(self):
        language = load(ROOT / "spec")
        for system in ("c", "linux", "android", "macos", "ios"):
            self.assertIn("-fstack-clash-protection", templates.load(language, system).flags_for(""))


class Offsets(Programs):
    def test_offset_of_a_field(self):
        self.prints("""struct Cell { public u8 kind; public f32[3] w; public u32 tag; public Pair<u8, i64> pair; }
struct Pair<A, B> { public A left; public B right; }

i64 right<A, B>(A a, B b) { return @offsetOf<Pair<A, B>>(right); }

void main() {
	Console.print(f"{@offsetOf<Cell>(kind)} {@offsetOf<Cell>(w)} {@offsetOf<Cell>(tag)} {@offsetOf<Cell>(pair)}");
	Console.print(f"{@offsetOf<Pair<u8, i32>>(right)} {right(u8(1), i64(2))}");
}
""", ["0 4 16 24", "4 8"])
        self.reports("""struct Cell { public u8 kind; }
class Track { public i32 plays = 0; }
void name() { i64 made = @offsetOf<Cell>(tag); }
void object() { i64 made = @offsetOf<Track>(plays); }
void number() { i64 made = @offsetOf<i32>(plays); }
void any<T>(T value) { i64 made = @offsetOf<T>(plays); }
void main() {}
""", ["Main.btrc:3:42: E0101: 'Cell' has no member 'tag'",
      "Main.btrc:4:38: E0103: expected a struct, found Track",
      "Main.btrc:5:38: E0103: expected a struct, found i32",
      "Main.btrc:6:45: E0103: expected a struct, found T"])


if __name__ == "__main__":
    unittest.main()
