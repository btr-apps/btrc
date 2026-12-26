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

    def test_exhaustive_switch_on_data_enums_plain_enums_and_integers(self):
        const_mod = "public const i64 SPECIAL = 10;\n"
        before = (
            "import Hello.Consts;\n\n"
            "enum Quality { Draft, Full }\n"
            "enum Offset : i8 { Back = -2, Zero = 0, Forward = 2 }\n"
            "enum Feature : u64 { Avx512 = 0x8000000000000000, Neon = 1 }\n"
            "enum Edit { Trim(f64 start, f64 end = 5.0), Gain(f64 decibels), Reverse }\n\n"
            "f64 cost(Edit edit) {\n"
            "\tswitch (edit) {\n"
            "\t\tcase Edit.Trim(start, end):\n"
            "\t\t\tvar span = end - start;\n"
            "\t\t\treturn span;\n"
            "\t\tcase Edit.Gain(decibels): return decibels;\n"
            "\t\tcase Edit.Reverse: return 1;\n"
            "\t}\n"
            "}\n\n"
            "i64 rank(Quality q) {\n"
            "\tswitch (q) {\n"
            "\t\tcase Quality.Draft: return 10;\n"
            "\t\tcase Quality.Full: return 20;\n"
            "\t}\n"
            "}\n\n"
            "i64 offsetCode(Offset o) {\n"
            "\tswitch (o) {\n"
            "\t\tcase Offset.Back: return -2;\n"
            "\t\tdefault: return 1;\n"
            "\t}\n"
            "}\n\n"
            "i64 featureBits(Feature f) {\n"
            "\tswitch (f) {\n"
            "\t\tcase Feature.Avx512: return 512;\n"
            "\t\tcase Feature.Neon: return 128;\n"
            "\t}\n"
            "}\n\n"
            "i64 classify(i64 n) {\n"
            "\tswitch (n) {\n"
            "\t\tcase -1: return 100;\n"
            "\t\tcase 0: return 200;\n"
            "\t\tcase SPECIAL: return 300;\n"
            "\t\tdefault: return 400;\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(
            ["4", "2.5", "1", "10", "20", "-2", "1", "512", "128", "100", "200", "300", "400", "99"],
            "Console.print(cost(Edit.Trim(1.0)));",
            "Console.print(cost(Edit.Gain(2.5)));",
            "Console.print(cost(Edit.Reverse));",
            "Console.print(rank(Quality.Draft));",
            "Console.print(rank(Quality.Full));",
            "Console.print(offsetCode(Offset.Back));",
            "Console.print(offsetCode(Offset.Forward));",
            "Console.print(featureBits(Feature.Avx512));",
            "Console.print(featureBits(Feature.Neon));",
            "Console.print(classify(-1));",
            "Console.print(classify(0));",
            "Console.print(classify(10));",
            "Console.print(classify(7));",
            # A branch that ends with `break` doesn't go on into the next one.
            "i64 out = 99;",
            "switch (Quality.Draft) {",
            "\tcase Quality.Draft: break;",
            "\tcase Quality.Full:",
            "\t\tout = 1;",
            "}",
            "Console.print(out);",
            before=before,
            Consts=const_mod,
        )

    def test_switch_arc_cleanup_nested_switch_loops_and_narrowing(self):
        before = TRACKED + (
            "enum Inner { Hit(Tracked t), Miss }\n"
            "enum Outer { Wrap(Inner inner, Tracked extra), Empty }\n"
            "enum Quality { Draft, Full }\n\n"
            "Outer makeOuter(i64 a, i64 b) {\n"
            "\treturn Outer.Wrap(Inner.Hit(Tracked(a)), Tracked(b));\n"
            "}\n\n"
            "i64 earlyReturn() {\n"
            "\tswitch (makeOuter(1, 2)) {\n"
            "\t\tcase Outer.Wrap(inner, _):\n"
            "\t\t\tswitch (inner) {\n"
            "\t\t\t\tcase Inner.Hit(t): return t.id;\n"
            "\t\t\t\tcase Inner.Miss: return 0;\n"
            "\t\t\t}\n"
            "\t\tcase Outer.Empty: return -1;\n"
            "\t}\n"
            "}\n\n"
            "void loopSwitch() {\n"
            "\ti64 i = 0;\n"
            "\twhile (i < 2) {\n"
            "\t\tvar loopObj = Tracked(10 + i);\n"
            "\t\ti += 1;\n"
            "\t\tswitch (makeOuter(20 + i, 30 + i)) {\n"
            "\t\t\tcase Outer.Wrap(inner, extra):\n"
            "\t\t\t\tif (i == 1) {\n"
            "\t\t\t\t\tcontinue;\n"
            "\t\t\t\t}\n"
            "\t\t\t\tswitch (inner) {\n"
            "\t\t\t\t\tcase Inner.Hit(t):\n"
            "\t\t\t\t\t\tConsole.print(t.id);\n"
            "\t\t\t\t\t\tbreak;\n"
            "\t\t\t\t\tcase Inner.Miss:\n"
            "\t\t\t\t\t\tbreak;\n"
            "\t\t\t\t}\n"
            "\t\t\t\tConsole.print(extra.id);\n"
            "\t\t\tcase Outer.Empty:\n"
            "\t\t\t\tbreak;\n"
            "\t\t}\n"
            "\t\tConsole.print(loopObj.id);\n"
            "\t}\n"
            "}\n\n"
            "i64 narrowedAfterSwitch(Quality q) {\n"
            "\tTracked? chosen = null;\n"
            "\tswitch (q) {\n"
            "\t\tcase Quality.Draft: chosen = Tracked(50);\n"
            "\t\tcase Quality.Full: chosen = Tracked(60);\n"
            "\t}\n"
            "\treturn chosen.id;\n"
            "}\n\n"
        )
        # earlyReturn: Tracked(1) and Tracked(2) both released before returning 1.
        # loopSwitch iter 1 (i=1): continue releases extra(31), inner(21), temp outer, loopObj(10)!
        # loopSwitch iter 2 (i=2): inner break exits inner switch only; prints 22, 32, releases temp outer & extras, prints 11, releases loopObj(11).
        # narrowedAfterSwitch: assigns Tracked(60), returns 60, releases 60.
        self.prints(
            ["-2", "-1", "1", "-31", "-21", "-10", "22", "32", "-22", "-32", "11", "-11", "-60", "60"],
            "Console.print(earlyReturn());",
            "loopSwitch();",
            "Console.print(narrowedAfterSwitch(Quality.Full));",
            before=before,
        )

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

    def test_the_value_with_a_number_or_null(self):
        self.prints(["true true true", "true true", "true true true", "true true", "7 1", "5 6", "true true"],
                    "Source source = Source();", "u64 top = 0xFFFFFFFFFFFFFFFF;", "i8 small = -5;",
                    'Console.print(f"{Color.of(1) == Color.Green} {Color.of(2) == null} {Color.of(-1) == null}");',
                    # A number that would be a value's after it is cut off.
                    'Console.print(f"{Color.of(0x101) == null} {Color.of(0x100000007) == null}");',
                    'Console.print(f"{Signed.of(-5) == Signed.Low} {Signed.of(small) == Signed.Low} '
                    '{Signed.of(4294967291) == null}");',
                    'Console.print(f"{Wide.of(top) == Wide.Top} {Wide.of(-1) == null}");',
                    "Color found = Color.of(source.next()) || Color.Red;",
                    'Console.print(f"{i64(found)} {source.count}");',
                    'Console.print(f"{Box.of(5).value} {Box.of(6).value}");',
                    'Console.print(f"{known<Color>(7) == Color.Blue} {known<Signed>(7) == null}");',
                    before="enum Color : u8 { Red = 0, Green = 1, Blue = 7 }\n"
                           "enum Wide : u64 { One = 1, Top = 0xFFFFFFFFFFFFFFFF }\n"
                           "enum Signed : i32 { Low = -5, High = 9 }\n"
                           "class Source {\n\tpublic i64 count = 0;\n\tpublic Source() {}\n"
                           "\tpublic u8 next() { self.count += 1; return 7; }\n}\n"
                           "class Box {\n\tpublic const i64 value;\n\tBox(i64 value) { self.value = value; }\n"
                           "\tpublic static Box of(i64 value) { return Box(value); }\n}\n"
                           "@realtime T? known<T : discrete>(u8 number) { return T.of(number); }",
                    corpus="Gallery")

    def test_a_list_can_end_with_a_comma(self):
        self.prints(["3", "2", "5", "7", "2", "1"], "Vector<i64> list = [1, 2, 3,];", "Console.print(list.length);",
                    'Map<string, i64> plays = {"kick": 1, "snare": 2,};', "Console.print(plays.length);",
                    "Console.print(sum(2, 3,));", "Console.print(first<i64, bool,>(7, true,));",
                    "Console.print(i64(Shade.Light));", "Console.print(size(Edit.Trim(1, 2,)));",
                    before="enum Shade : u8 { Dark, Grey, Light, }\nenum Edit { Trim(i64 start, i64 end,), Reverse, }\n"
                           "i64 sum(i64 a, i64 b,) { return a + b; }\nA first<A, B,>(A a, B b,) { return a; }\n"
                           "i64 size(Edit edit) {\n\tswitch (edit) {\n"
                           "\t\tcase Edit.Trim(start, end,): return end - start;\n"
                           "\t\tcase Edit.Reverse: return 0;\n\t}\n}", corpus="Gallery")
        for wrong, message in (("Vector<i64> list = [,];", "2:22: error E0001: expected an expression, found ','"),
                               ("Vector<i64> list = [1,,];", "2:24: error E0001: expected an expression, found ','"),
                               ("sum(1,;", "2:8: error E0001: expected an expression, found ';'")):
            with self.subTest(wrong=wrong):
                self.reports(f"Program.btrc:{message}", wrong, before="", corpus="Gallery")
        self.reports("Program.btrc:2:23: error E0001: expected an implemented, found '{'",
                     before="interface A { }\nclass B implements A, { }")

    def test_a_branch_for_several_values(self):
        before = (
            "const i64 TWO = 2;\n"
            "enum Color { Red, Green, Blue }\n"
            "enum Edit { Trim(f64 by), Cut, Undo, Redo }\n\n"
            "i64 color(Color of) {\n"
            "\tswitch (of) {\n"
            "\t\tcase Color.Red, Color.Green: return 1;\n"
            "\t\tcase Color.Blue: return 2;\n"
            "\t}\n"
            "}\n\n"
            "i64 edit(Edit of) {\n"
            "\tswitch (of) {\n"
            "\t\tcase Edit.Trim(by): return 1;\n"
            "\t\tcase Edit.Undo, Edit.Cut, Edit.Redo:\n"
            "\t\t\ti64 made = 2;\n"
            "\t\t\treturn made;\n"
            "\t}\n"
            "}\n\n"
            "i64 number(i64 of) {\n"
            "\tswitch (of) {\n"
            "\t\tcase 1, TWO, -3, 'a': return 1;\n"
            "\t\tdefault: return 2;\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(
            ["1", "1", "2", "1", "2", "2", "2", "1", "1", "1", "1", "2"],
            *[f"Console.print(color(Color.{each}));" for each in ("Red", "Green", "Blue")],
            *[f"Console.print(edit(Edit.{each}));" for each in ("Trim(1.0)", "Cut", "Undo", "Redo")],
            *[f"Console.print(number({each}));" for each in (1, 2, -3, 97, 4)],
            before=before,
        )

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

    def test_a_switch_over_a_string_with_constants(self):
        """A constant that is a text in quotes, of the module or of another one."""
        names = 'public const string PNG = "image/png";\nconst string CAFE = "caf\\u{e9}";\n'
        before = """import Gallery.Names;

const string GIF = "image/gif";
i64 kindOf(string name) {
	switch (name) {
		case PNG, GIF: return 1;
		case "text/plain", "text": return 2;
		case CAFE: return 3;
		default: return 0;
	}
}

"""
        self.prints(["1 1 2 2 3 0"], 'Console.print(f"{kindOf("image/png")} {kindOf(GIF)} {kindOf("text/plain")} '
                                     '{kindOf("text")} {kindOf("café")} {kindOf("PNG")}");', before=before, corpus="Gallery",
                    Names=names)
        for label, message, column in (('PNG, "image/png"', 'duplicate value "image/png"', 13), ('SAME, PNG', 'duplicate value "image/png"', 14),
                                       ("later", "branch value must be a text in quotes", 8)):
            with self.subTest(label):
                self.reports(f"Program.btrc:7:{column}: error E0135: {message}", 'string later = "a";',
                             'switch ("a") {', f"\tcase {label}: return;", "\tdefault: return;", "}", Names=names, corpus="Gallery",
                             before='import Gallery.Names;\nconst string SAME = PNG;\n\n')

    def test_a_switch_over_a_string(self):
        before = """string kindOf(string name) {
	switch (name) {
		case "png", "jpeg", "gif": return "image";
		case "": return "nothing";
		case "caf\\u{e9}": return "place";
		case "htm", "html": { string kind = "page"; return kind; }
		default: return f"unknown {name}";
	}
}

class Track {
	public string title;
	public Track(string title) { self.title = title; }
	public string name() { return f"{self.title}g"; }
}

"""
        self.prints(
            ["image", "image", "image", "nothing", "place", "page", "page", "unknown pngx", "unknown gi", "made", "1",
             "2", "out", "field"],
            *(f'Console.print(kindOf("{each}"));' for each in (
                "png", "jpeg", "gif", "", "café", "htm", "html", "pngx", "gi")),
            'switch (Track("pn").name()) { case "png": Console.print("made"); default: Console.print("wrong"); }',
            'for each in ["a", "b", "c", "d"] {',
            '\tswitch (each) {',
            '\t\tcase "a": Console.print(i64(1));',
            '\t\tcase "b": switch (each + "b") { case "b": Console.print("wrong"); case "bb": Console.print(i64(2)); default: break; }',
            '\t\tcase "c": finish(); return;',
            '\t\tdefault: Console.print("wrong");',
            "\t}",
            "}",
            before=before + """void finish() {
	Track track = Track("x");
	Console.print("out");
	switch (track.title) {
		case "x": track.title = "y"; Console.print("field");
		default: Console.print("wrong");
	}
}

""", corpus="Gallery")
        for why, first, second in (
                ('E0135: duplicate value "png"', '"png"', '"png"'), ('E0135: duplicate value "A"', '"A"', '"\\u{41}"'),
                ('E0135: duplicate value "jpeg"', '"jpeg"', "NAME"),
                ("E0135: branch value must be a text in quotes", '"png"', 'f"{NAME}"'),
                ("E0103: expected string, found i64", '"png"', "i64(3)")):
            with self.subTest(second=second):
                self.reports(f"Program.btrc:6:8: error {why}", "switch (NAME) {", f"\tcase {first}: break;",
                             f"\tcase {second}: break;", "\tdefault: break;", "}",
                             before='const string NAME = "jpeg";\n\n', corpus="Gallery")
        self.reports("Program.btrc:4:2: error E0135: 'switch' on string needs a default", 'switch ("png") {',
                     '\tcase "png": break;', "}", before="\n\n", corpus="Gallery")

    def test_switch_errors(self):
        before = (
            "const i64 LIMIT = 10;\n"
            "enum Quality { Draft, Full }\n"
            "enum Other { One, Two }\n"
            "enum Edit { Trim(f64 start, f64 end), Reverse }\n\n"
        )
        # Missing variant.
        self.reports(
            "Program.btrc:7:2: error E0135: missing: 'Quality.Full'",
            "switch (Quality.Draft) {",
            "\tcase Quality.Draft: Console.print(i64(1));",
            "}",
            before=before,
        )
        # Duplicate variant.
        self.reports(
            "Program.btrc:9:8: error E0135: duplicate 'Quality.Draft'",
            "switch (Quality.Draft) {",
            "\tcase Quality.Draft: Console.print(i64(1));",
            "\tcase Quality.Draft: Console.print(i64(2));",
            "\tcase Quality.Full: Console.print(i64(3));",
            "}",
            before=before,
        )
        # Redundant default when all variants covered.
        self.reports(
            "Program.btrc:10:3: error E0135: default branch is unreachable: all of 'Quality' are handled",
            "switch (Quality.Draft) {",
            "\tcase Quality.Draft: Console.print(i64(1));",
            "\tcase Quality.Full: Console.print(i64(2));",
            "\tdefault: Console.print(i64(3));",
            "}",
            before=before,
        )
        # The same variant twice in one branch, and one that no branch has.
        self.reports(
            "Program.btrc:8:23: error E0135: duplicate 'Quality.Draft'",
            "switch (Quality.Draft) {",
            "\tcase Quality.Draft, Quality.Draft: Console.print(i64(1));",
            "\tcase Quality.Full: Console.print(i64(3));",
            "}",
            before=before,
        )
        # A branch without code that another follows: it would do nothing, where C goes on into the next one.
        for first in ("case Quality.Draft:", "default:"):
            self.reports(
                f"Program.btrc:8:3: error E0135: this '{first.rstrip(':').split()[0]}' has no code, and doesn't go on "
                "into the next one: list its value with the next one's, or write 'break'",
                "switch (Quality.Draft) {",
                f"\t{first}",
                "\tcase Quality.Full: Console.print(i64(3));",
                "}",
                before=before,
            )
        # Duplicate default.
        self.reports(
            "Program.btrc:9:3: error E0135: duplicate default branch",
            "switch (i64(1)) {",
            "\tdefault: Console.print(i64(1));",
            "\tdefault: Console.print(i64(2));",
            "}",
            before=before,
        )
        # Integer switch missing default.
        self.reports(
            "Program.btrc:7:2: error E0135: 'switch' on i64 needs a default",
            "switch (i64(1)) {",
            "\tcase 1: Console.print(i64(1));",
            "}",
            before=before,
        )
        # Duplicate integer value (const LIMIT == 10 and literal 10).
        self.reports(
            "Program.btrc:9:8: error E0135: duplicate value 10",
            "switch (i64(1)) {",
            "\tcase LIMIT: Console.print(i64(1));",
            "\tcase 10: Console.print(i64(2));",
            "\tdefault: Console.print(i64(3));",
            "}",
            before=before,
        )
        # Non-constant local variable in case.
        self.reports(
            "Program.btrc:9:8: error E0135: branch value must be an integer constant",
            "i64 x = 5;",
            "switch (i64(1)) {",
            "\tcase x: Console.print(i64(1));",
            "\tdefault: Console.print(i64(2));",
            "}",
            before=before,
        )
        # Non-foldable constant / float narrow / character & alias duplicate checks.
        self.reports(
            "Program.btrc:8:8: error E0135: branch value must be an integer constant",
            "switch (i64(1)) {",
            "\tcase i64(f64(1.5)): Console.print(i64(1));",
            "\tdefault: Console.print(i64(2));",
            "}",
            before=before,
        )
        self.reports(
            "Program.btrc:9:8: error E0135: duplicate value 97",
            "switch (u8(97)) {",
            "\tcase 'a': Console.print(i64(1));",
            "\tcase 97: Console.print(i64(2));",
            "\tdefault: Console.print(i64(3));",
            "}",
            before=before,
        )
        self.reports(
            "Program.btrc:7:8: error E0135: duplicate value 10",
            "switch (i64(1)) {",
            "\tcase LIMIT: Console.print(i64(1));",
            "\tcase ALIAS: Console.print(i64(2));",
            "\tdefault: Console.print(i64(3));",
            "}",
            before="const i64 LIMIT = 10;\nconst i64 ALIAS = LIMIT;\n\n",
        )
        self.reports(
            "Program.btrc:1:1: error E0122: 'abstract' can't go on 'Quality'",
            before="abstract enum Quality { Draft, Full }\n\n",
        )
        # Duplicate variant when payload precedes unit reports on the second (duplicate) variant.
        self.reports(
            "Program.btrc:1:25: error E0111: 'A' is already declared in 'DupRev'",
            before="enum DupRev { A(i64 x), A }\n\n",
        )
        # Out-of-range case literal for u8.
        self.reports(
            "Program.btrc:8:8: error E0105: 256 doesn't fit in u8",
            "switch (u8(1)) {",
            "\tcase 256: Console.print(i64(1));",
            "\tdefault: Console.print(i64(2));",
            "}",
            before=before,
        )
        # Wrong enum type in case.
        self.reports(
            "Program.btrc:8:8: error E0103: expected Quality, found Other",
            "switch (Quality.Draft) {",
            "\tcase Other.One: Console.print(i64(1));",
            "\tdefault: Console.print(i64(2));",
            "}",
            before=before,
        )
        # Wrong payload binding count.
        self.reports(
            "Program.btrc:8:8: error E0103: expected 2 bindings, found 1",
            "switch (Edit.Reverse) {",
            "\tcase Edit.Trim(only): Console.print(only);",
            "\tcase Edit.Reverse: Console.print(i64(0));",
            "}",
            before=before,
        )
        # Missing payload parens on payload variant.
        self.reports(
            "Program.btrc:8:13: error E0101: 'Trim' is a function of 'Edit', not a field",
            "switch (Edit.Reverse) {",
            "\tcase Edit.Trim: Console.print(i64(1));",
            "\tcase Edit.Reverse: Console.print(i64(0));",
            "}",
            before=before,
        )
        # Switch arm with break does not satisfy function return (E0109).
        self.reports(
            "Program.btrc:6:5: error E0109: 'bad' returns i64, but it can reach its end without returning",
            before=before + (
                "i64 bad(Quality q) {\n"
                "\tswitch (q) {\n"
                "\t\tcase Quality.Draft: break;\n"
                "\t\tcase Quality.Full: return 2;\n"
                "\t}\n"
                "}\n\n"
            ),
        )
        # continue inside switch outside loop fails E0117.
        self.reports(
            "Program.btrc:8:23: error E0117: 'continue' is only for the body of a loop",
            "switch (Quality.Draft) {",
            "\tcase Quality.Draft: continue;",
            "\tcase Quality.Full: Console.print(i64(1));",
            "}",
            before=before,
        )
        # Unchecked optional enum in switch fails E0119.
        self.reports(
            "Program.btrc:8:10: error E0119: this may have no value: check it with `!= null` first",
            "Quality? opt = null;",
            "switch (opt) {",
            "\tcase Quality.Draft: Console.print(i64(1));",
            "\tcase Quality.Full: Console.print(i64(2));",
            "}",
            before=before,
        )
        # Un-narrowed variable after one arm assigns null fails E0119.
        self.reports(
            "Program.btrc:12:16: error E0119: this may have no value: check it with `!= null` first",
            "i64? maybe = 5;",
            "switch (Quality.Draft) {",
            "\tcase Quality.Draft: maybe = null;",
            "\tcase Quality.Full: Console.print(maybe);",
            "}",
            "Console.print(maybe);",
            before=before,
        )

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

    def test_mutual_value_cycles_are_rejected(self):
        workspace = self.workspace()
        workspace.main(before="enum A { ToB(B b), EndA }\nenum B { ToA(A a), EndB }\n\n")
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:1:6: error E0134: 'A' contains itself by value",
            "Program.btrc:2:6: error E0134: 'B' contains itself by value",
        ])
        indirect = self.workspace()
        indirect.main(before="enum X { Next(Y? y), EndX }\nenum Y { Back((i64, X) p), EndY }\n\n")
        self.assertEqual(indirect.build().diagnostics, [
            "Program.btrc:1:6: error E0134: 'X' contains itself by value",
            "Program.btrc:2:6: error E0134: 'Y' contains itself by value",
        ])

    def test_else_if_chains_and_enum_to_int(self):
        before = """enum Tag : u8 { A = 1, B = 7, C = 42 }
enum SignedTag : i8 { Neg = -5, Zero = 0, Pos = 9 }

i64 classify(i64? x) {
	if (x == null) {
		return 0;
	} else if (x < 0) {
		return -1;
	} else if (x == 0) {
		return 10;
	} else {
		return x * 2;
	}
}
"""
        self.prints(
            ["0", "-1", "10", "14", "42", "7", "-5", "9"],
            "Console.print(classify(null));",
            "Console.print(classify(-5));",
            "Console.print(classify(0));",
            "Console.print(classify(7));",
            "Console.print(i32(Tag.C));",
            "Console.print(u8(Tag.B));",
            "Console.print(i64(SignedTag.Neg));",
            "Console.print(i32(SignedTag.Pos));",
            before=before,
        )


if __name__ == "__main__":
    unittest.main()
