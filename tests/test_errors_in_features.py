"""An error that the program's own code throws where a feature runs it: a hash, a comparison, a text or the end
of an object. Each program calls such a feature through functions that throw nothing themselves, in the same
file and in another one, and has to reach its `catch` before the next statement runs.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_errors_in_features
"""

import unittest

from test_language import Case

PARTS = """public class Trace {
    public static i64 steps = 0;
}

public u64 hashOf<T>(T a) { return @hashWith<IHashable>(a); }
public u64 hashes<T>(T a) { u64 made = hashOf<T>(a); Trace.steps += 1; return made; }

@inline public u64 inlined<T>(T a) { return @hashWith<IHashable>(a); }
public u64 inlines<T>(T a) { u64 made = inlined<T>(a); Trace.steps += 1; return made; }
public u64 goesOn<T>(T a) { u64 made = @hashWith<IHashable>(a); Trace.steps += 1; return made; }

public bool same<T : IEquatable>(T a, T b) { return a == b; }
public bool sames<T : IEquatable>(T a, T b) { bool made = same<T>(a, b); Trace.steps += 1; return made; }

public string shown(IFormattable a) { return f"<{a}>"; }
public string showns(IFormattable a) { string made = shown(a); Trace.steps += 1; return made; }

public void add<T : IEquatable>(Set<T> set, T key) { set.add(key); }
public void adds<T : IEquatable>(Set<T> set, T key) { add<T>(set, key); Trace.steps += 1; }
"""
BAD = """public class Bad implements IHashable, IFormattable {
    public u64 hashCode() { throw StateError("hash"); }
    public bool operator ==(Bad other) { throw StateError("equal"); }
    public string toString() { throw StateError("text"); }
}
public struct Pair {
    public Bad one;
    public i64 two;
    public bool operator ==(Pair other) { return self.one == other.one; }
}
"""


class InFeatures(Case):
    def reaches(self, *calls: str) -> None:
        """Whether each call's error is caught, with the functions in the program's file and in another one."""
        lines = [line for call in calls for line in (
            f'try {{ {call}; Console.print("not thrown"); }} catch (IError e) {{ Console.print(e.message()); }}',
            "Console.print(Trace.steps);")]
        native = "@native package Gallery;\n\ndependency Library.Core;\n"
        for before, modules in ((PARTS + BAD, {}), ("import Gallery.Parts;\n" + BAD, {"Parts": PARTS})):
            with self.subTest(other_file=bool(modules)):
                workspace = self.workspace("Gallery")
                workspace.write("package.btrd", native)
                for name, text in modules.items():
                    workspace.write(f"{name}.btrc", text)
                workspace.main(*lines, before=before)
                result = workspace.build()
                self.assertEqual(result.diagnostics, [])
                self.assertEqual(workspace.output(result), [text for _ in calls for text in (self.message, "0")])

    def test_a_hash(self):
        self.message = "hash"
        self.reaches("hashes<Bad>(Bad())", "hashOf<Bad>(Bad())")

    def test_a_hash_in_an_inline_function(self):
        self.message = "hash"
        self.reaches("inlines<Bad>(Bad())", "inlined<Bad>(Bad())")

    def test_a_statement_after_a_hash(self):
        self.message = "hash"
        self.reaches("goesOn<Bad>(Bad())")

    @unittest.expectedFailure  # the program is built, and the function throws
    def test_a_hash_in_a_function_that_must_not_throw(self):
        workspace = self.workspace("Gallery")
        workspace.write("package.btrd", "@native package Gallery;\n\ndependency Library.Core;\n")
        workspace.main(before=BAD + "@noThrow u64 quiet(Bad a) { return @hashWith<IHashable>(a); }\n")
        self.assertRegex(" ".join(workspace.build().diagnostics), "error E0136: ")

    def test_a_hash_of_a_structure_that_has_the_object(self):
        self.message = "hash"
        self.reaches("hashes<Pair>(Pair(Bad(), 2))", "hashOf<Pair>(Pair(Bad(), 2))")

    def test_a_hash_of_a_tuple_and_of_an_optional(self):
        self.message = "hash"
        self.reaches("hashes<(Bad, i64)>((Bad(), 2))", "hashOf<(Bad, i64)>((Bad(), 2))", "hashes<Bad?>(Bad())")

    def test_a_key_of_a_set(self):
        self.message = "hash"
        self.reaches("Set<Bad>().add(Bad())", "add<Bad>(Set<Bad>(), Bad())", "adds<Bad>(Set<Bad>(), Bad())")

    def test_a_set_keeps_its_keys_when_a_hash_throws(self):
        """At each of the calls that adding the ninth key makes."""
        self.prints(["8 8 8 8 8 8 8 8 8 8 "], "string found = \"\";", "for (i64 at = 1; at <= 10; at += 1) {",
                    "Set<Key> s = Set<Key>();", "for (i64 i = 0; i < 8; i += 1) { s.add(Key(i)); }",
                    "Calls.made = 0; Calls.at = at;", "try { s.add(Key(8)); } catch (StateError e) { }", "Calls.at = -1;",
                    "i64 kept = 0;", "for (i64 i = 0; i < 8; i += 1) { if (s.has(Key(i))) { kept += 1; } }",
                    'found += f"{kept} ";', "}", "Console.print(found);", before="""
class Calls { public static i64 made = 0; public static i64 at = -1; }
class Key implements IHashable {
    public i64 id;
    public Key(i64 id) { self.id = id; }
    public u64 hashCode() {
        Calls.made += 1;
        if (Calls.made == Calls.at) { throw StateError("x"); }
        return u64(self.id);
    }
    public bool operator ==(Key other) { return self.id == other.id; }
}
""", corpus="Gallery")

    def test_a_comparison(self):
        self.message = "equal"
        self.reaches("sames<Bad>(Bad(), Bad())", "same<Bad>(Bad(), Bad())")

    def test_a_comparison_of_structures_that_have_the_object(self):
        self.message = "equal"
        self.reaches("sames<Pair>(Pair(Bad(), 2), Pair(Bad(), 2))", "same<Pair>(Pair(Bad(), 2), Pair(Bad(), 2))")

    def test_a_text(self):
        self.message = "text"
        self.reaches("showns(Bad())", "shown(Bad())")

    def test_the_end_of_an_object(self):
        """A destructor can't let an error out, so a function that ends an object needs no check."""
        workspace = self.program((), 'class Ends {\n    ~Ends() { throw StateError("end"); }\n}\n', "Gallery", {})
        self.assertRegex(workspace.build().diagnostics[0], "error E0136: .*forbidden here .throws.")


if __name__ == "__main__":
    unittest.main()
