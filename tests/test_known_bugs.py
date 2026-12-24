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
    @unittest.expectedFailure  # "cannot classify parameter 'to'": a pattern can't name a union (glibc's connect)
    def test_a_record_that_a_transparent_union_takes(self):
        self.assert_prints("7", "UnionArg", (
            "#include <stdint.h>\nstruct addr { int32_t port; };\nstruct addr6 { int32_t port; int32_t zone; };\n"
            "typedef union { const struct addr *a; const struct addr6 *b; } ADDR_ARG\n"
            "    __attribute__ ((__transparent_union__));\n"
            "static inline int32_t port_of(ADDR_ARG to) { return to.a->port; }\n"), binding(
            "UnionArg.Raw", ["port_of"], "posix", (
                '[[native.bindings.records]]\nname = "Addr"\nc-type = "struct addr"\n'
                'handle-pattern = "^ADDR_ARG$"\nhandle-c-type = "const struct addr *"\n'
                'fields = [{ name = "port", type = "i32" }]\n')),
            "void main() {\n\tAddr a = Addr();\n\ta.setPort(7);\n\tConsole.print(port_of(a));\n}\n")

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

    @unittest.expectedFailure  # the wrapper throws on NULL and still returns a `DirectoryStream?` (the NDK's opendir)
    def test_a_handle_whose_null_is_an_error_is_never_null(self):
        self.assert_prints("open", "NullErrno", (
            "#include <dirent.h>\n#ifndef __clang__\n#define _Nullable\n#endif\n"
            "static inline DIR *_Nullable open_folder(const char *path) { return opendir(path); }\n"), binding(
            "NullErrno.Raw", ["open_folder"], "posix",
            '[native.bindings.overrides.open_folder]\nstatus = "nullErrno"\n'),
            'void main() {\n\tDirectoryStream folder = open_folder(".");\n\ttry {\n\t\tConsole.print("open");\n'
            "\t} finally {\n\t\tfolder.close();\n\t}\n}\n")


if __name__ == "__main__":
    unittest.main()
