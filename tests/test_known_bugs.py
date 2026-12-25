"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import subprocess
import sys
import unittest

from test_build import ROOT, Workspace
from test_language import Case

# A function that calls itself with a bigger type each time: every instance of it needs another.
GROW = ("class Crate<T> {\n\tpublic T value;\n\n\tpublic Crate(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
        "i64 grow<U>(U a, i64 left) {\n\tif (left == 0) {\n\t\treturn 0;\n\t}\n"
        "\treturn 1 + grow<Crate<U>>(Crate<U>(a), left - 1);\n}\n\n")

class KnownBugs(Case):
    @unittest.expectedFailure  # guard reads past the last instruction after the script has returned
    def test_a_script_that_returns_near_its_instruction_limit(self):
        workspace = self.workspace()
        workspace.write("btrc.toml", '[package]\nname = "Hello"\nstdlib = ["Library.Core", "Library.Scripting"]\n')
        workspace.main("ScriptEngine engine = ScriptEngine(ScriptPermissions.strict(64, 8, 100));",
                       'Console.print(engine.eval("42").asInt());', before="import Library.Scripting.{Engine, Permissions};\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["42"])

    @unittest.expectedFailure  # scanning a host list with no script references exhausts the third call's budget
    def test_a_host_list_without_script_references_costs_no_search(self):
        workspace = self.workspace()
        workspace.write("btrc.toml", '[package]\nname = "Hello"\nstdlib = ["Library.Core", "Library.Scripting"]\n')
        workspace.main("ScriptPermissions policy = ScriptPermissions.standard();", "policy.maxInstructions = 20000;",
                       "ScriptEngine engine = ScriptEngine(policy);", "Vector<ScriptValue> numbers = [];",
                       "numbers.resize(400000, ScriptValue.ofInt(0));", 'engine.setGlobal("numbers", ScriptValue.ofList(numbers));',
                       'engine.eval("fn frame() { return len(range(4200)); }");',
                       'for (i64 i = 0; i < 3; i += 1) { Console.print(engine.call("frame", []).asInt()); }',
                       before="import Library.Scripting.{Engine, Permissions, Value};\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["4200"] * 3)

    @unittest.expectedFailure  # the build never ends: it makes one instance after another
    def test_a_function_that_needs_itself_for_a_bigger_type_each_time_is_reported(self):
        workspace = Workspace(self)
        workspace.main("Console.print(grow<i64>(1, 3));", before=GROW)
        # In a process of its own, so that the test ends when the build doesn't.
        process = subprocess.run([sys.executable, "-B", "-m", "btrc", "build", str(workspace.package), "--store",
                                  str(workspace.store), "--jobs", "1"], cwd=ROOT / "engine" / "python",
                                 capture_output=True, text=True, timeout=20)
        self.assertEqual(process.returncode, 1)
        self.assertIn("error E0132: ", process.stderr)

    @unittest.expectedFailure  # E0103: expected IIterable<i32>, found Vector<T>
    def test_a_list_in_a_call_takes_the_type_of_its_items_from_an_interface(self):
        self.prints(["3"], "Console.print(sum([1, 2]));", before="""i32 sum(IIterable<i32> items) {
    i32 all = 0;
    for each in items { all += each; }
    return all;
}
""", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
