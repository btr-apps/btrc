"""Numbers in `Library.Core`: their text (`NumberWriter`, `NumberReader`) and `Math`, checked against
Python's correctly rounded `float` and `repr` and against `decimal` with 60 digits.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_numbers
"""

import itertools
import math
import random
import struct
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from decimal import Decimal, getcontext, localcontext
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest, tables  # noqa: E402
from shared_tools import for_one_line  # noqa: E402

getcontext().prec = 60

# Each argument is a letter and a value: the bits of a number to write and read back, or text to read.
TEXT = """
u64 doubleBits(f64? value) { return value != null ? Math.f64ToBits(value) : 1; }

u32 singleBits(f32? value) { return value != null ? Math.f32ToBits(value) : 1; }

i32 main(Vector<string> args) {
	// The first one is the program's own path.
	for (i64 index = 1; index < args.length; index += 1) {
		string arg = args[index];
		string rest = arg.sliceFrom(1);
		if (arg.startsWith("d")) {
			string text = f"{Math.f64FromBits(rest.parseU64() || 0)}";
			Console.print(f"{text} {doubleBits(text.parseF64())}");
		} else if (arg.startsWith("s")) {
			string text = f"{Math.f32FromBits(u32(rest.parseU64() || 0))}";
			Console.print(f"{text} {singleBits(text.parseF32())}");
		} else {
			Console.print(f"{doubleBits(rest.parseF64())} {singleBits(rest.parseF32())}");
		}
	}
	return 0;
}
"""

# Every number of a 16-bit type that is not negative, each with its text and what that reads back as.
SMALL = """
void main() {
	for (i64 bits = 0; bits < INFINITY; bits += 1) {
		i64 stored = bits >> FRACTION;
		i64 significand = stored == 0 ? bits : (bits & ((1 << FRACTION) - 1)) + (1 << FRACTION);
		TYPE value = TYPE(Math.ldexp(f64(significand), Math.max(stored, 1) - 1 + LOWEST));
		f64? back = f"{value}".parseF64();
		Console.print(f"{value} {back != null && TYPE(back) == value} {-value}");
	}
}
"""

# The first argument names a function; the others are the bits of what to give it. `single` takes the root of an f32.
MATH = """
i32 main(Vector<string> args) {
	string name = args[1];
	for (i64 index = 2; index < args.length; index += 1) {
		u64 bits = args[index].parseU64() || 0;
		f64 x = Math.f64FromBits(bits);
		if (name == "single") {
			Console.print(u64(Math.f32ToBits(sqrt(Math.f32FromBits(u32(bits))))));
		} else {
			Console.print(Math.f64ToBits(name == "Math.sqrt" ? Math.sqrt(x) : sqrt(x)));
		}
	}
	return 0;
}
"""

# The first argument names a function of `Math`; the others are the bits of two numbers for each call.
ELEMENTARY = """
f64 call(string name, f64 x, f64 y) {
	if (name == "exp") { return Math.exp(x); }
	if (name == "log") { return Math.log(x); }
	if (name == "log2") { return Math.log2(x); }
	if (name == "log10") { return Math.log10(x); }
	if (name == "sin") { return Math.sin(x); }
	if (name == "cos") { return Math.cos(x); }
	if (name == "tan") { return Math.tan(x); }
	if (name == "asin") { return Math.asin(x); }
	if (name == "acos") { return Math.acos(x); }
	if (name == "atan") { return Math.atan(x); }
	if (name == "cbrt") { return Math.cbrt(x); }
	if (name == "atan2") { return Math.atan2(x, y); }
	if (name == "hypot") { return Math.hypot(x, y); }
	if (name == "pow") { return Math.pow(x, y); }
	if (name == "trunc") { return Math.trunc(x); }
	if (name == "floor") { return Math.floor(x); }
	if (name == "ceil") { return Math.ceil(x); }
	if (name == "round") { return Math.round(x); }
	return Math.ldexp(x, i64(y));
}

i32 main(Vector<string> args) {
	for (i64 index = 2; index < args.length; index += 2) {
		f64 x = Math.f64FromBits(args[index].parseU64() || 0);
		f64 y = Math.f64FromBits(args[index + 1].parseU64() || 0);
		Console.print(Math.f64ToBits(call(args[1], x, y)));
	}
	return 0;
}
"""


class Program:
    """A package of one file, built once."""

    def __init__(self, case: type[unittest.TestCase], name: str, code: str, toml: str = "", profile: str = "") -> None:
        folder = tempfile.TemporaryDirectory()
        case.addClassCleanup(folder.cleanup)
        package = Path(folder.name) / name
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(name, "Library.Core"))
        tables(package, toml)
        (package / "Main.btrc").write_text(code)
        result = build(package, Path(folder.name) / "store", jobs=2, profile=profile)
        if result.diagnostics:
            raise AssertionError("\n".join(result.diagnostics))
        self.executable = result.executable

    def lines(self, *args: object, first: tuple[str, ...] = ()) -> list[str]:
        """What it prints for these arguments, one or two for a line. `first` comes before them, however many runs they take."""
        return [line for part in for_one_line([*map(str, args)], 2)
                for line in subprocess.run([self.executable, *first, *part], check=True, capture_output=True, text=True).stdout.splitlines()]


def bits(value: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", value))[0]


def double(raw: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", raw))[0]


def single(raw: int) -> float:
    return struct.unpack("<f", struct.pack("<I", raw))[0]


def nearest(text: str | Fraction, precision: int, lowest: int, infinity: int) -> int:
    """The bits of the number nearest to a decimal text, with ties to the even one, in exact arithmetic.
    The number is `significand * 2**exponent`, with `precision` bits and an exponent from `lowest` up."""
    value = abs(Fraction(text))
    sign = infinity + (1 << precision - 1) if str(text).startswith("-") else 0
    if value == 0:
        return sign
    exponent = max(value.numerator.bit_length() - value.denominator.bit_length() - precision - 1, lowest)
    while (significand := round(value / Fraction(2) ** exponent)) > 1 << precision:  # round() takes a tie to even
        exponent += 1
    return sign | min((exponent - lowest << precision - 1) + significand, infinity)


SINGLE = (24, -149, 0x7F800000)


def digits(text: str) -> str:
    return text.lstrip("-").split("e")[0].replace(".", "").strip("0")


class NumberText(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.program = Program(cls, "NumberText", TEXT)

    def assert_doubles(self, numbers: list[int]) -> None:
        for raw, line in zip(numbers, self.program.lines(*(f"d{raw}" for raw in numbers)), strict=True):
            text, back = line.split(" ")
            value = double(raw)
            self.assertEqual((float(text), int(back)), (value, raw), repr(value))
            self.assertEqual(digits(text), digits(repr(value)), repr(value))

    def test_random_bits_read_back_as_the_same_number_from_the_shortest_text(self):
        source = random.Random(1)
        self.assert_doubles([raw for raw in (source.getrandbits(64) for _ in range(6000)) if raw >> 52 & 2047 != 2047])

    def test_everyday_numbers(self):
        source = random.Random(2)
        self.assert_doubles([bits(round(source.uniform(-1000, 1000), source.randrange(17))) for _ in range(3000)])

    def test_powers_of_two_and_their_neighbours(self):
        self.assert_doubles([(power << 52) + step for power in range(1, 2047) for step in (-1, 0, 1)])

    def test_subnormal_numbers(self):
        source = random.Random(3)
        self.assert_doubles([*range(1, 60), *(source.getrandbits(source.randrange(1, 53)) for _ in range(1500)),
                             (1 << 52) - 1])

    def test_singles(self):
        source = random.Random(4)
        numbers = [raw for raw in (source.getrandbits(32) for _ in range(4000)) if raw >> 23 & 255 != 255]
        numbers += [*range(1, 60), *((power << 23) + step for power in range(1, 255) for step in (-1, 0, 1))]
        for raw, line in zip(numbers, self.program.lines(*(f"s{raw}" for raw in numbers)), strict=True):
            text, back = line.split(" ")
            self.assertEqual((nearest(text, *SINGLE), int(back)), (raw, raw), text)
            self.assert_shortest(text, raw, single(raw), SINGLE)

    def assert_shortest(self, text: str, raw: int, value: float, form: tuple[int, int, int]) -> None:
        """`text` reads back as `raw`, nothing with fewer digits does, and nothing as short is closer."""
        self.assertEqual(nearest(text, *form), raw, text)
        count = max(len(digits(text)), 1)
        exact = abs(Fraction(value))
        unit = Fraction(10) ** (Decimal(value).copy_abs().adjusted() - count + 1) if value else Fraction(1)
        for step in (0, 1) if count > 1 else ():
            shorter = (exact // (unit * 10) + step) * unit * 10
            self.assertNotEqual(nearest(shorter, *form), raw & ~(form[2] + (1 << form[0] - 1)), (text, shorter))
        closest = round(exact / unit) * unit
        if nearest(closest, *form) == raw & ~(form[2] + (1 << form[0] - 1)):
            self.assertEqual(abs(Fraction(text)), closest, text)

    def assert_small(self, name: str, precision: int, lowest: int, infinity: int) -> None:
        code = SMALL.replace("TYPE", name).replace("INFINITY", str(infinity)).replace("FRACTION", str(precision - 1))
        lines = Program(self.__class__, name.title(), code.replace("LOWEST", str(lowest))).lines()
        self.assertEqual(len(lines), infinity)
        for raw, line in enumerate(lines):
            text, same, negative = line.split(" ")
            self.assertEqual((same, negative), ("true", "-" + text))
            stored = raw >> precision - 1
            significand = raw if stored == 0 else (raw & (1 << precision - 1) - 1) + (1 << precision - 1)
            value = math.ldexp(significand, max(stored, 1) - 1 + lowest)
            self.assert_shortest(text, raw, value, (precision, lowest, infinity))

    def test_every_f16(self):
        self.assert_small("f16", 11, -24, 0x7C00)

    def test_every_bf16(self):
        self.assert_small("bf16", 8, -133, 0x7F80)

    def assert_read(self, texts: list[str]) -> None:
        for text, line in zip(texts, self.program.lines(*(f"t{text}" for text in texts)), strict=True):
            self.assertEqual(line, f"{bits(float(text))} {nearest(text, *SINGLE)}", text[:80])

    def test_numbers_that_parsers_get_wrong(self):
        self.assert_read([
            "2.2250738585072011e-308", "2.2250738585072012e-308", "2.2250738585072014e-308", "4.9406564584124654e-324",
            "2.4703282292062327e-324", "2.4703282292062328e-324", "1.7976931348623157e308", "1.7976931348623158e308",
            "1.7976931348623159e308", "1e309", "-1e309", "1e-400", "9007199254740993", "9007199254740993.0",
            "9007199254740992.999999999999999999999999999999", "9007199254740993.000000000000000000000000000001",
            "0.500000000000000166533453693773481063544750213623046875", "3.518437208883201171875e13", "62.5364939768271845828",
            "8.10109172351e-10", "1.50000000000000011102230246251565", "9355950000000000000.00000000000000000000000000000001",
            "358416272e-33", "6.02214076e23", "0.1", "0.3", "1e23", "8.5e22", "89255.0e-22", "123456789012345678901234567890",
            "1.00000005960464477539062499999999999999999999", "1.000000059604644775390625",
            "1.00000005960464477539062500000000000000000001", "3.4028235677973366e38", "3.4028235677973365e38",
            "7.006492321624085e-46", "7.0064923216240854e-46", "1.1754943508222875e-38", "0e99999", "-0e-99999", "-0.0", "+5.",
            ".5", "0." + "0" * 400 + "1e401", "1" + "0" * 400 + "e-400", "1e+0000000000000000000000000000007"])

    def test_the_middle_between_two_numbers_goes_to_the_even_one(self):
        source = random.Random(5)
        texts = []
        for exponent in [0, 0, 0, 1, 2, 2046, *(source.randrange(2046) for _ in range(120))]:
            raw = (exponent << 52) + source.getrandbits(52)
            middle = (Fraction(double(raw)) + Fraction(double(raw + 1 if exponent < 2046 else raw - 1))) / 2
            shift = max(middle.denominator.bit_length() - 1, 0)
            whole = str(middle.numerator * 5**shift)
            texts += [f"{whole}e-{shift}", f"{whole}{'0' * 30}1e-{shift + 31}", f"{int(whole) * 10 - 1}e-{shift + 1}"]
        sys.set_int_max_str_digits(0)
        for text, line in zip(texts, self.program.lines(*(f"t{text}" for text in texts)), strict=True):
            self.assertEqual(int(line.split(" ")[0]), bits(float(text)), text[:80])

    def test_text_that_is_no_number(self):
        texts = ["", "-", "+", ".", "e5", "1e", "1e+", "1.2.3", "1,5", "0x10", " 1", "1 ", "--1", "inf", "nan", "1_000"]
        self.assertEqual(self.program.lines(*(f"t{text}" for text in texts)), ["1 1"] * len(texts))


class Functions(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.program = Program(cls, "Functions", MATH)

    def assert_roots(self, name: str, numbers: list[int], precision: int, lowest: int, infinity: int) -> None:
        """Every root is the number nearest to the exact one. That is never a middle, so squares decide it."""
        width = 1 << precision - 1

        def value(raw: int) -> Fraction:
            stored = raw // width
            significand = raw if stored == 0 else raw % width + width
            return significand * Fraction(2) ** (lowest + max(stored, 1) - 1)

        roots = self.program.lines(*numbers, first=(name,))
        for raw, root in zip(numbers, map(int, roots), strict=True):
            below, above = ((value(root + step) + value(root)) / 2 for step in (-1, 1))
            self.assertTrue(0 < root < infinity and below ** 2 < value(raw) < above ** 2, f"{name} of bits {raw}: {root}")

    def test_square_roots_are_correctly_rounded(self):
        source = random.Random(5)
        doubles = [raw for raw in (source.getrandbits(63) for _ in range(4000)) if raw >> 52 != 2047]
        doubles += [1, 2, 3, (1 << 52) - 1, 1 << 52, (2047 << 52) - 1, bits(2.0), bits(9.0), bits(1.0) - 1, bits(1.0) + 1]
        doubles += [source.getrandbits(source.randrange(2, 53)) | 1 for _ in range(500)]
        for name in ("Math.sqrt", "sqrt"):
            self.assert_roots(name, doubles, 53, -1074, 2047 << 52)
        singles = [raw for raw in (source.getrandbits(31) for _ in range(4000)) if raw >> 23 != 255]
        singles += [1, 2, 3, (1 << 23) - 1, 1 << 23, (255 << 23) - 1]
        self.assert_roots("single", singles, 24, -149, 255 << 23)

    def test_square_roots_of_zero_infinity_and_negative_numbers(self):
        nan = 0x7FF8000000000000
        given = [(0.0, bits(0.0)), (-0.0, bits(-0.0)), (math.inf, bits(math.inf)), (-math.inf, nan), (-1.0, nan),
                 (-5e-324, nan), (math.nan, nan)]
        for name in ("Math.sqrt", "sqrt"):
            for value, expected in given:
                self.assertEqual(self.program.lines(name, bits(value)), [str(expected)], f"{name}({value})")


def arctangent(x: Decimal) -> Decimal:
    """Half angles until the series is quick."""
    halvings = 0
    while abs(x) > Decimal("0.05"):
        x, halvings = x / (1 + (1 + x * x).sqrt()), halvings + 1
    return x and series(x, x * x, lambda index: Decimal(index * 2 - 1) / (index * 2 + 1)) * 2 ** halvings


def series(first: Decimal, square: Decimal, ratio: Callable[[int], Decimal]) -> Decimal:
    """`first`, then every term the one before it times `-square * ratio(index)`."""
    total, term, index = first, first, 1
    while abs(term) > abs(total).scaleb(-getcontext().prec):
        term *= -square * ratio(index)
        total, index = total + term, index + 1
    return total


class Angles:
    """Angles with as many digits of PI as the largest `f64` needs."""

    with localcontext(prec=420):
        PI = 4 * (4 * arctangent(Decimal(1) / 5) - arctangent(Decimal(1) / 239))
        HALF = PI / 2

    @classmethod
    def sine_and_cosine(cls, x: float) -> tuple[Decimal, Decimal]:
        with localcontext(prec=420):
            turns = (Decimal(x) / cls.HALF).to_integral_value()
            rest = Decimal(x) - turns * cls.HALF
        rest = +rest
        sine = rest and series(rest, rest * rest, lambda index: Decimal(1) / (2 * index * (2 * index + 1)))
        cosine = series(Decimal(1), rest * rest, lambda index: Decimal(1) / (2 * index * (2 * index - 1)))
        return ((sine, cosine), (cosine, -sine), (-sine, -cosine), (-cosine, sine))[int(turns) % 4]

    @classmethod
    def of_point(cls, y: Decimal, x: Decimal) -> Decimal:
        angle = 2 * arctangent(abs(y) / ((x * x + y * y).sqrt() + abs(x)))
        return (cls.PI - angle if x < 0 else angle).copy_sign(y)


EXACT: dict[str, Callable[[float, float], Decimal]] = {
    "exp": lambda x, _: Decimal(x).exp(),
    "log": lambda x, _: Decimal(x).ln(),
    "log2": lambda x, _: Decimal(x).ln() / Decimal(2).ln(),
    "log10": lambda x, _: Decimal(x).log10(),
    "pow": lambda x, y: (Decimal(x).ln() * Decimal(y)).exp(),
    "sin": lambda x, _: Angles.sine_and_cosine(x)[0],
    "cos": lambda x, _: Angles.sine_and_cosine(x)[1],
    "tan": lambda x, _: Angles.sine_and_cosine(x)[0] / Angles.sine_and_cosine(x)[1],
    "atan": lambda x, _: arctangent(Decimal(x)),
    "atan2": lambda y, x: Angles.of_point(Decimal(y), Decimal(x)),
    "asin": lambda x, _: Angles.of_point(Decimal(x), (1 - Decimal(x) ** 2).sqrt()),
    "acos": lambda x, _: Angles.of_point((1 - Decimal(x) ** 2).sqrt(), Decimal(x)),
    "cbrt": lambda x, _: (abs(Decimal(x)).ln() / 3).exp().copy_sign(Decimal(x)),
    "hypot": lambda x, y: (Decimal(x) ** 2 + Decimal(y) ** 2).sqrt(),
}


# Each pair of arguments is two numbers to multiply.
PRODUCTS = """
i32 main(Vector<string> args) {
	for (i64 index = 1; index + 1 < args.length; index += 2) {
		var (high, low) = Math.mulU64Wide(args[index].parseU64() || 0, args[index + 1].parseU64() || 0);
		Console.print(f"{high} {low}");
	}
	return 0;
}
"""


class Products(unittest.TestCase):
    def test_all_128_bits_of_a_product(self):
        edges = [0, 1, 2, 2**32 - 1, 2**32, 2**32 + 1, 2**63 - 1, 2**63, 2**64 - 2**32, 2**64 - 2, 2**64 - 1]
        source = random.Random(11)
        pairs = [*itertools.product(edges, repeat=2),
                 *((source.getrandbits(64), source.getrandbits(64)) for _ in range(3000)),
                 *((source.getrandbits(source.randrange(1, 65)), source.choice(edges)) for _ in range(1000))]
        found = Program(self, "Products", PRODUCTS).lines(*(str(number) for pair in pairs for number in pair))
        self.assertEqual(found, [f"{a * b >> 64} {a * b & 2**64 - 1}" for a, b in pairs])


class Elementary(unittest.TestCase):
    """Every function is less than one unit in the last place off, wherever its argument is."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.program = Program(cls, "Elementary", ELEMENTARY)
        cls.source = random.Random(7)

    def call(self, name: str, pairs: list[tuple[float, float]]) -> list[float]:
        lines = self.program.lines(*(bits(value) for pair in pairs for value in pair), first=(name,))
        return [struct.unpack("<d", struct.pack("<Q", int(line)))[0] for line in lines]

    def assert_close(self, name: str, pairs: list[tuple[float, float]]) -> None:
        for pair, found in zip(pairs, self.call(name, pairs), strict=True):
            exact = EXACT[name](*pair)
            self.assertLess(abs(Decimal(found) - exact), Decimal(math.ulp(float(exact))), f"{name}{pair}: {found}")

    def anything(self) -> float:
        return struct.unpack("<d", struct.pack("<Q", self.source.randrange(1, 2047 << 52)))[0]

    def near_one(self) -> float:
        return 1 + self.source.uniform(-1, 1) * 2.0 ** -self.source.randrange(1, 52)

    def signed(self, value: float) -> float:
        return value * self.source.choice((-1, 1))

    def test_logarithms(self):
        numbers = [5e-324, 2.2e-308, 1.7976931348623157e308, 1.413955153550519, 0.9999999999999999, 1.0000000000000002]
        for _ in range(150):
            numbers += [self.anything(), self.near_one(), self.source.uniform(0, 100)]
        for name in ("log", "log2", "log10"):
            self.assert_close(name, [(x, 0.0) for x in numbers if x != 1])
        powers = [(2.0 ** exponent, 0.0) for exponent in range(-1074, 1024)]
        self.assertEqual(self.call("log2", powers), [float(exponent) for exponent in range(-1074, 1024)])
        self.assertEqual(self.call("log10", [(float(10 ** e), 0.0) for e in range(23)]), [float(e) for e in range(23)])

    def test_powers(self):
        self.assert_close("exp", [(self.source.uniform(-745, 709.7), 0.0) for _ in range(200)]
                          + [(self.signed(self.anything() % 1), 0.0) for _ in range(100)])
        pairs = [(1.4129048186583744, -1990.099424472112), (0.9999999999999999, 6e18), (10.0, 22.0), (3.0, 40.0)]
        while len(pairs) < 500:
            x = self.source.choice((self.anything(), self.near_one(), self.source.uniform(0, 10)))
            if x != 1:
                exponents = self.source.uniform(-745, 709) / math.log(x), self.source.uniform(-5, 5)
                pairs += [(x, y) for y in exponents if -745 < y * math.log(x) < 709.7]
        self.assert_close("pow", pairs)

    def test_angles(self):
        numbers = [728.849495632832, 45.553093477052, 6381956970095103.0 * 2.0 ** 797, 1e-9, 1.7976931348623157e308]
        numbers += [float(Angles.HALF * turns) for turns in range(1, 200)]
        for _ in range(100):
            turns = self.source.randrange(1, 2 ** self.source.randrange(10, 60))
            numbers += [self.source.uniform(-10, 10), self.signed(self.anything()), float(Angles.HALF * turns)]
        for name in ("sin", "cos", "tan"):
            self.assert_close(name, [(x, 0.0) for x in numbers])

    def test_angles_of_a_point(self):
        near = [math.copysign(1 - abs(self.near_one() - 1), self.signed(1.0)) for _ in range(150)]
        unit = [x for x in near + [self.source.uniform(-1, 1) for _ in range(150)] if abs(x) < 1]
        for name in ("asin", "acos", "atan"):
            self.assert_close(name, [(x, 0.0) for x in unit])
        self.assert_close("atan", [(self.signed(self.anything()), 0.0) for _ in range(100)])
        self.assert_close("atan2", self.pairs())

    def pairs(self) -> list[tuple[float, float]]:
        """Two numbers of any size that are at most 2^60 times each other, and two small ones."""
        found = []
        for _ in range(150):
            x = self.anything()
            y = min(max(x * 2.0 ** self.source.uniform(-60, 60), 5e-324), 1.7e308)
            found += [(self.signed(x), self.signed(y)), (self.source.uniform(-9, 9), self.source.uniform(-9, 9))]
        return found

    def test_roots_and_scaling(self):
        self.assert_close("cbrt", [(self.signed(self.anything()), 0.0) for _ in range(300)])
        fit = [(x, y) for x, y in self.pairs() if max(abs(x), abs(y)) < 1.2e308]
        self.assert_close("hypot", fit)
        scaled = [(self.source.random(), -float(self.source.randrange(1000, 1080))) for _ in range(500)]
        self.assertEqual(self.call("ldexp", scaled), [math.ldexp(x, int(y)) for x, y in scaled])

    def test_whole_numbers(self):
        # A result has the sign of the argument, also where it is zero. `Fraction` is exact, where `x + 0.5` may round.
        half = Fraction(1, 2)
        exact = {"trunc": math.trunc, "floor": math.floor, "ceil": math.ceil,
                 "round": lambda x: math.floor(Fraction(x) + half) if x >= 0 else math.ceil(Fraction(x) - half)}
        middle = [0.0, 0.5, 1.0, 1.5, 2.5, 1e15 + 0.5, 2.0**51 + 0.5, 2.0**52 - 0.5, 2.0**52, 2.0**53, 2.0**63, 5e-324]
        near = [each for one in middle for each in (math.nextafter(one, 0), one, math.nextafter(one, math.inf))]
        numbers = [*near, *(self.anything() for _ in range(500)), *(self.source.uniform(0, 1e4) for _ in range(500)),
                   *(self.source.randrange(10**6) / 2 for _ in range(500)), 1.7976931348623157e308]
        numbers += [-each for each in numbers]
        for name, function in exact.items():
            found = self.call(name, [(each, 0.0) for each in numbers])
            expected = [math.copysign(float(function(each)), each) for each in numbers]
            self.assertEqual([*map(repr, found)], [*map(repr, expected)], name)
            for each in (math.inf, -math.inf, math.nan):
                self.assert_same(name, each, 0.0, each)

    def test_special_values_are_those_of_ieee_754(self):
        inf, nan, right = math.inf, math.nan, math.pi / 2
        for name, x, y, expected in [
                ("exp", -inf, 0.0, 0.0), ("exp", inf, 0.0, inf), ("exp", -0.0, 0.0, 1.0), ("exp", 709.8, 0.0, inf),
                ("log", -0.0, 0.0, -inf), ("log", inf, 0.0, inf), ("log", -1.0, 0.0, nan), ("log", 1.0, 0.0, 0.0),
                ("log2", 0.0, 0.0, -inf), ("log10", -inf, 0.0, nan), ("log10", nan, 0.0, nan),
                ("pow", nan, 0.0, 1.0), ("pow", 1.0, nan, 1.0), ("pow", -2.0, 3.0, -8.0), ("pow", -2.0, 0.5, nan),
                ("pow", -0.0, -3.0, -inf), ("pow", 0.0, -2.0, inf), ("pow", 2.0, 1e300, inf), ("pow", 2.0, -1e300, 0.0),
                ("pow", 0.5, inf, 0.0), ("pow", -1.0, inf, 1.0), ("pow", -inf, 3.0, -inf), ("pow", inf, -1.0, 0.0),
                ("sin", -0.0, 0.0, -0.0), ("sin", inf, 0.0, nan), ("cos", 0.0, 0.0, 1.0), ("tan", -0.0, 0.0, -0.0),
                ("atan", -0.0, 0.0, -0.0), ("atan", inf, 0.0, right), ("atan", -inf, 0.0, -right), ("atan", nan, 0.0, nan),
                ("asin", 1.0, 0.0, right), ("asin", -1.0, 0.0, -right), ("asin", 1.5, 0.0, nan), ("asin", -0.0, 0.0, -0.0),
                ("acos", 1.0, 0.0, 0.0), ("acos", -1.0, 0.0, math.pi), ("acos", 0.0, 0.0, right), ("acos", -1.5, 0.0, nan),
                ("cbrt", -27.0, 0.0, -3.0), ("cbrt", -0.0, 0.0, -0.0), ("cbrt", -inf, 0.0, -inf), ("hypot", 3.0, 4.0, 5.0),
                ("hypot", nan, -inf, inf), ("hypot", nan, 1.0, nan), ("hypot", 0.0, -0.0, 0.0), ("hypot", 1.7e308, 1.7e308, inf)]:
            self.assert_same(name, x, y, expected)
        ends = (-inf, -1.0, -0.0, 0.0, 1.0, inf, nan)
        for y, x in itertools.product(ends, ends):
            self.assert_same("atan2", y, x, math.atan2(y, x))

    def assert_same(self, name: str, x: float, y: float, expected: float) -> None:
        self.assertEqual(repr(self.call(name, [(x, y)])[0]), repr(expected), f"{name}({x}, {y})")


class Locale(unittest.TestCase):
    def test_a_german_locale_changes_no_number(self):
        program = Program(self.__class__, "Locale", """
import Locale.Raw;
import Library.Core.Data.JSON;
import Library.Core.Data.TOML;

void main() {
	string? german = setlocale(i32(LC_ALL()), "de_DE.UTF-8");
	Console.print(german != null);
	f64 value = 3.25;
	f32 small = 0.5;
	Console.print(f"{value} {small} {value * 1e200}");
	Console.print(JSON.stringify(JSONValue.Number(value)));
	Console.print(TOML.stringify({"value": TOMLValue.Float(value)}).trim());
	Console.print("3.25".parseF64() == value);
	Console.print(value);
	Console.print(small);
	f16 half = 0.1;
	Console.print(half);
	bf16 brain = 1.5;
	Console.print(brain);
}
""", '[[native.bindings]]\nmodule = "Locale.Raw"\nconventions = "posix"\nsdk-header = ["locale.h"]\n'
                          'symbols = ["setlocale", "LC_ALL"]\n[native.bindings.overrides.setlocale]\nresult = "text"\n')
        found, *lines = program.lines()
        if found == "false":
            self.skipTest("this machine has no German locale")
        self.assertEqual(lines, ["3.25 0.5 3.25e+200", "3.25", "value = 3.25", "true", "3.25", "0.5", "0.1", "1.5"])


if __name__ == "__main__":
    unittest.main()
