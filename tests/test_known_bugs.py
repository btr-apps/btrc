"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import subprocess
import sys
import unittest

from test_bindings_tags import PAIR, Bindings, _binding
from test_build import ROOT, Workspace
from test_language import Case

# A function that calls itself with a bigger type each time: every instance of it needs another.
GROW = ("class Crate<T> {\n\tpublic T value;\n\n\tpublic Crate(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
        "i64 grow<U>(U a, i64 left) {\n\tif (left == 0) {\n\t\treturn 0;\n\t}\n"
        "\treturn 1 + grow<Crate<U>>(Crate<U>(a), left - 1);\n}\n\n")

VALUE_PAIR = ('[[native.bindings.records]]\nname = "Pair"\nc-type = "PAIR"\nby-value = true\n'
              f"fields = [{PAIR}]\n")
COM_HEADER = (
    "#include <stdint.h>\n#include <stdlib.h>\ntypedef struct pair_ { int32_t a; int32_t b; } PAIR;\n"
    "typedef struct thing thing_t;\ntypedef struct { void (*slots[1])(void); } table_t;\n"
    "struct thing { const table_t *table; };\n"
    "static inline int32_t add(void *self, const PAIR *p) { (void)self; return p->a + p->b; }\n"
    "static const table_t TABLE = {{ (void (*)(void))add }};\n"
    "static inline thing_t *thing_new(void) {\n"
    "    thing_t *t = (thing_t *)calloc(1, sizeof(thing_t)); if (t) t->table = &TABLE; return t;\n}\n"
    "static inline void thing_free(thing_t *t) { free(t); }\n")
COM_TABLES = 'conventions-file = "thing.btrd"\n' + VALUE_PAIR + (
    '[[native.bindings.com-calls]]\nname = "add"\nhandle = "Thing"\nslot = 0\nc-result = "int32_t"\n'
    'result = "i32"\nparams = [{ name = "p", type = "Pair", c-type = "const PAIR *" }]\n')
COM_MAIN = ("void main() {\n\tThing? t = thing_new();\n\tif (t != null) {\n"
            '\t\tConsole.print(f"{add(t, Pair(3, 4))}");\n\t\tt.close();\n\t}\n}\n')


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


class KnownBindingBugs(Bindings):
    @unittest.expectedFailure  # E0144: value record type 'const PAIR *' mismatches 'struct pair_'
    def test_com_call_takes_a_value_record_that_has_a_tag(self):
        self.assert_prints("7", "ComPair", COM_HEADER, _binding(
            "ComPair.Raw", ["thing_new"], "thing", COM_TABLES), COM_MAIN)

    @unittest.expectedFailure  # the parameter is bound as the record: the C compiler rejects the call
    def test_an_ordinary_name_spelled_like_a_value_records_tag_is_not_the_record(self):
        self.assert_prints("3:9", "TagValue", (
            "#include <stdint.h>\ntypedef struct pair_ { int32_t a; int32_t b; } PAIR;\ntypedef int32_t pair_;\n"
            "static inline int32_t sum(struct pair_ p) { return p.a + p.b; }\n"
            "static inline int32_t next(pair_ n) { return n + 1; }\n"), _binding(
            "TagValue.Raw", ["sum", "next"], extra=VALUE_PAIR),
            'void main() {\n\tConsole.print(f"{sum(Pair(1, 2))}:{next(8)}");\n}\n')

    @unittest.expectedFailure  # E0103: the parameter is bound as the record, so `five` takes a Node
    def test_an_ordinary_name_spelled_like_a_records_tag_is_not_the_record(self):
        self.assert_prints("5", "TagHeap", (
            "#include <stdint.h>\ntypedef struct node_ { int32_t v; } NODE;\ntypedef int32_t node_;\n"
            "static inline void five(node_ *out) { *out = 5; }\n"), _binding(
            "TagHeap.Raw", ["five"], extra=(
                '[[native.bindings.records]]\nname = "Node"\nc-type = "NODE"\n'
                'fields = [{ name = "v", type = "i32", c-type = "int32_t" }]\n')),
            'void main() {\n\ti32 n = five();\n\tConsole.print(f"{n}");\n}\n')

    @unittest.expectedFailure  # E0144: 'union word_' can't be classified, as the record is registered as 'struct word_'
    def test_a_value_record_of_a_union_declared_before_its_members(self):
        self.assert_prints("6", "TagUnion", (
            "#include <stdint.h>\n#define BODY { int32_t a; int32_t b; }\ntypedef union word_ WORD_T;\n"
            "union word_ BODY;\nstatic inline int32_t first(union word_ w) { return w.a; }\n"), _binding(
            "TagUnion.Raw", ["first"], extra=(
                '[[native.bindings.records]]\nname = "Word"\nc-type = "WORD_T"\nby-value = true\n'
                'fields = [{ name = "a", type = "i32", c-type = "int32_t" }]\n')),
            'void main() {\n\tConsole.print(f"{first(Word(6))}");\n}\n')

    @unittest.expectedFailure  # E0144 on `signed __int64`
    def test_mingw_signed_int64(self):
        res, _ = self.bind("MwInt", (
            "__MINGW_EXTENSION typedef signed __int64 INT64,*PINT64;\nINT64 Ticks(INT64 since);\n"), _binding(
            "MwInt.Raw", ["Ticks"], "windows"), "i64 since(i64 a) {\n\treturn Ticks(a);\n}\nvoid main() {}\n", True)
        self.assertEqual(res.diagnostics, [], res.diagnostics)

    @unittest.expectedFailure  # E0144: the record's field references an unknown handle 'HWND'
    def test_mingw_declare_handle(self):
        res, _ = self.bind("MwWnd", (
            "DECLARE_HANDLE (HWND);\ntypedef struct tagMSGBOX { HWND owner; int kind; } MSGBOX;\n"
            "int ShowBox(const MSGBOX *box);\n"), _binding("MwWnd.Raw", ["ShowBox"], "windows", (
                '[[native.bindings.records]]\nname = "MsgBox"\nc-type = "MSGBOX"\nfields = ['
                '{ name = "owner", kind = "handle", handle = "HWND", c-type = "HWND" }, '
                '{ name = "kind", type = "i32", c-type = "int" }]\n')),
            "i32 show(MsgBox box, HWND owner) {\n\tbox.setOwner(owner);\n\treturn ShowBox(box);\n}\nvoid main() {}\n",
            True)
        self.assertEqual(res.diagnostics, [], res.diagnostics)

    @unittest.expectedFailure  # glibc declares `__STD_TYPE __OFF_T_TYPE __off_t;`: the binder expands no such macro
    def test_macros_that_stand_for_type_words(self):
        self.assert_prints("42:5", "TypeWords", (
            "#include <stdint.h>\n#define WORD_TYPE long int\n#define OFFSET_TYPE WORD_TYPE\n#define STD_TYPE typedef\n"
            "STD_TYPE OFFSET_TYPE offset_;\nstruct spot { int32_t a; };\n#define SPOT_ARG const struct spot *\n"
            "static inline offset_ twice(offset_ n) { return n * 2; }\n"
            "static inline int32_t first(SPOT_ARG s) { return s->a; }\n"), _binding(
            "TypeWords.Raw", ["twice", "first"], "posix", (
                '[[native.bindings.records]]\nname = "Spot"\nc-type = "struct spot"\nby-value = true\n'
                'fields = [{ name = "a", type = "i32", c-type = "int32_t" }]\n')),
            'void main() {\n\tConsole.print(f"{twice(21)}:{first(Spot(5))}");\n}\n')


if __name__ == "__main__":
    unittest.main()
