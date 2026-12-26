"""Inheritance, end to end: a class that extends another, methods that replace the parent's,
abstract classes and interfaces. Programs that build and what they print, and the error a wrong
program gets.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case
from manifests import manifest

# An animal, a dog that is one, and a puppy that is a dog. Each prints a number when it is destroyed.
ANIMALS = """class Animal {
\tpublic i64 legs = 4;
\tprivate i64 secret = 1;

\tpublic Animal(i64 legs) {
\t\tself.legs = legs;
\t}

\tpublic ~Animal() {
\t\tConsole.print(1000 + self.legs);
\t}

\tpublic i64 speak(i64 times) {
\t\treturn self.legs * times;
\t}

\tpublic i64 walk() {
\t\treturn self.legs + self.pace();
\t}

\tprivate i64 pace() {
\t\treturn self.secret;
\t}
}

class Dog extends Animal {
\tpublic i64 barks = 2;

\tpublic Dog() {
\t\tsuper(4);
\t}

\tpublic ~Dog() {
\t\tConsole.print(2000 + self.barks);
\t}

\tpublic override i64 speak(i64 times) {
\t\treturn self.barks * times + super.speak(times);
\t}
}

class Puppy extends Dog {
\tpublic override i64 speak(i64 times) {
\t\treturn super.speak(times) + 1;
\t}
}

i64 heard(Animal animal) {
\treturn animal.speak(2);
}

"""
# The child's constructor uses a value that the parent's constructor sets.
ORDER = """class Base {
\tpublic i64 seen = 0;
\tpublic i64 first = 1;

\tpublic Base() {
\t\tself.seen = self.first;
\t}

\tpublic i64 value() {
\t\treturn self.first;
\t}
}

class Derived extends Base {
\tpublic i64 second = 0;

\tpublic Derived() {
\t\tself.second = self.seen + 4;
\t}

\tpublic override i64 value() {
\t\treturn self.second;
\t}
}

"""
SHAPES = """interface IShape {
\tf64 area();
}

interface INamed {
\ti64 id();
}

interface ISolid extends IShape {
\tf64 volume();
}

abstract class Shape implements IShape {
\tpublic i64 sides;

\tpublic Shape(i64 sides) {
\t\tself.sides = sides;
\t}

\tpublic abstract f64 scale();

\tpublic i64 corners() {
\t\treturn self.sides;
\t}

\tpublic f64 scaled() {
\t\treturn self.scale() * 2.0;
\t}
}

class Square extends Shape implements INamed {
\tpublic f64 side;

\tpublic Square(f64 side) {
\t\tsuper(4);
\t\tself.side = side;
\t}

\tpublic override f64 scale() {
\t\treturn self.side;
\t}

\tpublic f64 area() {
\t\treturn self.side * self.side;
\t}

\tpublic i64 id() {
\t\treturn 7;
\t}
}

class Cube extends Square implements ISolid {
\tpublic Cube(f64 side) {
\t\tsuper(side);
\t}

\tpublic f64 volume() {
\t\treturn self.side * self.side * self.side;
\t}

\tpublic override f64 area() {
\t\treturn super.area() * 6.0;
\t}

\tpublic override i64 corners() {
\t\treturn 8;
\t}
}

f64 measure(IShape shape) {
\treturn shape.area();
}

f64 fill(ISolid solid) {
\treturn solid.volume() + solid.area();
}

i64 named(INamed? named) {
\treturn named != null ? named.id() : 0;
}

"""
# A box that stores one value, a box that counts how often it is loaded, and one of those for whole numbers.
STORES = """interface IStore<T> {
\tT load();
\tvoid save(T value);
}

class Box<T> implements IStore<T> {
\tpublic T value;

\tpublic Box(T value) {
\t\tself.value = value;
\t}

\tpublic T load() {
\t\treturn self.value;
\t}

\tpublic void save(T value) {
\t\tself.value = value;
\t}

\tpublic T get() {
\t\treturn self.value;
\t}
}

class Counted<T> extends Box<T> {
\tpublic i64 loads = 0;

\tpublic Counted(T value) {
\t\tsuper(value);
\t}

\tpublic override T load() {
\t\tself.loads = self.loads + 1;
\t\treturn super.load();
\t}
}

class Whole extends Counted<i64> {
\tpublic Whole() {
\t\tsuper(40);
\t}

\tpublic override i64 get() {
\t\treturn self.value + 2;
\t}
}

i64 read(IStore<i64> store) {
\treturn store.load();
}

T first<T>(Box<T> box) {
\treturn box.get();
}

"""
# What the error tests add a class to: an interface, and an abstract class with one method of each kind.
CLIP = """interface IShape { f64 area(); }
abstract class Clip {
\tpublic i64 plays = 0;
\tpublic Clip(i64 plays) { self.plays = plays; }
\tpublic abstract f64 seconds();
\tpublic i64 twice() { return self.plays * 2; }
\tprivate i64 hidden() { return 1; }
\tpublic T same<T>(T value) { return value; }
}
"""  # a class after this is on line 10
SECONDS = "public A() { super(1); } public override f64 seconds() { return 1.0; }"
SOLIDS = """//! Solids.

/// What has a volume.
public interface ISolid {
\ti64 volume();
}

/// A solid with a height. A class that extends it says what its base is.
public abstract class Solid implements ISolid {
\tpublic i64 height;
\ti64 hidden = 1;

\tpublic Solid(i64 height) {
\t\tself.height = height;
\t}

\tpublic abstract i64 base();

\tpublic i64 volume() {
\t\treturn self.base() * self.height;
\t}

\ti64 inner() {
\t\treturn 2;
\t}

\ti64 room { get => 5; }

\ti64 kept { get; set; } = 1;
}

/// Twice the volume.
public i64 twice(ISolid solid) {
\treturn solid.volume() * 2;
}
"""
PRISM = ("class Prism extends Solid {\n\tpublic i64 side;\n\n\tpublic Prism(i64 side) {\n\t\tsuper(5);\n\t\tself.side = side;\n"
         "\t}\n\n\tpublic override i64 base() {\n\t\treturn self.side * self.side;\n\t}\n}\n\n")


# A square replaces one method and one property of a shape.
SQUARES = """public class Shape {
\tpublic i64 sides = 0;
\tpublic void grow(i64 by) { if (by < 0) { throw StateError("no"); } self.sides += by; }
\tpublic i64 area() { return 1; }
\tpublic i64 width { get => self.sides; }
\tpublic i64 height { get => 5; }
}

class Square extends Shape {
\tpublic override i64 area() { return 6; }
\tpublic override i64 height { get => 3; }
}
"""


class Inheritance(Case):
    def test_a_class_inherits_the_fields_and_methods_of_its_parent(self):
        # A dog is an animal: it has the animal's fields and methods, and goes wherever an animal does. When it
        # is destroyed, the dog's destructor runs and then the animal's.
        workspace = self.prints(["4", "5", "18", "12", "13", "2002", "1004", "4", "1002", "2002", "1004"],
                                "Dog dog = Dog();", "Console.print(dog.legs);", "Console.print(dog.walk());",
                                "Animal animal = dog;", "Console.print(animal.speak(3));", "Console.print(heard(dog));",
                                "Console.print(heard(Puppy()));", "Animal plain = Animal(2);",
                                "Console.print(heard(plain));", before=ANIMALS)
        # In C a dog starts with the animal it is, so a pointer to a dog is a pointer to an animal.
        c = workspace.c("Hello.Program", instances=False)
        self.assertIn("struct Hello__Program__Dog {\n\tunion {\n\t\tbtrc__object__ object__;\n"
                      "\t\tHello__Program__Animal parent__;\n\t};\n\tint64_t barks;\n};\n", c)
        # A class's table has the method that its objects run for each method a call can reach, the parent's
        # first. A private method isn't in it: its name is its code.
        self.assertIn("const btrc__slot__ btrc__once__(Hello__Program__Puppy__class__)[] = {\n"
                      "\t{ .function = (void (*)(void))Hello__Program__Puppy__finalize__ },\n"
                      "\t{ .function = (void (*)(void))Hello__Program__Puppy__drop__ },\n"
                      "\t{ .data = Hello__Program__Puppy__inherits__ },\n"
                      "\t{ .function = NULL },\n"
                      "\t{ .function = (void (*)(void))Hello__Program__Puppy__speak__direct__ },\n"
                      "\t{ .function = (void (*)(void))Hello__Program__Animal__walk__direct__ },\n};\n", c)
        self.assertIn("#define Hello__Program__Animal__pace Hello__Program__Animal__pace__direct__\n", c)
        self.assertIn("\treturn ((int64_t (*)(void *, int64_t))((btrc__object__ *)self__)->class__[4 + 0].function)"
                      "(self__, times);\n", c)

    def test_a_method_that_no_class_overrides_is_called_without_the_table(self):
        lines = ("Vector<Shape> all = [Shape(), Square()];", "all[1].grow(2);", "Console.print(all[1].area() * 100 + all[1].width * 10 + all[1].height);",
                 "var area = all[1].area;", "Console.print(area());", "try { all[0].grow(-1); } catch (StateError error) { Console.print(error.message()); }")
        workspace = self.prints(["623", "6", "no"], *lines, before=SQUARES, corpus="Gallery")
        c = workspace.c("Gallery.Program")
        direct, table = ("#if {}\n#define Gallery__Program__Shape__{} Gallery__Program__Shape__{}__direct__\n#else\n".format(number, "{0}", "{0}") for number in (1, 0))
        for name, form in (("grow", direct), ("width", direct), ("area", table), ("height", table)):
            self.assertIn(form.format(name), c)
        # Another module can override one more, and then all calls of it look into the table, in every file.
        workspace.write("Wide.btrc", "import Gallery.Program;\n\nclass Wide extends Shape { public override i64 width { get => 9; } }\n"
                        "public i64 wide() { Shape shape = Wide(); return shape.width; }\n")
        workspace.main(*lines, "Console.print(wide());", before="import Gallery.Wide;\n" + SQUARES)
        result = workspace.build()
        self.assertEqual((result.diagnostics, workspace.output(result)), ([], ["623", "6", "no", "9"]))
        c = workspace.c("Gallery.Program")
        self.assertIn(table.format("width"), c)
        self.assertIn(direct.format("grow"), c)

    def test_an_object_of_a_child_class_goes_where_the_parent_is_expected(self):
        animals = ("class Cat extends Animal {\n\tpublic Cat() {\n\t\tsuper(3);\n\t}\n}\n\n"
                   "Animal pick(bool first, Dog dog, Cat cat) {\n\tif (first) {\n\t\treturn dog;\n\t}\n\treturn cat;\n}\n\n")
        self.prints(["1001", "10", "3", "2002", "1004", "1003", "9", "12", "4", "12", "2002", "1004", "1003", "2002",
                     "1004"], "Animal animal = Animal(1);", "animal = Dog();", "Console.print(animal.speak(1) + animal.legs);",
                    "Console.print(pick(false, Dog(), Cat()).legs);", "Animal? maybe = null;", "maybe = Cat();",
                    "Console.print(maybe?.speak(3) || 0);", "Dog? dog = Dog();", "Animal? other = dog;",
                    "Console.print(other?.speak(2) || 0);", "if (dog != null) {", "\tAnimal sure = dog;",
                    "\tConsole.print(sure.legs);", "}", "bool flag = true;",
                    "Console.print((flag ? dog : animal).speak(2));", before=ANIMALS + animals)
        for expected, lines in (
                ("67:12: error E0103: expected Dog, found Animal", ["Animal animal = Dog();", "Dog dog = animal;"]),
                ("66:12: error E0103: expected Dog, found Cat", ["Dog dog = Cat();"]),
                ("66:23: error E0106: no '?' takes (bool, Dog, Cat)", ["Animal animal = true ? Dog() : Cat();"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}", *lines, before=ANIMALS + animals)

    def test_a_constructor_runs_the_parents_first(self):
        self.prints(["1", "5"], "Derived derived = Derived();", "Console.print(derived.seen);",
                    "Console.print(derived.value());", before=ORDER)
        # A constructor without `super(...)` calls the parent's with no arguments, and so does the constructor
        # that a class with none gets.
        self.prints(["7", "7", "3"], "Console.print(Middle().n);", "Console.print(Last().n);", "Console.print(Lone().n);",
                    before="class First {\n\tpublic i64 n = 0;\n\n\tpublic First() {\n\t\tself.n = 7;\n\t}\n}\n\n"
                           "class Middle extends First {\n\tpublic Middle() {\n\t}\n}\n\nclass Last extends Middle {\n}\n\n"
                           "class Lone {\n\tpublic i64 n = 3;\n\n\tpublic Lone() {\n\t\tsuper();\n\t}\n}\n\n")
        for expected, text in (
                ("10:31: error E0103: 'Clip.Clip' takes 1 argument, not 0",
                 "class A extends Clip { public A() { } public override f64 seconds() { return 1.0; } }"),
                ("10:7: error E0103: 'Clip.Clip' takes 1 argument, not 0",
                 "class A extends Clip { public override f64 seconds() { return 1.0; } }"),
                ("10:43: error E0105: 1.5 doesn't fit in i64",
                 "class A extends Clip { public A() { super(1.5); } public override f64 seconds() { return 1.0; } }"),
                ("10:30: error E0103: 'A' extends no type, so nothing takes these", "class A { public A() { super(1); } }"),
                ("10:61: error E0116: 'self' can't be used before the constructor of the type that its type extends has run",
                 "class A extends Clip { public i64 n = 1; public A() { super(self.n); } public override f64 seconds() "
                 "{ return 1.0; } }"),
                ("10:53: error E0001: expected '.', found '('",
                 "class A extends Clip { public A() { i64 n = 1; super(n); } public override f64 seconds() { return 1.0; } }")):
            with self.subTest(text):
                self.reports(f"Program.btrc:{expected}", "Console.print(true);", before=CLIP + text + "\n")

    def test_an_object_is_one_of_its_class_when_its_fields_are_set(self):
        # What the parent's constructor gave the object to calls its method: before a field is set, between two that a
        # way through the constructor sets, in a class that extends that one, and after an error, which ends the fields.
        self.prints(["1", "7", "1", "7", "104", "104", "1", "part ends", "1"], "Room room = Room();",
                    "Kid(room, true);", "Last(room);", "try {", "\tFails(room);", "} catch (StateError error) {}", "room.ask();",
                    before="""class Room {
	public Base? last = null;
	public void ask() { Base? last = self.last; if (last != null) { Console.print(last.count()); } }
}
class Base { public Base(Room room) { room.last = self; } public i64 count() { return 1; } }
class Kid extends Base {
	public Vector<i64> one;
	public Vector<i64> two = [1];
	public Kid(Room room, bool way) {
		super(room);
		room.ask();
		if (way) { self.one = [3]; self.two.push(4); } else { self.one = [4, 5]; }
		room.ask();
	}
	public override i64 count() { return self.one.length + self.two.length + 4; }
}
class Last extends Kid {
	public string name;
	public Last(Room room) {
		super(room, false);
		try { self.name = Text.read(); } catch (StateError error) { self.name = "none"; Console.print(self.count()); }
		room.ask();
	}
	public override i64 count() { return self.name.length + 100; }
}
class Text { public static string read() { throw StateError("no text"); } }
class Part { ~Part() { Console.print("part ends"); } }
class Fails extends Base {
	public Part part = Part();
	public string name;
	public Fails(Room room) { super(room); room.ask(); self.name = Text.read(); }
	public override i64 count() { return self.name.length; }
}
""", corpus="Gallery")

    def test_a_constructor_uses_no_method_that_a_class_replaces(self):
        base = ("class Base {\n\tpublic i64 n = 0;\n\n\tpublic Base() {\n\t\tself.start();\n\t}\n\n"
                "\tpublic void start() {\n\t\tself.n += 1;\n\t}\n\n\tpublic void later() {\n\t\tself.n += 2;\n\t}\n}\n\n")
        kid = "class Kid extends Base {{\n\tpublic string name = \"a\";\n\n\tpublic override void {}() {{\n\t\tself.n = self.name.length;\n\t}}\n}}\n\n"
        self.prints(["1", "1"], "Kid kid = Kid();", "Console.print(kid.n);", "kid.later();", "Console.print(kid.n);",
                    before=base + kid.format("later"), corpus="Gallery")
        # In the class that extends it, the fields aren't set yet when the constructor of the base class runs.
        self.reports("Program.btrc:20:2: error E0116: 'Kid.start' can run before 'Kid' has set its fields, because "
                     "'Base.Base', which makes the object, uses 'Base.start' on it: call it when the object is made, or "
                     "let 'Base.Base' use a private member function", "Console.print(Kid().n);",
                     before=base + kid.format("start"), corpus="Gallery")
        # So it is if a private method calls it for the constructor. What a closure calls that the object keeps is right.
        self.reports("Program.btrc:24:2: error E0116: 'Kid.start' can run before 'Kid' has set its fields, because "
                     "'Base.Base', which makes the object, uses 'Base.start' on it: call it when the object is made, or "
                     "let 'Base.Base' use a private member function", "Console.print(Kid().n);", before=base.replace(
                         "self.start();\n\t}\n", "self.begin();\n\t}\n\n\tprivate void begin() {\n\t\tself.start();\n\t}\n",
                         1) + kid.format("start"), corpus="Gallery")
        for mark in ("", "@ui "):
            self.prints(["1"], "Kid kid = Kid();", "Console.print(kid.n);", "kid.kept.clear(); // its function has the kid", before=base.replace(
                "self.start();", "self.n = 1;\n\t\tself.kept.push(() => { self.start(); });").replace(
                "i64 n = 0;", f"i64 n = 0;\n\tVector<{mark}Function<void()>> kept = [];") + kid.format("start"),
                corpus="Gallery")

    def test_an_abstract_class_has_no_objects_of_its_own(self):
        self.prints(["5", "2", "4"], "Clip clip = B();", "Console.print(clip.seconds());", "Console.print(clip.plays);",
                    "Console.print(clip.twice());",
                    before=CLIP + "abstract class A extends Clip {\n\tpublic A() {\n\t\tsuper(2);\n\t}\n}\n\n"
                                  "class B extends A {\n\tpublic override f64 seconds() {\n\t\treturn 5.0;\n\t}\n}\n\n")
        for expected, text, line in (
                ("12:14: error E0125: 'Clip' has no objects of its own: only a type that extends it has", "",
                 "Clip clip = Clip(1);"),
                ("12:17: error E0106: no 'IShape' takes ()", "", "IShape shape = IShape();"),
                ("10:7: error E0130: 'A' needs code for 'seconds' of 'Clip'",
                 "class A extends Clip { public A() { super(1); } }", ""),
                ("10:31: error E0126: 'seconds' needs code, since 'A' has objects of its own",
                 "class A { public abstract f64 seconds(); }", ""),
                ("10:94: error E0101: 'seconds' has no code in 'Clip'",
                 "class A extends Clip { public A() { super(1); } public override f64 seconds() { return super.seconds(); } }",
                 ""),
                ("10:1: error E0122: 'abstract' is for the declaration of a type", "abstract i64 f() { return 1; }", "")):
            with self.subTest(text or line):
                self.reports(f"Program.btrc:{expected}", line or "Console.print(true);", before=CLIP + text + "\n")

    def test_a_class_implements_interfaces(self):
        # A call through an interface runs the method of the object's class. An interface can extend another,
        # and a class implements what its parent implements.
        self.prints(["9", "24", "32", "4", "8", "7", "6", "24", "8"], "Square square = Square(3.0);",
                    "Cube cube = Cube(2.0);", "Console.print(measure(square));", "Console.print(measure(cube));",
                    "Console.print(fill(cube));", "Console.print(square.corners());", "Shape shape = cube;",
                    "Console.print(shape.corners());", "Console.print(named(cube));", "Console.print(square.scaled());",
                    "IShape other = cube;", "Console.print(other.area());", "Shape? maybe = cube;",
                    "Console.print(maybe?.corners() || 0);", before=SHAPES)
        # One method can be the code for two interfaces. An abstract class can leave an interface's method to
        # the classes that extend it. A method that returns nothing is called the same ways.
        self.prints(["4", "3", "33"], "A a = A();", "Console.print(a(a) + b(a));", "Console.print(b(C()));", "E e = E();",
                    "twice(e);", "D d = e;", "d.bump();", "Console.print(d.n);",
                    before="interface IShape {\n\tf64 area();\n}\n\ninterface IArea {\n\tf64 area();\n}\n\n"
                           "class A implements IShape, IArea {\n\tpublic f64 area() {\n\t\treturn 2.0;\n\t}\n}\n\n"
                           "abstract class B implements IShape {\n}\n\n"
                           "class C extends B {\n\tpublic f64 area() {\n\t\treturn 3.0;\n\t}\n}\n\n"
                           "class D {\n\tpublic i64 n = 0;\n\n\tpublic void bump() {\n\t\tself.n = self.n + 1;\n\t}\n}\n\n"
                           "interface IBump {\n\tvoid bump();\n}\n\n"
                           "class E extends D implements IBump {\n\tpublic override void bump() {\n\t\tsuper.bump();\n"
                           "\t\tself.n = self.n + 10;\n\t}\n}\n\n"
                           "f64 a(IArea shape) {\n\treturn shape.area();\n}\n\nf64 b(IShape shape) {\n"
                           "\treturn shape.area();\n}\n\nvoid twice(IBump bump) {\n\tbump.bump();\n\tbump.bump();\n}\n\n")
        match = "the same parameters, the same result and the same access"
        for expected, text in (
                ("10:7: error E0130: 'A' needs code for 'area' of 'IShape'", "class A implements IShape { }"),
                (f"10:7: error E0131: 'area' of 'A' must match 'area' of 'IShape': {match}",
                 "class A implements IShape { public i64 area() { return 1; } }"),
                (f"10:7: error E0131: 'area' of 'A' must match 'area' of 'IShape': {match}",
                 "class A implements IShape { f64 area() { return 1.0; } }"),
                ("10:7: error E0130: 'A' needs code for 'area' of 'IShape'",
                 "class A implements IShape { private f64 area() { return 1.0; } }"),
                ("10:29: error E0111: 'IA.f' is already declared in Hello.Program", "interface IA { i64 f(); i64 f(); }"),
                ("10:18: error E0101: the constructor of 'A' is named 'A'", "class A { public B() { } }"),
                ("10:95: error E0101: 'super.' is for a function that is called on an object",
                 "class A { public f64 f() { return 1.0; } } class B extends A { public static f64 g() { return super.f(); } }")):
            with self.subTest(text):
                self.reports(f"Program.btrc:{expected}", "Console.print(true);", before=CLIP + text + "\n")

    def test_what_is_public_has_public_types(self):
        hidden = "class Ledger {\n\tpublic i64 total = 3;\n}\n\nclass Holds<T> {\n\tpublic T? one = null;\n}\n\n"
        for text, name, type in (
                ("public interface IStore { Ledger ledger { get; } }", "ledger", "Ledger"),
                ("public class Shelf { public Ledger open() { return Ledger(); } }", "open", "Ledger"),
                ("public class Shelf { public Holds<i64>? held = null; }", "held", "Holds"),
                ("public struct Row { public Vector<Ledger> all; }", "all", "Ledger"),
                ("public enum Made { None, One(Ledger given) }", "given", "Ledger"),
                ("public void count(Function<void(Ledger)> each) {}", "each", "Ledger")):
            with self.subTest(text):
                found = self.program(["Console.print(true);"], hidden + text + "\n", "Gallery", {}).build().diagnostics
                self.assertEqual(1, len(found), found)
                self.assertIn(f"error E0131: every package can use '{name}', but only this one can use its type '{type}'", found[0])
        self.prints(["3"], "Console.print(open().total);", before=hidden + (
            "public class Book extends Ledger {}\nclass Shelf { public Ledger one = Ledger(); }\n"
            "public i64 read() { return Shelf().one.total; }\nLedger open() { return Shelf().one; }\n"))

    def test_generic_classes_and_interfaces_inherit(self):
        # A generic class can extend an instance of another and implement an instance of a generic interface.
        # A type parameter takes its type from a type that the argument inherits from.
        self.prints(["5", "1", "40", "42", "42", "3", "1", "2.5", "42", "9"], "Counted<i64> counted = Counted(5);",
                    "Console.print(read(counted));", "Console.print(counted.loads);", "Whole whole = Whole();",
                    "Console.print(read(whole));", "Console.print(first(whole));", "Box<i64> box = whole;",
                    "Console.print(box.get());", "box.save(1);", "Console.print(whole.get());",
                    "Console.print(whole.loads);", "IStore<f64> other = Box<f64>(2.5);", "Console.print(other.load());",
                    "Box<i64>? maybe = Whole();", "Console.print(maybe?.get() || 0);", "IStore<i64>? none = null;",
                    "Console.print(none?.load() || 9);", before=STORES)
        for expected, line in (("58:19: error E0103: expected Box<f64>, found Whole", "Box<f64> wrong = Whole();"),
                               ("58:22: error E0103: expected IStore<f64>, found Counted<i64>",
                                "IStore<f64> wrong = Counted<i64>(1);")):
            with self.subTest(line):
                self.reports(f"Program.btrc:{expected}", line, before=STORES)

    def test_a_method_of_a_generic_class_is_generated_for_the_types_a_call_reaches_it_with(self):
        # Nothing calls `load` on a box of whole numbers, but the call through the interface reaches the one
        # that a `Whole` has. No call reaches `save` there, so the tables have what a method without code has.
        workspace = self.prints(["40"], "IStore<i64> store = Whole();", "Console.print(store.load());", before=STORES)
        instances = workspace.c("Hello.Program", instances=True)
        for name in ("Counted", "Box"):
            self.assertIn(f"int64_t Hello__Program__{name}__load__1__i64__0__direct__(void *self__) {{\n", instances)
        self.assertNotIn("Hello__Program__Box__save__1__i64__0__direct__(void *self__", instances)
        for c in (instances, workspace.c("Hello.Program")):
            self.assertIn("#define Hello__Program__Box__save__1__i64__0__direct__ btrc__abstract__\n", c)

    def test_a_wrong_override_is_reported(self):
        match = "the same parameters, the same result and the same access"
        nothing = "no type that 'A' extends has a function"
        for expected, text in (
                ("10:60: error E0127: 'seconds' is already a member of 'Clip': a function that replaces it says 'override'",
                 "class A extends Clip { public A() { super(1); } public f64 seconds() { return 1.0; } }"),
                (f"10:31: error E0128: 'seconds' replaces nothing: {nothing} 'seconds' that can be replaced",
                 "class A { public override f64 seconds() { return 1.0; } }"),
                (f"10:115: error E0128: 'other' replaces nothing: {nothing} 'other' that can be replaced",
                 f"class A extends Clip {{ {SECONDS} public override i64 other() {{ return 1; }} }}"),
                (f"10:69: error E0128: 'seconds' must match 'seconds' of 'Clip': {match}",
                 "class A extends Clip { public A() { super(1); } public override i64 seconds() { return 1; } }"),
                (f"10:69: error E0128: 'seconds' must match 'seconds' of 'Clip': {match}",
                 "class A extends Clip { public A() { super(1); } public override f64 seconds(i64 more) { return 1.0; } }"),
                (f"10:62: error E0128: 'seconds' must match 'seconds' of 'Clip': {match}",
                 "class A extends Clip { public A() { super(1); } override f64 seconds() { return 1.0; } }"),
                # A private method and a method with type parameters of its own can't be replaced.
                (f"10:116: error E0128: 'hidden' replaces nothing: {nothing} 'hidden' that can be replaced",
                 f"class A extends Clip {{ {SECONDS} private override i64 hidden() {{ return 2; }} }}"),
                (f"10:115: error E0128: 'same' replaces nothing: {nothing} 'same' that can be replaced",
                 f"class A extends Clip {{ {SECONDS} public override i64 same(i64 value) {{ return 2; }} }}"),
                # A member can't have the name of a member that the class inherits.
                ("10:106: error E0127: 'same' is already a member of 'Clip'",
                 f"class A extends Clip {{ {SECONDS} public i64 same(i64 value) {{ return 2; }} }}"),
                ("10:35: error E0127: 'plays' is already a member of 'Clip'",
                 f"class A extends Clip {{ public i64 plays = 1; {SECONDS} }}"),
                ("10:35: error E0127: 'twice' is already a member of 'Clip'",
                 f"class A extends Clip {{ public i64 twice = 1; {SECONDS} }}"),
                ("10:106: error E0127: 'plays' is already a member of 'Clip'",
                 f"class A extends Clip {{ {SECONDS} public i64 plays() {{ return 1; }} }}"),
                ("10:124: error E0115: 'hidden' is private to 'Clip'",
                 f"class A extends Clip {{ {SECONDS} public i64 f() {{ return self.hidden(); }} }}"),
                ("10:94: error E0101: 'Clip' has no member 'nothing'",
                 "class A extends Clip { public A() { super(1); } public override f64 seconds() { return super.nothing(); } }"),
                ("10:47: error E0101: 'A' extends no type that 'seconds' could be in",
                 "class A { public f64 seconds() { return super.seconds(); } }")):
            with self.subTest(text):
                self.reports(f"Program.btrc:{expected}", "Console.print(true);", before=CLIP + text + "\n")
        self.reports("Program.btrc:2:16: error E0101: 'super.' is for a function that is called on an object",
                     "Console.print(super.seconds());", before="")

    def test_a_wrong_parent_is_reported(self):
        for expected, text in (
                ("10:7: error E0129: 'A' can't inherit from itself", "class A extends A { }"),
                ("10:11: error E0129: 'IA' can't inherit from itself", "interface IA extends IA { }"),
                ("10:17: error E0103: expected a class, found IShape", "class A extends IShape { }"),
                ("10:29: error E0103: expected an interface, found Clip", "abstract class A implements Clip { }"),
                ("10:22: error E0103: expected an interface, found Clip", "interface IA extends Clip { }"),
                ("10:17: error E0102: unknown type 'Nothing'", "class A extends Nothing { }")):
            with self.subTest(text):
                self.reports(f"Program.btrc:{expected}", "Console.print(true);", before=CLIP + text + "\n")
        workspace = self.workspace("Hello")
        workspace.main("Console.print(true);", before=CLIP + "class A extends B { }\nclass B extends A { }\n")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:10:7: error E0129: 'A' can't inherit from itself",
                                                         "Program.btrc:11:7: error E0129: 'B' can't inherit from itself"])

    def test_a_class_inherits_from_another_package(self):
        imports = "import Shapes.Boxes;\nimport Neighbor.Solids;\n\n"
        workspace = self.workspace("Gallery")
        workspace.write("btrc.toml", manifest("Gallery", "Library.Core", folders={"Neighbor": "../Neighbor", "Shapes": "../Shapes"}))
        workspace.main("Prism prism = Prism(2);", "Console.print(twice(prism));", "Solid solid = prism;",
                       "Console.print(solid.volume() + solid.height);", "Tall tall = Tall();",
                       "Console.print(area(tall) * tall.height);",
                       before=imports + PRISM + "class Tall extends Box {\n\tpublic i64 height = 2;\n\n\tpublic Tall() {\n"
                                                "\t\tsuper(3);\n\t}\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["40", "25", "18"])
        # What the parent's package keeps to itself, a class of another package can't use or replace. The error is the same
        # for a field, a function and a property, however the program writes it.
        hidden = "isn't exported, so only its package can use it"
        for expected, text, line in (
                (f"18:25: error E0115: 'hidden' {hidden}", "", "Console.print(Prism(2).hidden);"),
                (f"18:25: error E0115: 'inner' {hidden}", "", "Console.print(Prism(2).inner());"),
                (f"18:25: error E0115: 'hidden' {hidden}", "", "Console.print(Prism(2).hidden());"),
                (f"18:19: error E0115: 'inner' {hidden}", "", "i64 a = Prism(2).inner;"),
                (f"18:25: error E0115: 'room' {hidden}", "", "Console.print(Prism(2).room);"),
                (f"18:25: error E0115: 'room' {hidden}", "", "Console.print(Prism(2).room());"),
                (f"18:19: error E0115: 'kept' {hidden}", "", "i64 a = Prism(2).kept;"),
                (f"18:11: error E0115: 'kept' {hidden}", "", "Prism(2).kept = 2;"),
                (f"18:11: error E0115: 'kept' {hidden}", "", "Prism(2).kept += 2;"),
                (f"22:15: error E0115: 'inner' {hidden}", "class Bad extends Prism {\n\tpublic Bad() {\n\t\tsuper(1);\n\t}\n\n"
                                                          "\toverride i64 inner() {\n\t\treturn 3;\n\t}\n}\n\n", "")):
            with self.subTest(text or line):
                workspace.main(line or "Console.print(true);", before=imports + PRISM + text)
                self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])


if __name__ == "__main__":
    unittest.main()
