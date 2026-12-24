"""The forms that real C headers use, one test for each, in the smallest header that shows it."""

import unittest

from test_bindings_tags import THING, Bindings, binding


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

    def test_constants_built_by_function_like_macros(self):
        unit = self.read("windows", (
            "#define CTL_CODE(DeviceType, Function, Method, Access) \\\n"
            "    (((DeviceType) << 16) | ((Access) << 14) | ((Function) << 2) | (Method))\n"
            "#define FILE_DEVICE_FILE_SYSTEM 0x00000009\n#define METHOD_BUFFERED 0\n#define FILE_ANY_ACCESS 0\n"
            "#define FSCTL_GET_REPARSE_POINT CTL_CODE("
            "FILE_DEVICE_FILE_SYSTEM, 42, METHOD_BUFFERED, FILE_ANY_ACCESS)\n"))
        self.assertEqual(unit.consts["FSCTL_GET_REPARSE_POINT"].value, str(0x900A8))
        unit = self.read("posix", (
            "#define _IOC(a,b,c,d) ( ((a)<<30) | ((b)<<8) | (c) | ((d)<<16) )\n#define _IOC_READ 2U\n"
            "#define _IOR(a,b,c) _IOC(_IOC_READ,(a),(b),sizeof(c))\n#define HIDIOCGRDESCSIZE _IOR('H', 0x01, int)\n"))
        self.assertEqual(unit.consts["HIDIOCGRDESCSIZE"].value, str(0x80044801))

    def test_macros_that_stand_for_nothing(self):
        unit = self.read("posix", (
            "#define __bitwise\n#define __restrict_arr\n"
            "typedef unsigned short __u16;\ntypedef __u16 __bitwise __le16;\n"
            "int run(char *const argv[__restrict_arr], char *const envp[__restrict_arr]);\n"))
        self.assertEqual(unit.types["__le16"].target.raw, "__u16")
        self.assertEqual([p.type.raw for p in unit.functions["run"].params], ["char * const *"] * 2)

    def test_other_spellings_of_signed(self):
        self.assertEqual(self.read("posix", "typedef __signed__ char __s8;\n").types["__s8"].target.raw, "signed char")

    def test_a_macro_call_with_no_semicolon(self):
        unit = self.read("posix", (
            "G_DECLARE_FINAL_TYPE (AdwStyleManager, adw_style_manager, ADW, STYLE_MANAGER, GObject)\n"
            "ADW_AVAILABLE_IN_ALL\nint adw_style_manager_get_dark(void);\n"))
        self.assertIn("adw_style_manager_get_dark", unit.functions)

    def test_macro_calls_expand_as_c_expands_them(self):
        def constants(text: str) -> dict[str, int]:
            return {name: int(const.value) for name, const in self.read("posix", text).consts.items()}

        # A macro inside its own expansion stays, and so does a call with the wrong number of arguments.
        self.assertEqual(constants(
            "#define A(x) B(x)\n#define B(x) A(x)\n#define LOOP A(1)\n#define ID(x) x\n#define WRONG ID(1, 2)\n"
            "#define NESTED ID(ID(ID(4)))\n#define NEXT(x) (x) + 1\n#define PASTED NEXT(2) * 3\n"
            "#define JOIN(a, b) a##b\n#define JOINED JOIN(1, 2)\n#define ANY(...) 1\n#define VARIADIC ANY(3)\n"),
            {"NESTED": 4, "PASTED": 5})
        # A constant follows the macro that it calls, and an enum takes what the macro is worth where it stands.
        self.assertEqual(constants(
            "#define V F(2)\n#define F(x) ((x) * 3)\nenum { E = F(5), G = V };\n#undef F\n#define F(x) ((x) * 4)\n"),
            {"E": 15, "G": 6, "V": 8})
        # Seven doublings are 128 terms. Fourteen are more than one expression may have, so they are worth nothing.
        self.assertEqual(constants(
            "#define D(x) x + x\n#define TWICE(x) D(D(D(D(D(D(D(x)))))))\n#define SMALL TWICE(1)\n"
            "#define LARGE TWICE(TWICE(1))\n"), {"SMALL": 128})
        deep = {name: "(" * levels + "7" + ")" * levels for name, levels in (("DEEP", 63), ("DEEPER", 64))}
        self.assertEqual(constants("".join(f"#define {name} {text}\n" for name, text in deep.items())), {"DEEP": 7})
        self.assertEqual(constants(
            "#define LL sizeof(long long)\n#define CHAR sizeof(const unsigned char)\n#define POINTER sizeof(char *)\n"
            "#define RECORD sizeof(struct r)\n#define DOUBLE sizeof(double)\n"), {"LL": 8, "CHAR": 1})

    def test_macro_calls_that_declare(self):
        unit = self.read("posix", (
            "#define EXPORT(type) extern type\nEXPORT(long) one(void);\n#define NOTHING(x)\nNOTHING(1)\n"
            "int two(void);\nNOTHING(2);\nUNKNOWN(3)\ntypedef int number;\nint three(void);\n"))
        self.assertEqual({name: f.result.raw for name, f in unit.functions.items()},
                         {"one": "long", "two": "int", "three": "int"})
        self.assertEqual(unit.types["number"].target.raw, "int")
        unit = self.read("windows", "DECLARE_HANDLE(HFIRST)\nint one(void);\nDECLARE_HANDLE(HSECOND);\n")
        self.assertEqual((sorted(unit.types), sorted(unit.functions)), (["HFIRST", "HSECOND"], ["one"]))

    def test_an_enum_constant_is_not_the_macro_with_parameters_that_has_its_name(self):
        for macro in ("#define FIRST(x) ((x) + 1)\n", "#define FIRST(x) SECOND(x)\n#define SECOND(x) FIRST(x)\n"):
            unit = self.read("posix", f"enum order {{ FIRST = 42 }};\n{macro}#define NEXT (FIRST + 1)\n")
            self.assertEqual({name: const.value for name, const in unit.consts.items()}, {"FIRST": "42", "NEXT": "43"})


if __name__ == "__main__":
    unittest.main()
