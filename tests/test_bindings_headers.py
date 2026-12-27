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


if __name__ == "__main__":
    unittest.main()
