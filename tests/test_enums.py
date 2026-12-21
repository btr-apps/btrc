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

    def test_data_enums_in_optionals_vectors_tuples_and_cross_module(self):
        kinds = (
            "public enum Quality { Draft, Full }\n"
            "public enum Edit {\n"
            "\tLabel(string text, i64 weight = 1),\n"
            "\tReverse\n"
            "}\n"
        )
        before = (
            "import Gallery.Kinds;\n\n"
            "Edit? maybeEdit(bool ok) {\n"
            "\treturn ok ? Edit.Label(\"hi\") : null;\n"
            "}\n\n"
        )
        self.prints(
            ["true", "true", "2", "true"],
            "Quality q = Quality.Full;",
            "Console.print(q == Quality.Full);",
            "var opt = maybeEdit(true);",
            "Console.print(opt != null);",
            "Vector<Edit> edits = [Edit.Label(\"a\", 2), Edit.Reverse];",
            "Console.print(edits.length);",
            "var pair = (Quality.Draft, Edit.Label(\"b\"));",
            "var (pq, _) = pair;",
            "Console.print(pq == Quality.Draft);",
            before=before,
            corpus="Gallery",
            Kinds=kinds,
        )

    def test_enum_errors(self):
        # Empty enum.
        self.reports(
            "Program.btrc:1:1: error E0122: 'Empty' needs at least one variant",
            before="enum Empty { }\n\n",
        )
        # Non-integer underlying type.
        self.reports(
            "Program.btrc:1:12: error E0103: expected an integer, found f64",
            before="enum Bad : f64 { A }\n\n",
        )
        # Out-of-range explicit and auto-incremented values.
        self.reports(
            "Program.btrc:1:22: error E0105: 256 doesn't fit in u8",
            before="enum Bad : u8 { Hi = 256 }\n\n",
        )
        self.reports(
            "Program.btrc:1:24: error E0105: -1 doesn't fit in u8",
            before="enum Bad : u8 { Neg = -1 }\n\n",
        )
        self.reports(
            "Program.btrc:1:29: error E0105: 256 doesn't fit in u8",
            before="enum Bad : u8 { Last = 255, Boom }\n\n",
        )
        # Duplicate variant names and values.
        self.reports(
            "Program.btrc:1:15: error E0111: 'A' is already declared in 'Dup'",
            before="enum Dup { A, A }\n\n",
        )
        self.reports(
            "Program.btrc:1:22: error E0111: 'B' has the same value (1) as 'A'",
            before="enum DupVal { A = 1, B = 1 }\n\n",
        )
        self.reports(
            "Program.btrc:1:26: error E0111: 'C' has the same value (2) as 'B'",
            before="enum AutoDup { A = 1, B, C = 2 }\n\n",
        )
        # Empty payload parens.
        self.reports(
            "Program.btrc:1:10: error E0122: 'Bad' needs at least one parameter",
            before="enum E { Bad() }\n\n",
        )
        # Duplicate payload variant names and duplicate parameter names.
        self.reports(
            "Program.btrc:1:19: error E0111: 'A' is already declared in 'DupData'",
            before="enum DupData { A, A(i64 x) }\n\n",
        )
        self.reports(
            "Program.btrc:1:30: error E0111: 'x' is already declared in this scope",
            before="enum DupParam { A(i64 x, i64 x) }\n\n",
        )
        # Value-type containment cycles (direct, mutual, through tuple, through optional).
        self.reports(
            "Program.btrc:1:6: error E0134: 'Direct' contains itself by value",
            before="enum Direct { Wrap(Direct x), End }\n\n",
        )
        self.reports(
            "Program.btrc:1:6: error E0134: 'ViaTuple' contains itself by value",
            before="enum ViaTuple { Wrap((i64, ViaTuple) p), End }\n\n",
        )
        self.reports(
            "Program.btrc:1:6: error E0134: 'ViaOpt' contains itself by value",
            before="enum ViaOpt { Wrap(ViaOpt? x), End }\n\n",
        )
        # Plain enum is not an integer; bare enum name is not a variable; static vs instance field access.
        self.reports(
            "Program.btrc:4:17: error E0103: expected i32, found Quality",
            "i32 x = Quality.Draft;",
            before="enum Quality { Draft, Full }\n\n",
        )
        self.reports(
            "Program.btrc:4:16: error E0101: 'Quality' is a type, not a variable",
            "Console.print(Quality);",
            before="enum Quality { Draft, Full }\n\n",
        )
        self.reports(
            "Program.btrc:6:15: error E0101: 'pitch' is a field of an object, not of 'Note' itself",
            "var x = Note.pitch;",
            before="class Note {\n\tpublic i64 pitch = 1;\n}\n\n",
        )
        self.reports(
            "Program.btrc:4:9: error E0108: '=' needs an expression that can be assigned to",
            "Quality.Draft = Quality.Full;",
            before="enum Quality { Draft, Full }\n\n",
        )


if __name__ == "__main__":
    unittest.main()
