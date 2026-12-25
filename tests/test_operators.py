"""Operators on classes, derived comparisons, indexing, and Map/Vector/string operators.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case

NOTE = (
    "class Note {\n"
    "\tpublic i64 value;\n\n"
    "\tpublic Note(i64 value) {\n"
    "\t\tself.value = value;\n"
    "\t}\n\n"
    "\t~Note() {\n"
    "\t\tConsole.print(0 - self.value);\n"
    "\t}\n"
    "}\n\n"
)

GAIN = (
    "class Gain {\n"
    "\tpublic f64 db;\n\n"
    "\tpublic Gain(f64 db) {\n"
    "\t\tself.db = db;\n"
    "\t}\n\n"
    "\tpublic Gain operator +(Gain other) {\n"
    "\t\treturn Gain(self.db + other.db);\n"
    "\t}\n\n"
    "\tpublic Gain operator -(Gain other) {\n"
    "\t\treturn Gain(self.db - other.db);\n"
    "\t}\n\n"
    "\tpublic Gain operator -() {\n"
    "\t\treturn Gain(-self.db);\n"
    "\t}\n\n"
    "\tpublic Gain operator *(f64 scale) {\n"
    "\t\treturn Gain(self.db * scale);\n"
    "\t}\n\n"
    "\tpublic Gain operator /(f64 divisor) {\n"
    "\t\treturn Gain(self.db / divisor);\n"
    "\t}\n\n"
    "\tpublic Gain operator %(Gain wrap) {\n"
    "\t\tf64 v = self.db;\n"
    "\t\twhile (v >= wrap.db) {\n"
    "\t\t\tv -= wrap.db;\n"
    "\t\t}\n"
    "\t\treturn Gain(v);\n"
    "\t}\n\n"
    "\tpublic bool operator ==(Gain other) {\n"
    "\t\treturn self.db == other.db;\n"
    "\t}\n\n"
    "\tpublic bool operator <(Gain other) {\n"
    "\t\treturn self.db < other.db;\n"
    "\t}\n"
    "}\n\n"
)


class Operators(Case):
    def test_arithmetic_and_unary_operators_on_classes(self):
        self.prints(
            ["9.5", "3.5", "-6.5", "13", "3.25", "1.5", "8.5", "1.5"],
            "Gain a = Gain(6.5);",
            "Gain b = Gain(3.0);",
            "Console.print((a + b).db);",
            "Console.print((a - b).db);",
            "Console.print((-a).db);",
            "Console.print((a * 2).db);",
            "Console.print((a / 2.0).db);",
            "Console.print((a % Gain(2.5)).db);",
            "Gain total = Gain(5.0);",
            "total += Gain(3.5);",
            "Console.print(total.db);",
            "total %= Gain(3.5);",
            "Console.print(total.db);",
            before=GAIN)

    def test_equality_ordering_and_string_comparisons(self):
        before = (
            GAIN
            + "bool same<T : IEquatable>(T a, T b) {\n"
            "\treturn a == b && !(a != b);\n"
            "}\n\n"
            "bool differs<T : IEquatable>(T a, T b) {\n"
            "\treturn a != b;\n"
            "}\n\n"
            "T smaller<T : IComparable>(T a, T b) {\n"
            "\treturn a <= b ? a : b;\n"
            "}\n\n"
            "bool atLeast<T : IComparable>(T a, T b) {\n"
            "\treturn a >= b && !(a < b);\n"
            "}\n\n"
            "bool greaterThan<T : IComparable>(T a, T b) {\n"
            "\treturn a > b;\n"
            "}\n\n"
            "string? maybe(bool has) {\n"
            '\treturn has ? "active" : null;\n'
            "}\n\n"
        )
        self.prints(
            ["true", "false", "true", "true", "true", "false",
             "true", "false", "true", "true", "true", "false",
             "true", "false", "true", "true", "true", "false",
             "true", "true", "2", "alpha", "false"],
            "Gain x = Gain(2.0);",
            "Gain y = Gain(5.0);",
            "Console.print(x == Gain(2.0));",
            "Console.print(x == y);",
            "Console.print(x != y);",
            "Console.print(x < y);",
            "Console.print(y > x && x <= y && x <= Gain(2.0) && y >= x && x >= Gain(2.0));",
            "Console.print(y < x || x > y || y <= x || x >= y);",
            'string s = "active";',
            'string t = f"act{"ive"}";',
            'Console.print(s == "active" && s == t);',
            'Console.print(s != t);',
            'Console.print("alpha" < "beta" && "a" < "aa");',
            'Console.print("beta" > "alpha" && "alpha" <= "alpha" && "beta" >= "alpha");',
            'Console.print(maybe(true) == "active" && maybe(false) != "active");',
            'Console.print(maybe(false) == "active");',
            "Console.print(same(x, Gain(2.0)) && same(s, t) && same(i64(4), i64(4)) && same(true, true));",
            "Console.print(differs(i64(1), i64(1)));",
            "Console.print(differs(x, y) && differs(true, false));",
            "Console.print(atLeast(y, x) && atLeast(y, Gain(5.0)));",
            "Console.print(greaterThan(y, x) && greaterThan(i64(9), i64(3)));",
            "Console.print(greaterThan(x, y));",
            "Gain? maybeGain = x;",
            "Console.print(maybeGain == Gain(2.0));",
            "Gain? noGain = null;",
            "Console.print(noGain != Gain(2.0));",
            "Console.print(smaller(Gain(5.0), Gain(2.0)).db);",
            'Console.print(smaller("beta", "alpha"));',
            "f64 nan = 0.0 / 0.0;",
            "Console.print(atLeast(nan, 1.0));",
            before=before, corpus="Gallery")

    def test_indexing_on_vector_map_and_custom_classes(self):
        before = (
            NOTE
            + "class Tag implements IHashable {\n"
            "\tpublic i64 id;\n\n"
            "\tpublic Tag(i64 id) {\n"
            "\t\tself.id = id;\n"
            "\t}\n\n"
            "\tpublic bool operator ==(Tag other) {\n"
            "\t\treturn self.id == other.id;\n"
            "\t}\n\n"
            "\tpublic u64 hashCode() { return u64(self.id); }\n"
            "}\n\n"
            "i64 readNote(Note n) {\n"
            "\treturn n.value;\n"
            "}\n\n"
        )
        self.prints(
            ["10", "25", "26", "3", "7", "false", "2", "99", "2", "10", "20", "-30", "40", "-40", "-10", "-20"],
            "Vector<i64> nums = [10, 20, 30];",
            "Console.print(nums[0]);",
            "i64 idx = 1;",
            "nums[idx] += 5;",
            "Console.print(nums[1]);",
            "nums[1]++;",
            "Console.print(nums[1]);",
            'Map<string, i64> plays = {"kick": 3, "snare": 5};',
            'Console.print(plays["kick"] || 0);',
            'plays["snare"] = 7;',
            'Console.print(plays["snare"] || 0);',
            'Console.print(plays["hihat"] != null);',
            "Console.print(plays.length);",
            "Map<Tag, i64> tagged = {Tag(1): 50};",
            "tagged[Tag(1)] = 99;",
            "tagged[Tag(2)] = 88;",
            "Console.print(tagged[Tag(1)] || 0);",
            "Console.print(tagged.length);",
            "Vector<Note> items = [Note(10), Note(20)];",
            "Console.print(readNote(items[0]));",
            "Console.print(items[1].value);",
            "Map<string, Note> notes = {\"a\": Note(30)};",
            'notes["a"] = Note(40);',
            'Note? got = notes["a"];',
            "if (got != null) {",
            "\tConsole.print(readNote(got));",
            "}",
            before=before, corpus="Gallery")

    def test_compound_assignment_finds_its_place_once(self):
        """The object and the index are found once and first, whatever the program calls for them."""
        before = """
        class Shelf {
            public i64 calls = 0;
            public Vector<i64> list = [0, 0, 5];
            public Shelf() {}
            public i64 pick() { self.calls += 1; return self.calls; }
            public Vector<i64> all() { self.calls += 1; return self.list; }
            public i64 replace() { self.list = [7, 7, 7]; return 0; }
        }
        """
        self.prints(["11 8", "1 5 9 3", "1 7"],
                    "Vector<Vector<i64>> grid = [[1, 2], [3, 4]];",
                    "grid[0][0] += 10;",
                    "grid[1][grid[0][1] - 1] *= 2;",
                    'Console.print(f"{grid[0][0]} {grid[1][1]}");',
                    "Shelf shelf = Shelf();",
                    "shelf.list[shelf.pick()] += 1;",
                    "shelf.all()[shelf.pick() - 1] += 4;",
                    'Console.print(f"{shelf.list[1]} {shelf.list[2] - 4} {shelf.list[2]} {shelf.calls}");',
                    "Vector<i64> before = shelf.list;",
                    "before[0] = 0;",
                    "shelf.list[shelf.replace()]++;",
                    'Console.print(f"{before[0]} {shelf.list[0]}");', before=before, corpus="Gallery")

    def test_virtual_override_abstract_and_interface_operators(self):
        before = (
            "interface IScalable {\n"
            "\ti64 operator *(i64 factor);\n"
            "\ti64 operator [](i64 index);\n"
            "\tvoid operator []=(i64 index, i64 value);\n"
            "}\n\n"
            "abstract class Metric {\n"
            "\tpublic abstract i64 operator -();\n"
            "\tpublic i64 operator -(Metric other) {\n"
            "\t\treturn (-other) - (-self);\n"
            "\t}\n"
            "}\n\n"
            "class Meter extends Metric implements IScalable {\n"
            "\tpublic i64 level;\n\n"
            "\tpublic Meter(i64 level) {\n"
            "\t\tself.level = level;\n"
            "\t}\n\n"
            "\tpublic override i64 operator -() {\n"
            "\t\treturn 0 - self.level;\n"
            "\t}\n\n"
            "\tpublic i64 operator *(i64 factor) {\n"
            "\t\treturn self.level * factor;\n"
            "\t}\n\n"
            "\tpublic i64 operator [](i64 index) {\n"
            "\t\treturn self.level + index;\n"
            "\t}\n\n"
            "\tpublic void operator []=(i64 index, i64 value) {\n"
            "\t\tself.level = value - index;\n"
            "\t}\n"
            "}\n\n"
            "class BoostMeter extends Meter {\n"
            "\tpublic BoostMeter(i64 level) {\n"
            "\t\tsuper(level);\n"
            "\t}\n\n"
            "\tpublic override i64 operator -(Metric other) {\n"
            "\t\treturn ((-other) - (-self)) * 10;\n"
            "\t}\n"
            "}\n\n"
            "class ReadBase {\n"
            "\tpublic i64 x = 0;\n"
            "\tpublic i64 operator [](i64 index) {\n"
            "\t\treturn self.x + index;\n"
            "\t}\n"
            "}\n\n"
            "class WriteChild extends ReadBase {\n"
            "\tpublic void operator []=(i64 index, i64 value) {\n"
            "\t\tself.x = value - index;\n"
            "\t}\n"
            "}\n\n"
            "class Key<T : IEquatable> implements IHashable {\n"
            "\tpublic T item;\n"
            "\tpublic Key(T item) { self.item = item; }\n"
            "\tpublic bool operator ==(Key<T> other) {\n"
            "\t\treturn self.item == other.item;\n"
            "\t}\n"
            "\tpublic u64 hashCode() { return 1; }\n"
            "}\n\n"
        )
        self.prints(
            ["-4", "6", "-5", "30", "12", "7", "20", "10", "9", "true", "99", "16", "21"],
            "Metric m = Meter(4);",
            "Metric n = Meter(10);",
            "Console.print(-m);",
            "Console.print(n - m);",
            "Metric bm = BoostMeter(5);",
            "Metric bm2 = BoostMeter(8);",
            "Console.print(-bm);",
            "Console.print(bm2 - bm);",
            "IScalable s = Meter(4);",
            "Console.print(s * 3);",
            "Console.print(s[3]);",
            "s[5] = 25;",
            "Console.print(s[0]);",
            "WriteChild wc = WriteChild();",
            "wc[1] = 10;",
            "Console.print(wc[1]);",
            "Console.print(wc.x);",
            "Console.print(Key<i64>(1) != Key<i64>(2));",
            "Map<Key<i64>, i64> km = {Key<i64>(7): 99};",
            "Console.print(km[Key<i64>(7)] || 0);",
            "Vector<i64>? maybeVec = [15, 20];",
            "if (maybeVec != null) {",
            "\tmaybeVec[0] += 1;",
            "\ti32 idx = 1;",
            "\tmaybeVec[idx]++;",
            "\tConsole.print(maybeVec[0]);",
            "\tConsole.print(maybeVec[1]);",
            "}",
            before=before, corpus="Gallery")

    def test_an_inline_index_operator_through_an_interface(self):
        self.prints(["4", "7", "11"], "IRow row = Row();", "Console.print(row[3]);",
                    "row[3] = 9;", "Console.print(row[1]);", "row[2] += 5;", "Console.print(row[0]);", before="""
interface IRow {
    i64 operator [](i64 index);
    void operator []=(i64 index, i64 value);
}
class Row implements IRow {
    i64 offset = 1;
    @inline public i64 operator [](i64 index) { return index + self.offset; }
    @inline public void operator []=(i64 index, i64 value) { self.offset = value - index; }
}
""")

    def test_symmetric_optional_reference_identity(self):
        before = (
            "interface INode { i64 id(); }\n"
            "class Node implements INode {\n"
            "\tpublic i64 n;\n"
            "\tpublic Node(i64 n) { self.n = n; }\n"
            "\tpublic i64 id() { return self.n; }\n"
            "}\n\n"
            "class Counter {\n"
            "\tpublic i64 calls = 0;\n"
            "\tpublic Node item;\n"
            "\tpublic Counter(Node item) { self.item = item; }\n"
            "\tpublic Node? nextOpt(bool present) {\n"
            "\t\tself.calls += 1;\n"
            "\t\treturn present ? self.item : null;\n"
            "\t}\n"
            "}\n\n"
            "@realtime @noThrow bool checkRtIdentity(Node a, Node b, Node? optA, Node? optB, Node? none) {\n"
            "\treturn (a === optA) && !(a === optB) && !(a === none)\n"
            "\t\t&& !(a !== optA) && (a !== optB) && (a !== none)\n"
            "\t\t&& (optA === optA) && !(optA === optB) && (optA !== optB)\n"
            "\t\t&& !(optA === none) && !(none === optA) && (optA !== none)\n"
            "\t\t&& (none === none) && !(none !== none);\n"
            "}\n\n"
        )
        self.prints(
            ["true", "false", "false", "false", "true", "true",
             "true", "false", "true", "false", "true", "false",
             "true", "true", "true", "true", "4", "true"],
            "Node a = Node(1);",
            "Node b = Node(1);",
            "Node? optA = a;",
            "Node? optB = b;",
            "Node? none1 = null;",
            "Node? none2 = null;",
            "INode? ifaceOpt = a;",
            "Console.print(a === optA);",
            "Console.print(a === optB);",
            "Console.print(a === none1);",
            "Console.print(a !== optA);",
            "Console.print(a !== optB);",
            "Console.print(a !== none1);",
            "Console.print(optA === optA);",
            "Console.print(optA === optB);",
            "Console.print(optA !== optB);",
            "Console.print(optA === none1);",
            "Console.print(none1 === none2);",
            "Console.print(none1 !== none2);",
            "Console.print(a === ifaceOpt && ifaceOpt === optA && !(b === ifaceOpt));",
            "Console.print(optA !== none1 && none1 !== optA);",
            "Console.print(checkRtIdentity(a, b, optA, optB, none1));",
            "Counter ctr = Counter(a);",
            "bool once1 = ctr.nextOpt(true) === ctr.nextOpt(true);",
            "bool once2 = a === ctr.nextOpt(true) && !(ctr.nextOpt(false) === a);",
            "Console.print(once1 && once2);",
            "Console.print(ctr.calls);",
            "INode? ifaceNone = null;",
            "Console.print(none1 === ifaceNone && !(none1 !== ifaceNone));",
            before=before, corpus="Hello")

    def test_operator_misuses_report_real_names(self):
        box = "class Box {\n\tpublic i64 v;\n\tpublic Box(i64 v) {\n\t\tself.v = v;\n\t}\n}\n\n"
        secret = (
            "class Secret {\n"
            "\tpublic i64 v;\n"
            "\tpublic Secret(i64 v) {\n"
            "\t\tself.v = v;\n"
            "\t}\n"
            "\tprivate bool operator ==(Secret other) {\n"
            "\t\treturn self.v == other.v;\n"
            "\t}\n"
            "}\n\n"
        )
        readonly = (
            "class ReadOnly {\n"
            "\tpublic i64 operator [](i64 index) {\n"
            "\t\treturn index;\n"
            "\t}\n"
            "}\n\n"
        )
        for expected, before, line, corpus in (
                ("Program.btrc:1:5: error E0101: 'operator +' is for a member of a type",
                 "i64 operator +(i64 a) {\n\treturn a;\n}\n\n", "Console.print(true);", "Hello"),
                ("Program.btrc:2:13: error E0103: 'operator +' takes 1 parameter, not 2",
                 "class A {\n\tpublic i64 operator +(i64 a, i64 b) {\n\t\treturn a + b;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:13: error E0103: 'operator -' takes 0 or 1 parameters, not 2",
                 "class A {\n\tpublic i64 operator -(i64 a, i64 b) {\n\t\treturn a - b;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:13: error E0103: 'operator ==' must give bool, found i64",
                 "class A {\n\tpublic i64 operator ==(A other) {\n\t\treturn 1;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:13: error E0103: 'operator []=' must give void, found i64",
                 "class A {\n\tpublic i64 operator []=(i64 i, i64 v) {\n\t\treturn v;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:12:26: error E0115: 'operator ==' is private to 'Secret'",
                 secret, "Console.print(Secret(1) == Secret(1));", "Hello"),
                ("Program.btrc:9:23: error E0106: no '+' takes (Box, Box)",
                 box, "Console.print(Box(1) + Box(2));", "Hello"),
                ("Program.btrc:9:23: error E0106: no '==' takes (Box, Box)",
                 box, "Console.print(Box(1) == Box(2));", "Hello"),
                ("Program.btrc:9:23: error E0106: no '!=' takes (Box, Box)",
                 box, "Console.print(Box(1) != Box(2));", "Hello"),
                ("Program.btrc:9:23: error E0106: no '%' takes (Box, Box)",
                 box, "Console.print(Box(1) % Box(2));", "Hello"),
                ("Program.btrc:9:22: error E0106: no '[' takes (Box, a number)",
                 box, "Console.print(Box(1)[0]);", "Hello"),
                ("Program.btrc:8:16: error E0108: '[' can't be assigned",
                 readonly, "ReadOnly()[0] = 5;", "Hello"),
                ("Program.btrc:9:2: error E0102: 'Map<Box, i64>' is no type: it takes an IKey, not Box: 'Box' has no '=='",
                 box, "Map<Box, i64> m = Map<Box, i64>(4);", "Gallery"),
                ("Program.btrc:5:13: error E0111: 'A.operator +' is already declared in Hello.Program",
                 "class A {\n\tpublic i64 operator +(i64 a) {\n\t\treturn a;\n\t}\n"
                 "\tpublic i64 operator +(i64 b) {\n\t\treturn b;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:4:7: error E0130: 'A' needs code for 'operator ==' of 'IEq'",
                 "interface IEq {\n\tbool operator ==(IEq other);\n}\nclass A implements IEq {\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:6:2: error E0108: '+=' needs an expression that can be assigned to",
                 "i64 pick() {\n\treturn 0;\n}\n\n",
                 "pick() += 1;", "Hello"),
                ("Program.btrc:2:20: error E0101: 'operator +' is for an object member of a type",
                 "class A {\n\tpublic static i64 operator +(i64 a) {\n\t\treturn a;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:11: error E0103: 'operator +' can't have type parameters of its own",
                 "class A {\n\tpublic T operator +<T>(T a) {\n\t\treturn a;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:11: error E0106: no '==' takes (T, T)",
                 "bool eq<T : IComparable>(T a, T b) {\n\treturn a == b;\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:47:17: error E0119: this may have no value: check it with `!= null` first",
                 GAIN, "Gain? a = null;\n\tConsole.print((a + Gain(2.0)).db);", "Hello"),
                ("Program.btrc:48:21: error E0119: this may have no value: check it with `!= null` first",
                 GAIN, "Gain a = Gain(1.0);\n\tGain? b = null;\n\tConsole.print((a + b).db);", "Hello"),
                ("Program.btrc:4:19: error E0119: this may have no value: check it with `!= null` first",
                 "", "Vector<i64> xs = [1, 2];\n\ti64? idx = null;\n\tConsole.print(xs[idx]);", "Gallery"),
                ("Program.btrc:4:10: error E0119: this may have no value: check it with `!= null` first",
                 "", "Vector<i64> xs = [1, 2];\n\ti64? v = null;\n\txs[0] = v;", "Gallery")):
            with self.subTest(expected):
                self.reports(expected, line, before=before, corpus=corpus)


if __name__ == "__main__":
    unittest.main()
