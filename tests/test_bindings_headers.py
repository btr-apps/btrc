"""The forms that real C headers use, one test for each, in the smallest header that shows it."""

import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_bindings_tags import ROOT, THING, Bindings, binding
from test_preprocessor import find_header

from btrc import conventions, loader, reader


class Headers(Bindings):
    def test_parameters_that_are_never_null_say_nothing_about_the_result(self):
        nonnull = "#undef __nonnull\n#define __nonnull(params) __attribute__((__nonnull__ params))\n"
        self.assert_prints("none", "ParamsNonNull",
            nonnull + "extern char *getenv (const char *__name) __nonnull ((1));\n",
            binding("ParamsNonNull.Raw", ["getenv"], "posix",
                    '[native.bindings.overrides.getenv]\nresult = "text"\nstatus = "none"\n'),
            'void main() {\n\tstring? value = getenv("BTRC_A_NAME_THAT_IS_NOT_SET");\n'
            '\tif (value == null) {\n\t\tConsole.print("none");\n\t}\n}\n')
        unit = self.read("apple", nonnull + (
            "char *one(char *a, char *b) __nonnull((1, 2));\nchar *two(char *a) __nonnull;\n"
            "typedef char *_Nonnull (^Make)(void);\n"))
        self.assertEqual({*unit.functions["one"].never_null}, {0, 1})
        self.assertEqual([unit.functions[f].result.nullable for f in ("one", "two")], [None, False])
        self.assertIs(unit.types["Make"].target.fn_ptr.result.nullable, False)

    def test_a_struct_that_stands_for_another_one(self):
        self.assert_prints("7:9", "UnionArg", (
            "#include <stdint.h>\nstruct addr { int32_t port; char more[4]; };\nstruct addr6 { int32_t port; int32_t zone; };\n"
            "typedef union { const struct addr *a; const struct addr6 *b; } ADDR_ARG\n"
            "    __attribute__ ((__transparent_union__));\n"
            "static inline int32_t port_of(ADDR_ARG to) { return to.a->port; }\n"
            "static inline int32_t zone_of(const struct addr *to) { return ((const struct addr6 *)to)->zone; }\n"), binding(
            "UnionArg.Raw", ["port_of", "zone_of"], "posix", (
                '[native.bindings.overrides]\nport_of.parameters = { to = "handle:addr6" }\n'
                'zone_of.parameters = { to = "handle:addr6" }\n')),
            "void main() {\n\taddr6 a = addr6();\n\ta.port = 7;\n\ta.zone = 9;\n\tConsole.print(f\"{port_of(a)}:{zone_of(a)}\");\n}\n")

    def test_a_mistake_in_the_conventions_is_the_error(self):
        def errors(name: str, convention: str, extra: str = "") -> list[str]:
            toml = binding(f"{name}.Raw", ["getchar"], convention, extra)
            res, _ = self.bind(name, "", toml.replace('header = ["t.h"]', 'sdk-header = ["stdio.h"]'),
                               "void main() {}\n")
            return [d for d in res.diagnostics if "E0144" in d]

        self.assertEqual(errors("BadFile", "thing", 'conventions-file = "bad.btrd"\n'), [
            "btrc.toml: error E0144: BadFile.Raw: bad.btrd:4: handle 'thing_handle' requires `ownership`"])
        self.assertEqual(errors("NoName", "nothing"), [
            "btrc.toml: error E0144: NoName.Raw: unknown convention 'nothing'"])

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

    def test_class_with_a_protocol(self):
        unit = self.read("apple", "typedef Class<NSObject> Appearance;\nClass objc_lookUpClass(const char *name);\n")
        self.assertEqual(unit.types["Appearance"].target.raw, "Class")
        self.assertNotIn("Class", unit.types)

    def test_a_macro_call_with_no_semicolon(self):
        unit = self.read("posix", (
            "G_DECLARE_FINAL_TYPE (AdwStyleManager, adw_style_manager, ADW, STYLE_MANAGER, GObject)\n"
            "ADW_AVAILABLE_IN_ALL\nint adw_style_manager_get_dark(void);\n"),
            "G_DECLARE_FINAL_TYPE(...)=", "ADW_AVAILABLE_IN_ALL=")
        self.assertIn("adw_style_manager_get_dark", unit.functions)

    def test_a_library_name_with_a_dot(self):
        self.assertEqual(self.wrong_rule('kind = "link_flags", flags = "-lpipewire-0.3"'), "")
        self.assertEqual(self.wrong_rule('kind = "link_flags", flags = "-l.hidden"'), (
            "own.btrd:4: rule 'own_rule' has invalid `link_flags`: it can't have the `flags` '-l.hidden'"))

    def test_a_number_and_a_kind_that_no_rule_can_have(self):
        self.assertEqual(self.wrong_rule('kind = "status", fail = "-1"'), "")
        self.assertEqual(self.wrong_rule('kind = "status", fail = "-1\u0662"'), (
            "own.btrd:4: rule 'own_rule' has invalid `status`: it can't have the `fail` '-1\u0662'"))
        self.assertEqual(self.wrong_rule('kind = "link_flag", flags = "-lm"'), (
            "own.btrd:4: rule 'own_rule' needs a `kind` that exists, not 'link_flag'"))

    def wrong_rule(self, fields: str) -> str:
        """What is wrong with a file of conventions that has one rule."""
        with tempfile.TemporaryDirectory() as folder:
            own = Path(folder, "own.btrd")
            own.write_text(f"@extends(c) @reader(c)\nconvention own;\n\n@map({fields})\nrule own_rule;\n")
            try:
                conventions.load_conventions(loader.load(ROOT / "spec"), [own])
            except reader.LanguageError as error:
                return str(error)
        return ""

    def test_a_handle_whose_null_is_an_error_is_never_null(self):
        self.assert_prints("open", "NullErrno", (
            "#include <dirent.h>\n#ifdef __clang__\n#pragma clang diagnostic ignored \"-Wnullability-extension\"\n"
            "#pragma clang diagnostic ignored \"-Wnullability-completeness\"\n#else\n#define _Nullable\n#endif\n"
            "static inline DIR *_Nullable open_folder(const char *path) { return opendir(path); }\n"), binding(
            "NullErrno.Raw", ["open_folder"], "posix",
            '[native.bindings.overrides.open_folder]\nstatus = "nullErrno"\n'),
            'void main() {\n\tDirectoryStream folder = open_folder(".");\n\ttry {\n\t\tConsole.print("open");\n'
            "\t} finally {\n\t\tfolder.close();\n\t}\n}\n")

    def test_headers_in_the_folder_of_one_processor(self):
        """Debian's folder has the headers of each processor that something is installed for."""
        targets, posix = loader.load(ROOT / "spec").targets, self.conventions()["posix"]
        with tempfile.TemporaryDirectory(prefix="btrc-sdk-") as sdk:
            headers = {folder: Path(sdk, "usr", "include", folder, "asm", "own.h").resolve()
                       for folder in ("x86_64-linux-gnu", "aarch64-linux-gnu")}
            for own in headers.values():
                own.parent.mkdir(parents=True)
                own.write_text("#define OWN 7\n")
            with unittest.mock.patch.dict(os.environ, SDKROOT=sdk):
                for processor, folder in (("", "x86_64-linux-gnu"), ("x86_64", "x86_64-linux-gnu"), ("aarch64", "aarch64-linux-gnu")):
                    found = find_header("asm/own.h", posix.compiled_for(targets, "linux", [], processor=processor))
                    self.assertEqual(found, headers[folder], processor)
        with tempfile.TemporaryDirectory(prefix="btrc-sdk-") as sdk:
            own = Path(sdk, "usr", "include", "aarch64-linux-android", "asm", "own.h").resolve()
            own.parent.mkdir(parents=True)
            own.write_text("#define OWN 7\n")
            with unittest.mock.patch.dict(os.environ, SDKROOT=sdk):
                self.assertEqual(find_header("asm/own.h", posix.compiled_for(targets, "android", [])), own)

    def test_macro_calls_expand_as_c_expands_them(self):
        def constants(text: str) -> dict[str, int]:
            return {name: const.value and int(const.value) for name, const in self.read("posix", text).consts.items()}

        # A macro inside its own expansion stays, and so does a call with the wrong number of arguments.
        self.assertEqual(constants(
            "#define A(x) B(x)\n#define B(x) A(x)\n#define LOOP A(1)\n#define ID(x) x\n#define WRONG ID(1, 2)\n"
            "#define NESTED ID(ID(ID(4)))\n#define NEXT(x) (x) + 1\n#define PASTED NEXT(2) * 3\n"
            "#define JOIN(a, b) a##b\n#define JOINED JOIN(1, 2)\n#define ANY(...) 1\n#define VARIADIC ANY(3)\n"),
            {"NESTED": 4, "PASTED": 5, "JOINED": 12, "VARIADIC": 1})
        # A constant follows the macro that it calls, and an enum takes what the macro is worth where it stands.
        self.assertEqual(constants(
            "#define V F(2)\n#define F(x) ((x) * 3)\nenum { E = F(5), G = V };\n#undef F\n#define F(x) ((x) * 4)\n"),
            {"E": 15, "G": 6, "V": 8})
        # Seven doublings are 128 terms, and fourteen are 16384.
        self.assertEqual(constants(
            "#define D(x) x + x\n#define TWICE(x) D(D(D(D(D(D(D(x)))))))\n#define SMALL TWICE(1)\n"
            "#define LARGE TWICE(TWICE(1))\n"), {"SMALL": 128, "LARGE": 16384})
        deep = {name: "(" * levels + "7" + ")" * levels for name, levels in (("DEEP", 63), ("DEEPER", 64))}
        self.assertEqual(constants("".join(f"#define {name} {text}\n" for name, text in deep.items())), {"DEEP": 7, "DEEPER": 7})
        self.assertEqual(constants(
            "#define LL sizeof(long long)\n#define CHAR sizeof(const unsigned char)\n#define POINTER sizeof(char *)\n"
            "#define RECORD sizeof(struct r)\n#define DOUBLE sizeof(double)\n"), {"LL": 8, "CHAR": 1})

    def test_macro_calls_that_declare(self):
        unit = self.read("posix", (
            "#define EXPORT(type) extern type\nEXPORT(long) one(void);\n#define NOTHING(x)\nNOTHING(1)\n"
            "int two(void);\nNOTHING(2);\nUNKNOWN(3)\ntypedef int number;\nint three(void);\n"), "UNKNOWN=NOTHING")
        self.assertEqual({name: f.result.raw for name, f in unit.functions.items()},
                         {"one": "long", "two": "int", "three": "int"})
        self.assertEqual(unit.types["number"].target.raw, "int")
        unit = self.read("windows", "DECLARE_HANDLE(HFIRST);\nint one(void);\nDECLARE_HANDLE(HSECOND);\n")
        self.assertEqual((sorted(unit.types), sorted(unit.functions)), (["HFIRST", "HSECOND"], ["one"]))

    def test_an_integer_parameter_takes_the_type_that_the_binding_names(self):
        # ioctl's request is an unsigned long in glibc, and an int in musl and Bionic.
        def control(request: str) -> str:
            return ("#include <stdarg.h>\n#include <stdint.h>\n"
                    f"static inline int control(int fd, {request} request, ...) {{\n\tva_list rest;\n"
                    "\tva_start(rest, request);\n\tuint8_t *out = va_arg(rest, uint8_t *);\n\tva_end(rest);\n"
                    "\tout[0] = (uint8_t)(fd + 1);\n\treturn (uint32_t)request == 0x80044801u ? 0 : 1;\n}\n"
                    "static inline int plain(int count, const char *name, double scale) {\n"
                    "\treturn count + (name != 0) + (int)scale;\n}\n")

        def toml(name: str, kind: str = "as:u32", extra: str = "") -> str:
            return binding(f"{name}.Raw", ["control", *(["plain"] if extra else [])], "posix", (
                '[native.bindings.overrides.control]\nstatus = "none"\nvariadic = ["void *"]\n'
                f'[native.bindings.overrides.control.parameters]\narg1 = "{kind}"\narg2 = "raw_buffer"\n{extra}'))

        main = ("void main() {\n\tMemoryRange<u8> out = MemoryRange.allocate<u8>(4);\n"
                '\tConsole.print(f"{control(6, 0x80044801, out)}:{out[0]}");\n}\n')
        for name, request in (("WideRequest", "unsigned long"), ("IntRequest", "int")):
            self.assert_prints("0:7", name, control(request), toml(name), main)
        # Neither a type that isn't an integer, nor one with more bits than the declaration has.
        for kind in ("as:f64", "as:string", "as:Nothing", "as:u64"):
            res, _ = self.bind("BadType", control("int"), toml("BadType", kind), "void main() {}\n")
            self.assertIn(f"btrc.toml: error E0144: BadType.Raw: override '{kind}' needs an integer type that fits in "
                          "'request' of 'control' (type 'int')", res.diagnostics)
        for parameter, declared in (("name", "const char *"), ("scale", "double")):
            res, _ = self.bind("BadParam", control("int"), toml("BadParam", extra=(
                f'[native.bindings.overrides.plain.parameters]\n{parameter} = "as:u32"\n')), "void main() {}\n")
            self.assertIn("btrc.toml: error E0144: BadParam.Raw: override 'as:u32' needs an integer type that fits in "
                          f"'{parameter}' of 'plain' (type '{declared}')", res.diagnostics)

    def test_a_task_can_read_the_address_of_its_own_directory_stream(self):
        self.assert_prints("true", "OwnFolder", "#include <dirent.h>\n",
            binding("OwnFolder.Raw", ["opendir"], "posix", '[native.bindings.overrides.opendir]\nstatus = "nullErrno"\n'),
            'void main() {\n\tvar task = spawn(() => {\n\t\tDirectoryStream stream = opendir(".");\n'
            "\t\ttry {\n\t\t\treturn stream.rawAddress() != 0;\n\t\t} finally {\n\t\t\tstream.close();\n\t\t}\n"
            "\t});\n\tConsole.print(task.join());\n}\n")

    def test_a_task_cannot_read_the_address_of_a_directory_stream(self):
        result, _ = self.bind("Folder", "#include <dirent.h>\n", binding("Folder.Raw", ["opendir"], "posix"),
                              "u64 address(DirectoryStream stream) {\n"
                              "\tvar task = spawn(() => stream.rawAddress());\n"
                              "\treturn task.join();\n}\nvoid main() {}\n", check_only=True)
        self.assertEqual(len(result.diagnostics), 1, result.diagnostics)
        self.assertIn("error E0136:", result.diagnostics[0])

    def test_a_handle_that_any_thread_can_use(self):
        header = ("#include <stdlib.h>\ntypedef struct thing thing_t;\n"
                  "static inline thing_t *thing_new(void) { return (thing_t *)calloc(1, 8); }\n"
                  "static inline int thing_state(thing_t *t) { return t != NULL ? 3 : 0; }\n"
                  "static inline int thing_ready(thing_t *t) { return t != NULL ? 4 : 0; }\n"
                  "static inline void thing_free(thing_t *t) { free(t); }\n")
        toml = binding("SendHandle.Raw", ["thing_new", "thing_state", "thing_ready"], "thing", (
            'conventions-file = "thing.btrd"\n[native.bindings.overrides.thing_new]\nstatus = "nullErrno"\n'
            '[native.bindings.overrides.thing_ready]\nstatus = "none"\nrealtime = true\n'))
        main = ("class Voice {\n\tprivate Thing thing;\n\n"
                "\tpublic Voice(@closes Thing thing) {\n\t\tself.thing = thing;\n\t}\n\n"
                "\tpublic i32 run() {\n\t\tThing own = self.thing;\n"
                "\t\tvar task = spawn(() => { CALL });\n\t\treturn task.join();\n\t}\n\n"
                "\t@closes public void close() {\n\t\tself.thing.close();\n\t}\n}\n\n"
                "void main() {\n\tVoice voice = Voice(thing_new());\n\ttry {\n\t\tConsole.print(voice.run());\n"
                "\t} finally {\n\t\tvoice.close();\n\t}\n}\n")
        plain = THING.replace("extends(c)", "extends(posix)")
        send = plain.replace('closes = "true"', 'closes = "true", send = "true"')
        use = main.replace("CALL", "return thing_state(own) + thing_ready(own);")
        res, out = self.bind("SendHandle", header, toml, use, thing=send)
        self.assertEqual((res.diagnostics, out.strip()), ([], "7"))
        for thing, body in ((plain, use), (send, main.replace("CALL", "own.close(); return i32(0);"))):
            with self.subTest(call="use without send" if thing == plain else "close with send"):
                res, _ = self.bind("SendHandle", header, toml, body, thing=thing)
                self.assertTrue(res.diagnostics and all("error E0136: " in d for d in res.diagnostics), res.diagnostics)

    def test_an_enum_constant_is_not_the_macro_with_parameters_that_has_its_name(self):
        for macro in ("#define FIRST(x) ((x) + 1)\n", "#define FIRST(x) SECOND(x)\n#define SECOND(x) FIRST(x)\n"):
            unit = self.read("posix", f"enum order {{ FIRST = 42 }};\n{macro}#define NEXT (FIRST + 1)\n")
            self.assertEqual({name: const.value for name, const in unit.consts.items()}, {"FIRST": "42", "NEXT": "43"})


if __name__ == "__main__":
    unittest.main()
