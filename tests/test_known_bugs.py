"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import subprocess
import sys
import unittest

from test_bindings_tags import Bindings, binding
from test_build import ROOT, Workspace
from test_language import Case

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


class KnownReaderBugs(Bindings):
    @unittest.expectedFailure  # "cannot locate sdk-header 'stdio.h'", though the mistake is in the conventions
    def test_a_mistake_in_the_conventions_is_the_error(self):
        def errors(name: str, convention: str, extra: str = "") -> list[str]:
            toml = binding(f"{name}.Raw", ["getchar"], convention, extra)
            res, _ = self.bind(name, "", toml.replace('header = ["t.h"]', 'sdk-header = ["stdio.h"]'),
                               "void main() {}\n")
            return [d for d in res.diagnostics if "E0144" in d]

        self.assertEqual(errors("BadFile", "thing", 'conventions-file = "bad.btrd"\n'), [
            "btrc.toml: error E0144: BadFile.Raw: bad.btrd:4: handle 'thing_handle' requires `pattern` and valid "
            "`ownership`"])
        self.assertEqual(errors("NoName", "nothing"), [
            "btrc.toml: error E0144: NoName.Raw: unknown convention 'nothing'"])


if __name__ == "__main__":
    unittest.main()
