"""Enums: plain integer-backed enums, spare-value Optionals, and tagged-union data enums.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest test_enums
"""

import unittest

from test_language import Case

TRACKED = (
    "class Tracked {\n"
    "\tpublic i64 id;\n"
    "\tpublic Tracked(i64 id) { self.id = id; }\n"
    "\t~Tracked() { Console.print(-self.id); }\n"
    "}\n\n"
)


class Enums(Case):
    def test_plain_and_sized_enums_equality_and_map_keys(self):
        before = (
            "enum Quality { Draft, Full }\n"
            "enum Opcode : u8 { Nop = 0x00, Load = 0x1F, Jump = 0xC3 }\n"
            "enum Feature : u64 { Avx512 = 0x8000000000000000 }\n"
            "enum Offset : i8 { Back = -2, Prev, Zero, Forward }\n\n"
        )
        workspace = self.prints(
            ["true", "false", "true", "true", "true", "true", "fast", "best"],
            "var q = Quality.Draft;",
            "Console.print(q == Quality.Draft);",
            "Console.print(q == Quality.Full);",
            "Console.print(q != Quality.Full);",
            "Opcode op = Opcode.Jump;",
            "Console.print(op == Opcode.Jump);",
            "Feature f = Feature.Avx512;",
            "Console.print(f == Feature.Avx512);",
            "Offset o = Offset.Prev;",
            "Console.print(o != Offset.Zero);",
            "var labels = {Quality.Draft: \"fast\", Quality.Full: \"best\"};",
            "Console.print(labels[Quality.Draft] || \"none\");",
            "Console.print(labels[Quality.Full] || \"none\");",
            before=before,
            corpus="Gallery",
        )
        c_text = workspace.c("Gallery.Program")
        self.assertIn("typedef uint8_t Gallery__Program__Opcode;", c_text)
        self.assertIn("typedef uint64_t Gallery__Program__Feature;", c_text)
        self.assertIn("#define Gallery__Program__Opcode__Jump ((Gallery__Program__Opcode)(195))", c_text)
        self.assertIn("#define Gallery__Program__Feature__Avx512 ((Gallery__Program__Feature)(9223372036854775808U))",
                      c_text)
        self.assertIn("#define Gallery__Program__Offset__Back ((Gallery__Program__Offset)-(uint32_t)2U)", c_text)
        self.assertIn("#define Gallery__Program__Offset__Prev ((Gallery__Program__Offset)(-1))", c_text)

    def test_optional_plain_enum_uses_spare_value_and_falls_back_when_full(self):
        # Quality has a spare value -> Quality? is typedef'd directly to Quality with zero struct wrapper.
        before = "enum Quality { Draft, Full }\n\n"
        workspace = self.prints(
            ["false", "true", "true", "true", "false"],
            "Quality? q = null;",
            "Console.print(q != null);",
            "Console.print((q || Quality.Draft) == Quality.Draft);",
            "q = Quality.Full;",
            "Console.print(q != null);",
            "Console.print(q == Quality.Full);",
            "Console.print(q == Quality.Draft);",
            before=before,
        )
        c_text = workspace.c("Hello.Program")
        self.assertIn("#define Hello__Program__Quality__spare__", c_text)
        self.assertNotIn("typedef struct Optional__1__Hello__Program__Quality__0", c_text)

        # All 256 values of u8 used -> no spare value -> falls back to struct Optional!
        variants = ", ".join(f"V{i} = {i}" for i in range(256))
        full_before = f"enum FullByte : u8 {{ {variants} }}\n\n"
        workspace2 = self.prints(
            ["false", "true", "true", "true"],
            "FullByte? b = null;",
            "Console.print(b != null);",
            "b = FullByte.V255;",
            "Console.print(b != null);",
            "Console.print(b == FullByte.V255);",
            "Console.print((b || FullByte.V0) == FullByte.V255);",
            before=full_before,
        )
        c_text2 = workspace2.c("Hello.Program")
        self.assertNotIn("FullByte__spare__", c_text2)
        self.assertIn("typedef struct Optional__1__Hello__Program__FullByte__0", c_text2)

    def test_data_enums_plain_and_reference_counted_with_defaults_and_named_args(self):
        before = TRACKED + (
            "enum PlainEdit {\n"
            "\tTrim(f64 start, f64 end = 10.0),\n"
            "\tGain(f64 start),\n"
            "\tReverse\n"
            "}\n\n"
            "enum ClipEdit {\n"
            "\tHold(Tracked item, i64 tag = 7),\n"
            "\tPair((i64, Tracked) both),\n"
            "\tEmpty\n"
            "}\n\n"
            "ClipEdit keep(ClipEdit e) {\n"
            "\treturn e;\n"
            "}\n\n"
        )
        workspace = self.prints(
            ["-1", "10", "-2", "20", "-3", "30", "-4"],
            "PlainEdit p1 = PlainEdit.Trim(1.0);",
            "PlainEdit p2 = PlainEdit.Trim(end = 5.0, start = 2.0);",
            "PlainEdit p3 = PlainEdit.Gain(3.0);",
            "PlainEdit p4 = PlainEdit.Reverse;",
            "ClipEdit.Hold(Tracked(1));",
            "Console.print(i64(10));",
            "var e1 = ClipEdit.Hold(Tracked(2));",
            "var e2 = keep(e1);",
            "e1 = ClipEdit.Empty;",
            "e2 = ClipEdit.Empty;",
            "Console.print(i64(20));",
            "var e3 = ClipEdit.Pair((i64(9), Tracked(3)));",
            "e3 = ClipEdit.Hold(tag = 99, item = Tracked(4));",
            "Console.print(i64(30));",
            before=before,
        )
        c_text = workspace.c("Hello.Program")
        # PlainEdit has no RC payload -> no retain/release helpers emitted.
        self.assertNotIn("PlainEdit__retain__", c_text)
        self.assertNotIn("PlainEdit__release__", c_text)
        # ClipEdit holds Tracked -> ARC helpers emitted.
        self.assertIn("ClipEdit__retain__", c_text)
        self.assertIn("ClipEdit__release__", c_text)

    def test_a_number_as_an_enum_value(self):
        no = "this enum has no value with this number"
        self.prints(["1", "7", "-5", "1", "1", no, no, "fine", no, "fine", no, "fine", no],
                    "Calls calls = Calls();", "Console.print(i64(Color(u8(1))));",
                    "Console.print(i64(Color(calls.next())));", "Console.print(i64(Signed(i8(-5))));",
                    "Console.print(calls.count);", "Console.print(i64(Plain(i64(1))));",
                    "attempt(() => { Color(u8(2)); });", "attempt(() => { Color(i64(256)); });",
                    "attempt(() => { Color(i64(7)); });", "i64 below = -1;", "u64 top = 0xFFFFFFFFFFFFFFFF;",
                    "attempt(() => { Wide(below); });", "attempt(() => { Wide(top); });",
                    "attempt(() => { Signed(u32(4294967291)); });", "attempt(() => { Signed(i64(-5)); });",
                    "attempt(() => { Plain(i32(-1)); });",
                    before="import Library.Core.Error;\nenum Color : u8 { Red = 0, Green = 1, Blue = 7 }\n"
                           "enum Wide : u64 { One = 1, Top = 0xFFFFFFFFFFFFFFFF }\n"
                           "enum Signed : i32 { Low = -5, High = 9 }\nenum Plain { First, Second }\n"
                           "class Calls {\n\tpublic i64 count = 0;\n\tpublic Calls() {}\n"
                           "\tpublic u8 next() { self.count += 1; return 7; }\n}\n"
                           "void attempt(Function<void()> body) {\n\ttry { body(); Console.print(\"fine\"); }\n"
                           "\tcatch (InvalidArgumentError error) { Console.print(error.message()); }\n}",
                    corpus="Gallery")
        color = "enum Color : u8 { Red, Green }\n"
        for declared, message in (
                ("Color made() { return Color(1); }", "2:29: error E0104: can't infer which integer type this is"),
                ('Color made() { return Color("a"); }', "2:23: error E0106: no 'Color' takes (string)"),
                ("@realtime Color made(u8 v) { return Color(v); }", "2:37: error E0136: '@raised' has effect 'throws', "
                 "forbidden here (throws), in the body of '('"),
                ("bool made(u8 v) { return @hasVariant(Color, v); }",
                 "2:26: error E0123: only a package with `native = true` can use '@hasVariant'")):
            with self.subTest(declared=declared):
                self.reports(f"Program.btrc:{message}", before=color + declared, corpus="Gallery")

    def test_a_branch_for_several_values_that_have_values(self):
        before = """enum Edit {
	Trim(i64 start, i64 end), Cut(i64 end), Undo, Name(string text), Label(i64 at, string text), Mark(string text)
}

i64 endOf(Edit edit) {
	switch (edit) {
		case Edit.Trim(_, end), Edit.Cut(end):
			end += 1;
			return end;
		case Edit.Name(_), Edit.Undo, Edit.Label(_, _), Edit.Mark(_): return 0;
	}
}

string textOf(Edit edit) {
	switch (edit) {
		case Edit.Label(_, text), Edit.Name(text), Edit.Mark(text):
			Function<void()> add = () => { text += "!"; };
			add();
			return text;
		default: return "none";
	}
}

"""
        self.prints(
            ["6", "4", "0", "0", "0", "a!", "b!", "c!", "none"],
            *(f"Console.print(endOf(Edit.{each}));" for each in (
                "Trim(2, 5)", "Cut(3)", "Undo", 'Name("a")', 'Label(1, "b")')),
            *(f"Console.print(textOf(Edit.{each}));" for each in ('Name("a")', 'Label(1, "b")', 'Mark("c")', "Undo")),
            before=before, corpus="Gallery")
        has = "has no '{}' here, and a variable of a case is in each of its values"
        for labels, message in (
                ("Edit.Cut(end), Edit.Undo", "'Edit.Undo' " + has.format("end")),
                ("Edit.Cut(_), Edit.Trim(start, _)", "'Edit.Cut' " + has.format("start")),
                ("Edit.Name(at), Edit.Label(at, _)",
                 "'at' is string in 'Edit.Name' and i64 in 'Edit.Label', and a variable has one type"),
                ("Edit.Cut(_), Edit.Cut(_)", "duplicate 'Edit.Cut'"),
                ("Edit.Label(text, text), Edit.Name(text)", "'text' is already declared in this scope")):
            with self.subTest(labels):
                found = self.program(["switch (Edit.Undo) {", f"\tcase {labels}: return;", "\tdefault: return;", "}"],
                                     before, "Gallery", {}).build().diagnostics
                self.assertEqual([each.partition(": ")[2] for each in found],
                                 [f"error {'E0111' if 'declared' in message else 'E0135'}: {message}"])

    def test_generic_switch_and_edge_case_enums_and_rc_defaults(self):
        # Covers: generic T:discrete, T:tagged, T:integer switch; i64 min enum; negative spare on i8;
        # full-range i8 struct Optional; const plain enum & unit variant; data enum holding only
        # generic RC payloads (Tuple, Optional, Vector, recursive Box<Tree>); RC default parameter;
        # and Optional<DataEnum> with || fallback + narrowing.
        pos_i8 = ", ".join(f"P{i} = {i}" for i in range(128))
        full_i8 = ", ".join(f"N{i + 128} = {i}" for i in range(-128, 128))
        before = TRACKED + (
            "enum Quality { Draft, Full }\n"
            "const Quality DEFAULT_Q = Quality.Draft;\n"
            "enum Big : i64 { Low = -9223372036854775808, High = 9223372036854775807 }\n"
            f"enum PosByte : i8 {{ {pos_i8} }}\n"
            f"enum FullSigned : i8 {{ {full_i8} }}\n"
            "class Box<T> {\n"
            "\tpublic T value;\n"
            "\tpublic Box(T value) { self.value = value; }\n"
            "}\n\n"
            "enum Tree {\n"
            "\tLeaf(Tracked? item),\n"
            "\tPair((i64, Tracked) entry),\n"
            "\tNode(Box<Tree> left, Tracked tag = Tracked(99)),\n"
            "\tEmpty\n"
            "}\n\n"
            "const Tree DEFAULT_TREE = Tree.Empty;\n\n"
            "i64 pickDiscrete<T : discrete>(T x) {\n"
            "\tswitch (x) {\n"
            "\t\tdefault: return 7;\n"
            "\t}\n"
            "}\n\n"
            "i64 pickTagged<T : tagged>(T x) {\n"
            "\tswitch (x) {\n"
            "\t\tdefault: return 8;\n"
            "\t}\n"
            "}\n\n"
            "i64 pickInt<T : integer>(T x) {\n"
            "\tswitch (x) {\n"
            "\t\tcase 0: return 10;\n"
            "\t\tdefault: return 20;\n"
            "\t}\n"
            "}\n\n"
            "i64 inspectTree(Tree? maybe) {\n"
            "\tTree t = maybe || Tree.Empty;\n"
            "\tswitch (t) {\n"
            "\t\tcase Tree.Leaf(item): return item != null ? item.id : 0;\n"
            "\t\tcase Tree.Pair(entry):\n"
            "\t\t\tvar (n, tr) = entry;\n"
            "\t\t\treturn n + tr.id;\n"
            "\t\tcase Tree.Node(left, tag):\n"
            "\t\t\treturn inspectTree(left.value) + tag.id;\n"
            "\t\tcase Tree.Empty: return 1;\n"
            "\t}\n"
            "}\n\n"
        )
        workspace = self.prints(
            ["true", "true", "true", "true", "7", "8", "10", "20", "1", "-2", "105", "-3", "-99", "1"],
            "Console.print(DEFAULT_Q == Quality.Draft);",
            "Big b = Big.Low;",
            "Console.print(b == Big.Low);",
            "PosByte? pb = null;",
            "Console.print((pb || PosByte.P0) == PosByte.P0);",
            "FullSigned? fs = FullSigned.N0;",
            "Console.print(fs == FullSigned.N0);",
            "Console.print(pickDiscrete(Quality.Full));",
            "Console.print(pickTagged(DEFAULT_TREE));",
            "Console.print(pickInt(i64(0)));",
            "Console.print(pickInt(i8(5)));",
            "Console.print(inspectTree(null));",
            "Tree.Leaf(Tracked(2));",
            "var root = Tree.Node(Box<Tree>(Tree.Pair((i64(3), Tracked(3)))));",
            "Console.print(inspectTree(root));",
            "root = Tree.Empty;",
            "Console.print(inspectTree(root));",
            before=before,
        )
        c_text = workspace.c("Hello.Program")
        # PosByte gets negative spare (-1) with no struct Optional; FullSigned falls back to struct Optional.
        self.assertIn("PosByte__spare__", c_text)
        self.assertNotIn("typedef struct Optional__1__Hello__Program__PosByte__0", c_text)
        self.assertIn("typedef struct Optional__1__Hello__Program__FullSigned__0", c_text)
        # No duplicate #define for unitVariant Tree.Empty.
        self.assertEqual(c_text.count("#define Hello__Program__Tree__Empty"), 1)


if __name__ == "__main__":
    unittest.main()
