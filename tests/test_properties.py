"""Properties on classes and interfaces: computed, auto-properties, inheritance and optional reads.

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


class Properties(Case):
    def test_computed_and_auto_properties_with_refcounting_and_optional_reads(self):
        before = (
            NOTE
            + "class Track {\n"
            "\tprivate i64 raw = 0;\n"
            "\tprivate i64 hidden { get; set; } = 7;\n"
            "\tpublic i64 plays { get; set; } = 0;\n"
            "\tpublic i64 locked { get; private set; }\n"
            "\tpublic Note item { get; set; }\n"
            "\tpublic Note? extra { get; set; } = null;\n\n"
            "\tpublic Track(i64 locked, Note item) {\n"
            "\t\tself.locked = locked;\n"
            "\t\tself.item = item;\n"
            "\t}\n\n"
            "\tpublic i64 doubled { get => self.plays * 2; }\n\n"
            "\tpublic i64 level {\n"
            "\t\tget { return self.raw; }\n"
            "\t\tset {\n"
            "\t\t\tif (value < 0) {\n"
            "\t\t\t\tself.raw = 0;\n"
            "\t\t\t\treturn;\n"
            "\t\t\t}\n"
            "\t\t\tself.raw = value;\n"
            "\t\t}\n"
            "\t}\n\n"
            "\tpublic i64 clamped {\n"
            "\t\tget => self.raw + 1;\n"
            "\t\tset { self.raw = value; }\n"
            "\t}\n\n"
            "\tpublic i64 guarded {\n"
            "\t\tget { return self.raw * 3; }\n"
            "\t\tprivate set { self.raw = value; }\n"
            "\t}\n\n"
            "\tpublic i64 arrowGuarded {\n"
            "\t\tget => self.raw + 100;\n"
            "\t\tprivate set { self.raw = value; }\n"
            "\t}\n\n"
            "\tpublic string summary { get => f\"p={self.plays}\"; }\n\n"
            "\tpublic void bump() {\n"
            "\t\tself.locked += 1;\n"
            "\t\tself.hidden += 3;\n"
            "\t\tself.guarded = 2;\n"
            "\t\tself.arrowGuarded = 4;\n"
            "\t}\n\n"
            "\tpublic i64 secretTotal() {\n"
            "\t\treturn self.hidden;\n"
            "\t}\n"
            "}\n\n"
            "class Holder<T> {\n"
            "\tpublic T item { get; set; }\n"
            "\tpublic T copy { get => self.item; }\n\n"
            "\tpublic Holder(T item) {\n"
            "\t\tself.item = item;\n"
            "\t}\n"
            "}\n\n"
            "Track? maybeTrack(bool ok, Track t) {\n"
            "\treturn ok ? t : null;\n"
            "}\n\n"
        )
        self.prints(
            ["0", "4", "8", "10", "11", "10", "0", "6", "7", "p=4", "10", "-10", "20",
             "4", "-1", "false", "18", "106", "6", "99", "30", "1", "2", "-30", "-20"],
            "Track t = Track(10, Note(10));",
            "Console.print(t.plays);",
            "t.plays = 3;",
            "t.plays++;",
            "Console.print(t.plays);",
            "Console.print(t.doubled);",
            "Console.print(t.locked);",
            "t.bump();",
            "Console.print(t.locked);",
            "Console.print(t.secretTotal());",
            "t.level = -5;",
            "Console.print(t.level);",
            "t.clamped = 6;",
            "Console.print(t.level);",
            "Console.print(t.clamped);",
            "Console.print(t.summary);",
            "Console.print(t.item.value);",
            "t.item = t.item;",
            "t.item = Note(20);",
            "Console.print(t.item.value);",
            "Track? present = maybeTrack(true, t);",
            "Track? missing = maybeTrack(false, t);",
            "Console.print(present.plays || -1);",
            "Console.print(missing.plays || -1);",
            "Console.print(present.extra != null);",
            "Console.print(t.guarded);",
            "Console.print(t.arrowGuarded);",
            "if (present != null) {",
            "\tpresent.plays += 2;",
            "\tConsole.print(present.plays);",
            "}",
            "Holder<i64> hi = Holder<i64>(99);",
            "Console.print(hi.copy);",
            "Holder<Note> hn = Holder<Note>(Note(30));",
            "Console.print(hn.copy.value);",
            "i64 get = 1;",
            "i64 set = 2;",
            "Console.print(get);",
            "Console.print(set);",
            before=before, corpus="Gallery")

    def test_override_abstract_and_interface_properties(self):
        before = (
            "interface INamed {\n"
            "\ti64 score { get; set; }\n"
            "\ti64 doubled { get; }\n"
            "}\n\n"
            "interface IBox<T> {\n"
            "\tT item { get; set; }\n"
            "}\n\n"
            "class GenericBox<T> implements IBox<T> {\n"
            "\tpublic T item { get; set; }\n"
            "\tpublic GenericBox(T item) { self.item = item; }\n"
            "}\n\n"
            "abstract class Base {\n"
            "\tpublic abstract i64 weight { get; }\n"
            "\tpublic abstract i64 meter { get; set; }\n"
            "\tpublic abstract i64 initProp { get; set; }\n"
            "\tpublic i64 bonus { get => 10; }\n"
            "\tpublic i64 guarded { get; private set; } = 3;\n"
            "}\n\n"
            "class Child extends Base implements INamed {\n"
            "\tprivate i64 w;\n"
            "\tpublic i64 score { get; set; } = 0;\n"
            "\tpublic override i64 meter { get; set; } = 5;\n"
            "\tpublic override i64 initProp { get; set; }\n\n"
            "\tpublic Child(i64 w) {\n"
            "\t\tself.w = w;\n"
            "\t\tself.initProp = w * 10;\n"
            "\t}\n\n"
            "\tpublic override i64 weight { get => self.w; }\n"
            "\tpublic override i64 bonus { get => 25; }\n"
            "\tpublic override i64 guarded { get => 30; }\n"
            "\tpublic i64 doubled { get => self.score * 2; }\n"
            "}\n\n"
            "class GrandChild extends Child {\n"
            "\tpublic GrandChild(i64 w) {\n"
            "\t\tsuper(w);\n"
            "\t}\n\n"
            "\tpublic override i64 meter {\n"
            "\t\tget => self.weight + 100;\n"
            "\t\tset { self.score = value; }\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(
            ["7", "5", "12", "70", "25", "30", "9", "18", "103", "42", "71", "55", "88"],
            "Base b = Child(7);",
            "Console.print(b.weight);",
            "Console.print(b.meter);",
            "b.meter += 7;",
            "Console.print(b.meter);",
            "Console.print(b.initProp);",
            "Console.print(b.bonus);",
            "Console.print(b.guarded);",
            "INamed n = Child(1);",
            "n.score = 9;",
            "Console.print(n.score);",
            "Console.print(n.doubled);",
            "GrandChild g = GrandChild(3);",
            "Base bg = g;",
            "Console.print(bg.meter);",
            "bg.meter = 42;",
            "Console.print(g.score);",
            "Child ch = Child(7);",
            "ch.initProp += 1;",
            "Console.print(ch.initProp);",
            "IBox<i64> ib = GenericBox<i64>(55);",
            "Console.print(ib.item);",
            "ib.item = 88;",
            "Console.print(ib.item);",
            before=before)

    def test_a_constructor_sets_the_property_of_its_own_class(self):
        # The object isn't one of the class before its last field is set, so a call of the setter would run the parent's.
        self.prints(
            ["70", "3 4", "3 yes", "7"],
            "Base base = Child(7);",
            "Console.print(base.size);",
            "Wide wide = Wide(3);",
            'Console.print(f"{wide.before} {wide.size}");',
            "Console.print(Named<string>(3, \"yes\").text);",
            "Plain last = Named<string>(5, \"no\");",
            "last.size += 2;",
            "Console.print(last.size);",
            before="abstract class Base {\n\tpublic abstract i64 size { get; set; }\n}\n\n"
                   "class Child extends Base {\n\tpublic override i64 size { get; set; }\n"
                   "\tpublic Child(i64 w) { self.size = w * 10; }\n}\n\n"
                   "class Plain {\n\tpublic i64 size { get; set; }\n\tpublic Plain(i64 w) { self.size = w; }\n}\n\n"
                   "class Wide extends Plain {\n\tpublic const i64 before;\n\tpublic override i64 size { get; set; }\n"
                   "\tpublic Wide(i64 w) {\n\t\tsuper(w);\n\t\tself.before = w;\n\t\tself.size = w + 1;\n\t}\n}\n\n"
                   "class Named<T> extends Plain {\n\tpublic T name { get; private set; }\n"
                   "\tpublic override i64 size { get; set; }\n\tpublic string text { get => f\"{self.size} {self.name}\"; }\n"
                   "\tpublic Named(i64 w, T name) {\n\t\tsuper(0);\n\t\tself.size = w;\n\t\tself.name = name;\n\t}\n}\n\n",
            corpus="Gallery")

    def test_editing_property_access_and_initializer_rebuilds_cleanly(self):
        workspace = self.workspace("Hello")
        mod = "public class Counter {\n\tpublic i64 n { get; private set; } = 1;\n}\n"
        workspace.write("Mod.btrc", mod)
        workspace.main("Counter c = Counter();", "Console.print(c.n);", before="import Hello.Mod;\n\n")
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])
        self.assertEqual(workspace.output(first), ["1"])

        workspace.write("Mod.btrc", mod.replace("= 1", "= 9"))
        second = workspace.build()
        self.assertEqual(second.diagnostics, [])
        self.assertEqual(workspace.output(second), ["9"])

        workspace.write("Mod.btrc", mod.replace("private set", "set").replace("= 1", "= 9"))
        workspace.main("Counter c = Counter();", "c.n = 42;", "Console.print(c.n);", before="import Hello.Mod;\n\n")
        third = workspace.build()
        self.assertEqual(third.diagnostics, [])
        self.assertEqual(workspace.output(third), ["42"])

    def test_a_property_without_code_is_inline_unless_the_program_replaces_one_of_that_name(self):
        workspace, more = self.workspace("Hello"), "import Hello.Mod;\n\n"
        workspace.write("Mod.btrc", "public class Counter {\n\t@realtime public i64 n { get; private set; } = 1;\n"
                                    "\tpublic i64 last { get; set; } = 5;\n\tpublic void step() { self.n += 1; }\n}\n")
        lines = ("Counter c = Counter();", "c.step();", "c.last += 1;", "Console.print(c.n * 10 + c.last);")
        workspace.main(*lines, before=more)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["26"])
        setter = "static inline void Hello__Mod__Counter__last__0n1__direct__("
        for each in ("c->Counter__n__backing__", "c->Counter__last__backing__", setter):  # reading one calls nothing
            self.assertIn(each, workspace.c("Hello.Program"))

        more += "class Fast extends Counter {\n\t@realtime public override i64 n { get => 7; }\n}\n\n"
        workspace.main("Counter c = Fast();", *lines[1:], before=more)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["76"])
        self.assertNotIn("c->Counter__n__backing__", workspace.c("Hello.Program"))
        self.assertNotIn("static inline int64_t Hello__Mod__Counter__n__direct__(", workspace.c("Hello.Program"))
        for each in ("c->Counter__last__backing__", setter):
            self.assertIn(each, workspace.c("Hello.Program"))

    def test_compound_assignment_reads_the_object_of_a_property_once(self):
        before = ("class Inner {\n\tpublic i64 v { get; set; } = 0;\n\tpublic i64 plain = 0;\n}\n\n"
                  "class Outer {\n\tInner inner = Inner();\n\tpublic i64 reads = 0;\n"
                  "\tpublic Inner box { get { self.reads += 1; return self.inner; } }\n}\n\n")
        self.prints(["5 2 5"], "Outer o = Outer();", "o.box.v += 1;", "o.box.v *= 5;", "o.box.plain++;", "o.box.plain += 1;",
                    "Inner inner = o.box;", 'Console.print(f"{inner.v} {inner.plain} {o.reads}");', before=before, corpus="Gallery")

    def test_the_range_of_a_property_is_that_of_what_it_gives(self):
        size = ("class Size {\n\ti64 kept = 2;\n\t@range(min = 1) public i64 width {\n"
                "\t\tget { return self.kept > 0 ? self.kept : 1; }\n\t\tset { self.kept = value; }\n\t}\n}\n\n"
                "i64 below(@range(min = 1) i64 value) { return value - 1; }\n\n")
        self.prints(["1", "0"], "Size size = Size();", "Console.print(below(size.width));", "size.width = -4;",
                    "Console.print(below(size.width));", before=size)

    def test_a_public_field_answers_for_a_property_of_an_interface(self):
        interfaces = ("public interface INamed { i64 name { get; } }\n"
                      "public interface ICounted { i64 count { get; set; } i64 name { get; } }\n"
                      "public interface ISized { @range(min = 0) i64 length { get; } }\n"
                      "public interface IBoxed<T> { T item { get; } }\n")
        types = '''import Hello.Mod;

class Thing implements INamed { public const i64 name; public Thing(i64 name) { self.name = name; } }
class Both implements ICounted, ISized {
	public i64 count = 0;
	public i64 name = 7;
	@range(min = 0) public const i64 length;

	public Both(@range(min = 0) i64 length) { self.length = length; }
}
class Sub extends Thing { public Sub() { super(8); } }
struct Spot implements INamed, IBoxed<i64> { public const i64 name; public const i64 item; }
class Box<T> implements IBoxed<T> { public const T item; public Box(T item) { self.item = item; } }

i64 named(INamed one) { return one.name; }
i64 add(ICounted one) { one.count += 2; one.count = one.count * 3; return one.count; }
i64 sized(ISized one) { return one.length; }
T boxed<T>(IBoxed<T> one) { return one.item; }

'''
        self.prints(["1", "8", "8", "9", "9", "4", "7", "6", "2", "3", "5"], "Both both = Both(4);", "both.count = 1;",
                    "Console.print(named(Thing(1)));", "Console.print(named(Sub()));", "Console.print(Sub().name);",
                    "Console.print(add(both));", "Console.print(both.count);", "Console.print(sized(both));",
                    "ICounted counted = both;", "Console.print(counted.name);", "both.name = 6;",
                    "Console.print(counted.name);", "Spot spot = Spot(2, 3);", "Console.print(named(spot));",
                    "Console.print(boxed<i64>(spot));", "Console.print(boxed<i64>(Box<i64>(5)));", before=types,
                    Mod=interfaces)
        needs = "error E0130: 'A' needs code for 'x' of 'IX'"
        for access, members, expected in (
                ("get;", "public const bool x = true;", "error E0131: 'x' of 'A' must match 'x' of 'IX': the same "
                                                        "parameters, the same result and the same access"),
                ("get;", "i64 x = 1;", needs), ("get;", "private i64 x = 1;", needs),
                ("get; set;", "public const i64 x = 1;", needs)):
            with self.subTest(members):
                self.reports(f"Program.btrc:2:7: {expected}", "Console.print(true);", corpus="Hello",
                             before=f"interface IX {{ i64 x {{ {access} }} }}\n"
                                    f"class A implements IX {{ {members} }}\n\n")
        self.reports("Program.btrc:2:8: " + needs, "Console.print(true);", corpus="Hello",
                     before="interface IX { i64 x { get; set; } }\nstruct A implements IX { public i64 x = 1; }\n\n")

    def test_a_public_field_keeps_the_restrictions_of_a_property_of_an_interface(self):
        types = ("interface IPlayer {\n\t@dsp i64 rate { get; }\n\t@send i64 name { get; }\n"
                 "\t@realtime i64 place { get; set; }\n}\n"
                 "class Player implements IPlayer {\n"
                 "\tpublic const i64 rate = 48;\n\tpublic const i64 name = 7;\n\tpublic i64 place = 3;\n"
                 "\n\tpublic Player() {}\n}\n"
                 "@realtime void move(IPlayer player) { player.place = player.place + 1; }\n"
                 "@dsp i64 rate(IPlayer player) { return player.rate; }\n\n")
        self.prints(["48", "4", "7"], "IPlayer player = Player();", "move(player);", "Console.print(rate(player));",
                    "Console.print(player.place);", "Console.print(player.name);", before=types)
        self.reports("Program.btrc:2:7: error E0137: 'x' must be '@send', as in 'IX'", "Console.print(true);",
                     corpus="Hello", before="interface IX { @send i64 x { get; } }\n"
                                            "class A implements IX { public i64 x = 1; }\n\n")

    def test_property_misuses_report_real_names(self):
        track = (
            "class Track {\n"
            "\tprivate i64 secret { get; set; } = 1;\n"
            "\tpublic i64 plays { get; private set; } = 0;\n"
            "\tpublic i64 fixed { get => 10; }\n"
            "}\n\n"
        )
        for expected, before, line, corpus in (
                ("Program.btrc:8:24: error E0115: 'secret' is private to 'Track'",
                 track, "Console.print(Track().secret);", "Hello"),
                ("Program.btrc:8:16: error E0115: 'plays' is private to 'Track'",
                 track, "Track().plays = 5;", "Hello"),
                ("Program.btrc:8:24: error E0101: 'plays' is a property of 'Track', not a function",
                 track, "Console.print(Track().plays());", "Hello"),
                ("Program.btrc:8:16: error E0108: 'fixed' has no setter, so it can't be assigned",
                 track, "Track().fixed = 5;", "Hello"),
                ("Program.btrc:3:19: error E0101: 'length' is a property of 'Vector', not a function",
                 "", "Vector<i64> xs = [1, 2];\n\tConsole.print(xs.length());", "Gallery"),
                ("Program.btrc:3:9: error E0116: the constructor must set 'plays'",
                 "class A {\n\tpublic i64 plays { get; set; }\n\tpublic A() {}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:5:17: error E0116: 'self' can't be used until the constructor sets 'plays'",
                 "class A {\n\tpublic i64 plays { get; set; }\n\tpublic i64 x = 0;\n"
                 "\tpublic A() {\n\t\tConsole.print(self.x);\n\t\tself.plays = 1;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:14: error E0103: 'bad' can't be void, which has no values",
                 "class A {\n\tpublic void bad { get; set; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:13: error E0109: 'bad' returns i64, but it can reach its end without returning",
                 "class A {\n\tpublic i64 bad { get { if (true) { return 1; } } }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:43: error E0103: 'return' can't have a value here: this function returns nothing",
                 "class A {\n\tpublic i64 bad { get { return 1; } set { return 1; } }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:5:22: error E0128: 'x' must match 'x' of 'A': the same type and the same access",
                 "class A {\n\tpublic i64 x { get => 1; }\n}\n"
                 "class B extends A {\n\tpublic override i64 x { get { return 1; } set {} }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:4:7: error E0130: 'A' needs code for 'x' of 'IX'",
                 "interface IX {\n\ti64 x { get; set; }\n}\n"
                 "class A implements IX {\n\tpublic i64 x { get => 1; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:3:13: error E0111: 'A.x' is already declared in Hello.Program",
                 "class A {\n\tpublic i64 x { get; set; } = 0;\n\tpublic i64 x() { return 1; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:5:13: error E0127: 'x' is already a member of 'A'",
                 "class A {\n\tpublic i64 x { get; set; } = 0;\n}\n"
                 "class B extends A {\n\tpublic i64 x() { return 1; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:5:13: error E0127: 'x' is already a member of 'A': a member that replaces it says 'override'",
                 "class A {\n\tpublic i64 x { get; set; } = 0;\n}\n"
                 "class B extends A {\n\tpublic i64 x { get; set; } = 1;\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:5:22: error E0128: 'x' must match 'x' of 'A': the same type and the same access",
                 "class A {\n\tpublic i64 x { get; set; } = 0;\n}\n"
                 "class B extends A {\n\tpublic override i64 x { get => 1; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:7:3: error E0116: 'self' can't be used until the constructor sets 'own'",
                 "class A {\n\tpublic i64 other { get; set; } = 0;\n}\n"
                 "class B extends A {\n\tpublic i64 own { get; set; }\n"
                 "\tpublic B() {\n\t\tself.other = 1;\n\t\tself.own = 2;\n\t}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:7:14: error E0119: this may have no value: check it with `!= null` first",
                 "class A {\n\tpublic i64 plays { get; set; } = 0;\n}\n\n",
                 "i64? v = null;\n\tA().plays = v;", "Hello"),
                ("Program.btrc:10:10: error E0108: 'v' has no setter, so it can't be assigned, in the body of '+='",
                 "class Inner {\n\tpublic i64 v { get => 1; }\n}\n"
                 "class Outer {\n\tpublic Inner box { get => Inner(); }\n}\n\n",
                 "Outer o = Outer();\n\to.box.v += 1;", "Hello"),
                ("Program.btrc:2:14: error E0109: 'bad' returns i64?, but it can reach its end without returning",
                 "class A {\n\tpublic i64? bad { get { if (true) { return 1; } } }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:3:13: error E0111: 'A.x' is already declared in Hello.Program",
                 "class A {\n\tpublic i64 x = 0;\n\tpublic i64 x() { return 1; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:13: error E0111: 'A.x' is already declared in Hello.Program",
                 "class A {\n\tpublic i64 x() { return 1; }\n\tpublic i64 x = 0;\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:3:13: error E0111: 'A.x' is already declared in Hello.Program",
                 "class A {\n\tpublic i64 x = 0;\n\tpublic i64 x { get; set; } = 0;\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:13: error E0111: 'A.x' is already declared in Hello.Program",
                 "class A {\n\tpublic i64 x { get => 1; }\n\tpublic i64 x = 0;\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:2: error E0122: '@get' is for an object property getter with no parameters",
                 "class A {\n\t@get public static i64 x() { return 1; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:2: error E0122: '@get' is for an object property getter with no parameters",
                 "class A {\n\t@get public i64 x(i64 a) { return a; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:2: error E0122: '@get' is for an object property getter with no parameters",
                 "class A {\n\t@get public i64 x = 1;\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:2: error E0122: '@set' is for an object property void setter with one parameter",
                 "class A {\n\t@set public void x(i64 a, i64 b) {}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:2: error E0122: '@set' is for an object property void setter with one parameter",
                 "class A {\n\t@set public i64 x(i64 a) { return a; }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:7: error E0122: '@set' can't be combined with another property accessor",
                 "class A {\n\t@get @set public void x(i64 a) {}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:26: error E0103: 'x' can't be void, which has no values",
                 "class A {\n\t@set public void x(void value) {}\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:9: error E0122: a declaration says once who can use it, and 'private' says it again",
                 "class A {\n\tpublic private i64 x { get; set; } = 0;\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:10: error E0122: '@inline' is already on this declaration",
                 "class A {\n\t@inline @inline public i64 x { get { return 1; } set {} }\n}\n\n",
                 "Console.print(true);", "Hello"),
                ("Program.btrc:2:2: error E0122: '@inline' is for a function or property with a body",
                 "abstract class A {\n\t@inline public abstract i64 x { get; set; }\n}\n\n",
                 "Console.print(true);", "Hello")):
            with self.subTest(expected):
                self.reports(expected, line, before=before, corpus=corpus)


if __name__ == "__main__":
    unittest.main()
