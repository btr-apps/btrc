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
from test_testing_tools import UI, Programs

# A function that calls itself with a bigger type each time: every instance of it needs another.
GROW = ("class Crate<T> {\n\tpublic T value;\n\n\tpublic Crate(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
        "i64 grow<U>(U a, i64 left) {\n\tif (left == 0) {\n\t\treturn 0;\n\t}\n"
        "\treturn 1 + grow<Crate<U>>(Crate<U>(a), left - 1);\n}\n\n")

class KnownBugs(Case):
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


class Shortcuts(Programs):
    @unittest.expectedFailure  # The first key after binding or changing commands allocates the shortcut list.
    def test_the_first_key_after_a_change_of_commands_allocates_nothing(self):
        self.assertEqual(self.lines("""import Library.Commands.Commands;
import Library.Testing.Measure;
import Library.UI.Input.Keymap;

void check(Keymap keys, Commands commands) {
	i64 before = Measure.allocations();
	KeyDispatchOutcome outcome = keys.dispatch("Space", commands, false);
	i64 made = Measure.allocations() - before;
	Console.print(f"{outcome == KeyDispatchOutcome.Activate} {made} {keys.lookupCommand("Ctrl+K", false) || "none"}");
}

void main() {
	Commands commands = Commands();
	Keymap keys = Keymap();
	keys.bindShortcuts(commands);
	check(keys, commands);
	commands.action("clear", "Clear", () => {}, shortcut = "Primary+K");
	check(keys, commands);
	commands.action("clear", "Clear", () => {}, shortcut = "Primary+L");
	check(keys, commands);
	commands.unregister("clear");
	check(keys, commands);
}
""", UI), ["true 0 none", "true 0 clear", "true 0 none", "true 0 none"])


if __name__ == "__main__":
    unittest.main()
