"""Named and default arguments on functions, methods, constructors, generics and optional calls.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case
from manifests import manifest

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


class Arguments(Case):
    def test_named_and_default_arguments_across_functions_methods_constructors_and_generics(self):
        before = (
            NOTE
            + "const i64 TOP = 100;\n\n"
            "i64 clampLevel(i64 value, i64 low = 0, i64 high = TOP) {\n"
            "\tif (value < low) { return low; }\n"
            "\tif (value > high) { return high; }\n"
            "\treturn value;\n"
            "}\n\n"
            "i64 pairSum<T : number>(T first, T second) {\n"
            "\treturn i64(first) * 10 + i64(second);\n"
            "}\n\n"
            "T withFallback<T>(T primary, T? extra = null) {\n"
            "\treturn extra || primary;\n"
            "}\n\n"
            "Note wrapNote(Note inner) {\n"
            "\treturn Note(inner.value + 1);\n"
            "}\n\n"
            "i64 useNote(Note item = wrapNote(Note(10))) {\n"
            "\treturn item.value;\n"
            "}\n\n"
            "string formatLabel(string tag = f\"v{i64(1) + 1}\") {\n"
            "\treturn tag;\n"
            "}\n\n"
            "interface IPlay {\n"
            "\ti64 play(i64 speed = 1, i64 volume = 10);\n"
            "}\n\n"
            "abstract class BasePlayer {\n"
            "\tpublic i64 gain;\n\n"
            "\tpublic BasePlayer(i64 gain = 5) {\n"
            "\t\tself.gain = gain;\n"
            "\t}\n\n"
            "\tpublic abstract i64 boost(i64 amount = 2);\n\n"
            "\tpublic i64 basePlay(i64 speed = 1, i64 volume = 10) {\n"
            "\t\treturn self.gain * speed + volume;\n"
            "\t}\n"
            "}\n\n"
            "class Player extends BasePlayer implements IPlay {\n"
            "\tpublic Player(i64 gain = 5) {\n"
            "\t\tsuper(gain = gain);\n"
            "\t}\n\n"
            "\tpublic override i64 boost(i64 amount) {\n"
            "\t\treturn self.gain + amount;\n"
            "\t}\n\n"
            "\tpublic i64 play(i64 speed = 1, i64 volume = 10) {\n"
            "\t\treturn super.basePlay(volume = volume, speed = speed);\n"
            "\t}\n\n"
            "\tpublic static i64 mix(i64 a, i64 b = 2) {\n"
            "\t\treturn a * 100 + b;\n"
            "\t}\n"
            "}\n\n"
            "class DefaultChild extends BasePlayer {\n"
            "\tpublic DefaultChild() {}\n"
            "\tpublic override i64 boost(i64 amount) {\n"
            "\t\treturn self.gain * amount;\n"
            "\t}\n"
            "}\n\n"
            "Player? maybePlayer(bool present) {\n"
            "\treturn present ? Player(gain = 3) : null;\n"
            "}\n\n"
        )
        self.prints(
            ["100", "150", "120", "10", "50", "12", "7", "9", "50", "-50", "-10", "11", "-11", "v2",
             "15", "20", "35", "15", "7", "10", "23", "23", "-1", "402", "409", "0", "0", "0"],
            "Console.print(clampLevel(150));",
            "Console.print(clampLevel(150, high = 200));",
            "Console.print(clampLevel(high = 120, value = 150));",
            "Console.print(clampLevel(5, low = 10));",
            "Console.print(clampLevel(50, 10, 60));",
            "Console.print(pairSum(second = 2, first = i64(1)));",
            "i64 r1 = withFallback(7);",
            "Console.print(r1);",
            "Console.print(withFallback(i64(7), extra = 9));",
            "Console.print(withFallback(Note(50)).value);",
            "Console.print(useNote());",
            "Console.print(formatLabel());",
            "Player p = Player();",
            "Console.print(p.play());",
            "Console.print(p.play(volume = 15));",
            "Console.print(p.play(volume = 20, speed = 3));",
            "IPlay ip = p;",
            "Console.print(ip.play());",
            "BasePlayer bp = p;",
            "Console.print(bp.boost());",
            "BasePlayer dc = DefaultChild();",
            "Console.print(dc.boost());",
            "Player? mp = maybePlayer(true);",
            "if (mp != null) {",
            "\tConsole.print(mp.play(volume = 20));",
            "}",
            "Console.print(maybePlayer(true)?.play(volume = 20) || -1);",
            "Console.print(maybePlayer(false)?.play(volume = 20) || -1);",
            "Console.print(Player.mix(4));",
            "Console.print(Player.mix(b = 9, a = 4));",
            "Vector<i64> v1 = Vector<i64>();",
            "Vector<i64> v2 = Vector<i64>(capacity = 16);",
            "Map<string, i64> m1 = Map<string, i64>();",
            "Console.print(v1.length);",
            "Console.print(v2.length);",
            "Console.print(m1.length);",
            before=before, corpus="Gallery")

    def test_editing_a_default_expression_does_not_recompile_callers(self):
        # Default expressions compile into helpers in the declaring module, so changing `0` to `42`
        # leaves the caller's generated C byte-identical and skips recompiling the caller.
        workspace = self.workspace("Hello")
        lib = "public i64 pick(i64 value = 0) {\n\treturn value;\n}\n"
        workspace.write("Lib.btrc", lib)
        workspace.main("Console.print(pick());", before="import Hello.Lib;\n\n")
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])
        self.assertEqual(workspace.output(first), ["0"])
        caller_c_before = workspace.c("Hello.Program")

        workspace.write("Lib.btrc", lib.replace("= 0", "= 42"))
        second = workspace.build()
        self.assertEqual(second.diagnostics, [])
        self.assertEqual(workspace.output(second), ["42"])
        self.assertEqual(workspace.c("Hello.Program"), caller_c_before)
        self.assertNotIn("check Hello.Program.main", second.ran())
        self.assertNotIn("compile Hello.Program", second.ran())

    def test_renaming_a_parameter_rechecks_named_callers_only(self):
        workspace = self.workspace("Hello")
        lib = "public i64 pick(i64 value = 0) {\n\treturn value;\n}\n"
        workspace.write("Lib.btrc", lib)
        workspace.write("Pos.btrc", "import Hello.Lib;\n\npublic i64 pos() {\n\treturn pick(5);\n}\n")
        workspace.main("Console.print(pick(value = 7));", before="import Hello.Lib;\nimport Hello.Pos;\n\n")
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])

        workspace.write("Lib.btrc", "public i64 pick(i64 amount = 0) {\n\treturn amount;\n}\n")
        second = workspace.build()
        self.assertEqual(second.diagnostics, ["Program.btrc:5:21: error E0103: 'pick' has no parameter 'value'"])
        self.assertIn("check Hello.Program.main", second.ran())
        self.assertNotIn("check Hello.Pos.pos", second.ran())

    def test_native_declaration_cannot_have_default_values(self):
        workspace = self.workspace("Hello")
        workspace.write("btrc.toml", manifest("Hello", native=True))
        workspace.main("Console.print(true);", before="@native i64 f(i64 x = 5);\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics,
                         ["Program.btrc:1:13: error E0103: 'f' can't declare default values with '@native'"])

    def test_named_and_default_argument_misuses_are_reported(self):
        fn = "i64 clamp(i64 value, i64 low = 0, i64 high = 100) {\n\treturn value + low + high;\n}\n\n"
        for expected, before, line in (
                ("Program.btrc:1:5: error E0103: parameter 'b' needs a default value because an earlier parameter "
                 "has one",
                 "i64 bad(i64 a = 0, i64 b) {\n\treturn a + b;\n}\n\n", "Console.print(true);"),
                ("Program.btrc:3:23: error E0101: a default value can't use 'self'",
                 "class A {\n\tpublic i64 x = 1;\n\tpublic i64 f(i64 a = self.x) {\n\t\treturn a;\n\t}\n}\n\n",
                 "Console.print(true);"),
                ("Program.btrc:1:24: error E0101: a default value can't use 'a'",
                 "i64 bad(i64 a, i64 b = a) {\n\treturn a + b;\n}\n\n", "Console.print(true);"),
                ("Program.btrc:5:22: error E0103: 'clamp' can't declare default values when overriding",
                 "class A {\n\tpublic i64 clamp(i64 x = 0) { return x; }\n}\n"
                 "class B extends A {\n\tpublic override i64 clamp(i64 x = 1) { return x; }\n}\n\n",
                 "Console.print(true);"),
                ("Program.btrc:6:25: error E0103: 'clamp' has no parameter 'nope'",
                 fn, "Console.print(clamp(1, nope = 2));"),
                ("Program.btrc:6:25: error E0103: argument for 'value' is already given",
                 fn, "Console.print(clamp(1, value = 2));"),
                ("Program.btrc:6:31: error E0103: positional argument can't follow a named argument",
                 fn, "Console.print(clamp(low = 1, 2));"),
                ("Program.btrc:6:16: error E0103: 'clamp' needs an argument for 'value'",
                 fn, "Console.print(clamp(high = 10));"),
                ("Program.btrc:6:16: error E0103: 'clamp' takes at least 1 argument, not 0",
                 fn, "Console.print(clamp());"),
                ("Program.btrc:6:16: error E0103: 'clamp' takes at most 3 arguments, not 4",
                 fn, "Console.print(clamp(1, 2, 3, 4));"),
                ("Program.btrc:2:20: error E0103: named arguments are only for function calls",
                 "", "Console.print(i32(x = 5));"),
                ("Program.btrc:7:30: error E0119: this may have no value: check it with `!= null` first",
                 fn, "i64? opt = null;\n\tConsole.print(clamp(value = opt));")):
            with self.subTest(expected):
                self.reports(expected, line, before=before)


if __name__ == "__main__":
    unittest.main()
