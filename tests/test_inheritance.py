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
