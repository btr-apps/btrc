"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_bindings_tags import Bindings, binding
from test_language import Case


class HandleAccess(Bindings):
    @unittest.expectedFailure  # E0136 for a handle created, used and closed on the same worker.
    def test_a_task_can_read_the_address_of_its_own_directory_stream(self):
        self.assert_prints("true", "OwnFolder", "#include <dirent.h>\n",
            binding("OwnFolder.Raw", ["opendir"], "posix", '[native.bindings.overrides.opendir]\nstatus = "nullErrno"\n'),
            'void main() {\n\tvar task = spawn(() => {\n\t\tDirectoryStream stream = opendir(".");\n'
            "\t\ttry {\n\t\t\treturn stream.rawAddress() != 0;\n\t\t} finally {\n\t\t\tstream.close();\n\t\t}\n"
            "\t});\n\tConsole.print(task.join());\n}\n")


class KnownBugs(Case):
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
