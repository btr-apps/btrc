"""The forms that real C headers use, one test for each, in the smallest header that shows it."""

import unittest

from test_bindings_tags import Bindings, binding


class Headers(Bindings):
    def test_parameters_that_are_never_null_say_nothing_about_the_result(self):
        self.assert_prints("none", "ParamsNonNull", (
            "#undef __nonnull\n#define __nonnull(params) __attribute__((__nonnull__ params))\n"
            "extern char *getenv (const char *__name) __nonnull ((1));\n"),
            binding("ParamsNonNull.Raw", ["getenv"], "posix",
                    '[native.bindings.overrides.getenv]\nresult = "text"\nstatus = "none"\n'),
            'void main() {\n\tstring? value = getenv("BTRC_A_NAME_THAT_IS_NOT_SET");\n'
            '\tif (value == null) {\n\t\tConsole.print("none");\n\t}\n}\n')
        unit = self.read("apple", (
            "char *one(char *a, char *b) __nonnull((1, 2));\nchar *two(char *a) __nonnull;\n"
            "typedef char *_Nonnull (^Make)(void);\n"))
        self.assertEqual([unit.functions[f].result.nullable for f in ("one", "two")], [None, False])
        self.assertIs(unit.types["Make"].target.fn_ptr.result.nullable, False)


if __name__ == "__main__":
    unittest.main()
