"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_bindings_tags import Bindings, binding
from test_build import ROOT, Workspace
from test_language import Case

from btrc import bind_scan, conventions, loader
from btrc.bind_c import CReader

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
    def conventions(self) -> dict:
        return conventions.load_conventions(loader.load(ROOT / "spec"))

    def read(self, convention: str, text: str):
        reader = CReader(self.conventions()[convention])
        reader.read_text(text)
        return reader.unit

    @unittest.expectedFailure  # `__nonnull ((1))` counts for the result, so a NULL is read as text (glibc's getenv)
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

    @unittest.expectedFailure  # a constant built by function-like macros isn't read (winioctl.h, sys/ioctl.h)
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

    @unittest.expectedFailure  # a macro that stands for nothing stays in the declaration (linux/types.h, spawn.h)
    def test_macros_that_stand_for_nothing(self):
        unit = self.read("posix", (
            "#define __bitwise\n#define __restrict_arr\n"
            "typedef unsigned short __u16;\ntypedef __u16 __bitwise __le16;\n"
            "int run(char *const argv[__restrict_arr], char *const envp[__restrict_arr]);\n"))
        self.assertEqual(unit.types["__le16"].target.raw, "__u16")
        self.assertEqual([p.type.raw for p in unit.functions["run"].params], ["char *const *"] * 2)

    @unittest.expectedFailure  # `__signed__` isn't known to be `signed` (asm-generic/int-ll64.h)
    def test_other_spellings_of_signed(self):
        self.assertEqual(self.read("posix", "typedef __signed__ char __s8;\n").types["__s8"].target.raw, "signed char")

    @unittest.expectedFailure  # one `Class<P>` typedef makes `Class` unbindable everywhere (UIKit's UIAppearance)
    def test_class_with_a_protocol(self):
        unit = self.read("apple", "typedef Class<NSObject> Appearance;\nClass objc_lookUpClass(const char *name);\n")
        self.assertNotEqual(getattr(unit.types.get("Class"), "kind", ""), "unbindable")

    @unittest.expectedFailure  # a macro call with no `;` swallows the declaration after it (libadwaita)
    def test_a_macro_call_with_no_semicolon(self):
        unit = self.read("posix", (
            "G_DECLARE_FINAL_TYPE (AdwStyleManager, adw_style_manager, ADW, STYLE_MANAGER, GObject)\n"
            "ADW_AVAILABLE_IN_ALL\nint adw_style_manager_get_dark(void);\n"))
        self.assertIn("adw_style_manager_get_dark", unit.functions)

    @unittest.expectedFailure  # `-lpipewire-0.3` is refused, and the error blames the header
    def test_a_library_name_with_a_dot(self):
        self.assertTrue(conventions._valid_link_flags("-lpipewire-0.3"))
        self.assertFalse(conventions._valid_link_flags("-l.hidden"))

    @unittest.expectedFailure  # the wrapper throws on NULL and still returns a `DirectoryStream?` (the NDK's opendir)
    def test_a_handle_whose_null_is_an_error_is_never_null(self):
        self.assert_prints("open", "NullErrno", (
            "#include <dirent.h>\n#ifndef __clang__\n#define _Nullable\n#endif\n"
            "static inline DIR *_Nullable open_folder(const char *path) { return opendir(path); }\n"), binding(
            "NullErrno.Raw", ["open_folder"], "posix",
            '[native.bindings.overrides.open_folder]\nstatus = "nullErrno"\n'),
            'void main() {\n\tDirectoryStream folder = open_folder(".");\n\ttry {\n\t\tConsole.print("open");\n'
            "\t} finally {\n\t\tfolder.close();\n\t}\n}\n")

    @unittest.expectedFailure  # the folder with the headers of one processor isn't searched (<asm/...> in the NDK)
    def test_headers_in_the_folder_of_one_processor(self):
        with tempfile.TemporaryDirectory(prefix="btrc-sdk-") as sdk:
            for folder in ("aarch64-linux-android", "x86_64-linux-gnu"):
                own = Path(sdk, folder, "usr", "include", folder, "asm", "own.h")
                own.parent.mkdir(parents=True)
                own.write_text("#define OWN 7\n")
                with unittest.mock.patch.dict(os.environ, SDKROOT=str(Path(sdk, folder))):
                    found = bind_scan.resolve_header("asm/own.h", True, [], None, self.conventions()["posix"])
                self.assertEqual(found, own)


if __name__ == "__main__":
    unittest.main()
