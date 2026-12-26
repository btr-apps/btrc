"""What a constant can be, and where a program can use one as a number."""

import os
import subprocess
import sys
import unittest

from test_fixed_arrays import LENGTH, ROOT, STORED, Programs, build


class Values(Programs):
    def test_what_is_worked_out_from_other_constants(self):
        name = self.prints("""const i32 WIDTH = 10;
const i32 HALF = WIDTH / 2;
const u8 REST = 200 % 7;
const i64 BELOW = -7 / 2 * 3;
const f32[HALF] ROW = [1; HALF];
class Grid { public static const i32 SIDE = HALF / 2 + 1; public f32[Grid.SIDE] all = [2; Grid.SIDE]; }
void main() { Console.print(f"{HALF} {REST} {BELOW} {ROW.length} {Grid.SIDE} {Grid().all.length}"); }
""", ["5 4 -9 5 3 3"])
        self.assertNotIn("divide", self.code(name))
        why = "E0118: the value of a module's constant is made of numbers, texts, operators and other constants"
        self.reports("const i32 NONE = 0;\nconst i32 BAD = 4 / NONE;\nconst i8 LEAST = -128;\nconst i8 PAST = LEAST / -1;\nvoid main() {}\n",
                     [f"Main.btrc:2:19: {why}", f"Main.btrc:4:23: {why}"])

    def test_every_kind_of_value_can_be_stored(self):
        """A static field of these types that isn't a constant can call something: it is made at its first use."""
        name = self.prints("""const f16[2] HALVES = [1, 2.5];
const bf16[3] BRAINS = [1, -2.5, 0.1];
const f16 LOW = -0.1;
const i32?[3] SOME = [1, null, 3];
const i32? NONE = null;
enum Side { Left, Right }
struct Row { public string name = "z"; public Side? side = null; }
const Row? FIRST = Row("x");
const Row?[2] ROWS = [null, Row("y", Side.Right)];
const Side?[2] SIDES = [Side.Right, null];
const (i32, f32)[2] PAIRS = [(1, 2.5), (3, 4.5)];
const (string, i32) NAMED = ("kick", 4);
const (string, i32)[2] ALL = [NAMED, ("snare", 5)];
const string?[3] TEXTS = ["a", null, "c"];
class Holder {
	public static const f16[2] HALVES = [1, 2];
	public static const (i32, i32?) PAIR = (7, 8);
	public static const string? NAME = "n";
	public static f16 gain = f16(0.5);
	public static i32? chosen = or0(null) + 9;
}
i32 or0(i32? value) { if (value == null) { return 0; } return value; }
void main() {
	Console.print(f"{HALVES[1]} {BRAINS[1]} {f32(HALVES[0]) + f32(BRAINS[0])} {LOW == -0.1} {Holder.HALVES[1]}");
	Console.print(f"{or0(SOME[0])} {or0(SOME[1])} {or0(SOME[2])} {or0(NONE)}");
	for each in PAIRS { var (n, x) = each; Console.print(f"{n} {x}"); }
	for each in ALL { var (text, n) = each; Console.print(f"{text} {n}"); }
	string? last = TEXTS[2];
	if (last != null) { Console.print(f"{last} {TEXTS[1] == null}"); }
	var (seven, eight) = Holder.PAIR;
	Console.print(f"{FIRST} {ROWS[0]} {ROWS[1]} {SIDES[0]} {SIDES[1]} {Holder.NAME}");
	Console.print(f"{seven} {or0(eight)} {Holder.gain} {or0(Holder.chosen)}");
}
""", ["2.5 -2.5 2 true 2", "1 0 3 0", "1 2.5", "3 4.5", "kick 4", "snare 5", "c true",
      'Row(name = "x", side = null) null Row(name = "y", side = Side.Right) Side.Right null n', "7 8 0.5 9"])
        self.assertIn("0x4100", self.code(name))  # 2.5 as an f16: nothing converts it when the program runs

    def test_the_16_bits_of_a_number(self):
        """What the compiler writes for a literal is what the program gets when it converts the same f64."""
        numbers = "0", "1", "65280", "0.1", "0.33325195", "1000.7", "6.103515625e-05", "6.1e-5", "5.9604644775390625e-08", "2.98e-8"
        self.prints("void main() {\n" + "".join(
            f"\t{{ f64 x = {each}; f16 a = {each}; bf16 b = {each}; Console.print(a == f16(x) && b == bf16(x) && -a == f16(-x)); }}\n"
            for each in numbers) + "}\n", ["true"] * len(numbers))

    def test_a_struct_can_leave_out_what_has_a_default(self):
        self.prints("""struct Way { public i32 to; public i32? cost = null; public string name = "x"; public bool open = true; public u8 mark = 'a'; public f32 far = -1.5; }
const Way HOME = Way(3);
const Way[2] ALL = [Way(1), Way(2, 9)];
void main() {
	Console.print(f"{HOME.to} {HOME.cost == null} {ALL[0].name} {ALL[1].cost == null} {ALL[1].open} {ALL[1].mark} {HOME.far}");
}
""", ["3 true x false true 97 -1.5"])
        self.reports("i32 seven() { return 7; }\nstruct Way { public i32 to; public i32 cost = seven(); }\nconst Way HOME = Way(3);\nvoid main() {}\n",
                     [f"Main.btrc:3:18: {STORED}"])


    def test_a_struct_is_data_too_when_the_store_has_all_else(self):
        # Such a build writes no C before it looks at the constant, so it has loaded none of the target's templates.
        source = "struct Way { public i32 to; public i32? cost = null; }\n%svoid main() {}\n"
        self.assertEqual(build(self.package(source % ""), self.folder / "store").diagnostics, [])
        (self.folder / "Arrays1/Main.btrc").write_text(source % "const Way HOME = Way(3);\n")
        done = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "build", self.folder / "Arrays1", "--store", self.folder / "store"],
                              capture_output=True, text=True, env=os.environ | {"PYTHONPATH": str(ROOT / "engine/python")})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


class Numbers(Programs):
    def test_a_local_constant(self):
        self.prints("""i32 kindOf(i64 at) {
	const i32 one = 1;
	const i64 two = one + 1;
	switch (at) { case one: return 10; case two: return 20; default: return 0; }
}
void main() {
	const i32 count = 3;
	f32[count] all = [1; count];
	const i32 last = count - 1;
	Function<i64()> twice = () => { i32[count * 2] more = [0; count * 2]; return more.length; };
	Console.print(f"{all.length} {all[last]} {twice()} {kindOf(1)} {kindOf(2)} {kindOf(3)}");
}
""", ["3 1 6 10 20 0"])
        self.reports("""const i32 COUNT = 2;
void a(i32 many) { const i32 chosen = many; i32[chosen] all = [1]; }
void b() { i32 COUNT = 3; i32[COUNT] all = [1, 2, 3]; }
void c() { const i32 none = 0; i32[none] all = []; }
void d() { const i32 two = 2; i32[two] all = [1, 2, 3]; }
void e() { const i32 two = 2; i32[two] all = [1, 2]; all[two] = 1; }
void main() {}
""", [f"Main.btrc:2:49: {LENGTH}, not 'chosen'", f"Main.btrc:3:31: {LENGTH}, not 'COUNT'",
      "Main.btrc:4:35: E0102: a length is a whole number from 1, not 0", "Main.btrc:5:46: E0103: 3 elements given, 2 needed",
      "Main.btrc:6:58: E0142: index 2 is out of range for length 2"])

    def test_the_number_that_a_type_parameter_stands_for(self):
        self.prints("""i64 size<T, N : Number>(T[N] all) { return N; }
class Ring<T, N : Number> {
	T[N] all;
	public Ring(T first) { self.all = [first; N]; }
	public i64 last { get { return N - 1; } }
}
void main() { i32[4] a = [1, 2, 3, 4]; Console.print(f"{size(a)} {Ring<i32, 9>(1).last}"); }
""", ["4 8"])
        self.reports("i64 size<T>(T one) { return T; }\ni64 more<N : Number>(i32[N] all) { return M; }\nvoid main() {}\n",
                     ["Main.btrc:1:29: E0101: 'T' is a type, not a variable", "Main.btrc:2:43: E0101: unknown name 'M'"])

    def test_either_of_two_arrays(self):
        self.prints("""i32[2] pick(i32 n) { return n == 0 ? [1, 2] : n == 1 ? [3, 4] : [5, 6]; }
void main() {
	bool big = pick(0)[0] == 1;
	f32[2] a = big ? [1, 2] : [3, 4];
	Vector<i32> list = big ? [1, 2, 3] : [4];
	i32[2] b = [8, 9];
	b = big ? b : [3, 4];
	Console.print(f"{a[1]} {list.length} {b[0]} {pick(1)[1]} {pick(2)[0]}");
}
""", ["2 3 8 4 5"])
        self.reports("void a(bool big) { i32[2] x = big ? [1, 2] : [3, 4, 5]; }\nvoid main() {}\n",
                     ["Main.btrc:1:46: E0103: 3 elements given, 2 needed"])
