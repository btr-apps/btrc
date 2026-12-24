"""C tag and typedef namespaces in native records, and the Windows header forms that name handles and 64-bit types.

A C tag (`struct pair_`) and an ordinary name (`pair_`) are separate (C11 6.2.3), so a record declared through a
typedef also stands for the tag that the typedef names, and never for an ordinary name spelled the same way.
"""

import sys
import tempfile
import unittest
from pathlib import Path

from test_build import ROOT
from tests.test_xplat_binder_round2 import _make_pkg, _run_pkg

from btrc import conventions, loader
from btrc.bind_c import CReader

PAIR = '{ name = "a", type = "i32", c-type = "int32_t" }, { name = "b", type = "i32", c-type = "int32_t" }'

THING = ('@extends(c) @reader(c)\nconvention thing;\n@map(pattern = "^thing_t\\\\s*\\\\*$", name = "Thing", '
         'ownership = "unique", release = "thing_free", closes = "true")\nhandle thing_handle;\n')
BAD_THING = ('@extends(c) @reader(c)\nconvention thing;\n\n@map(pattern = "^thing_t\\\\s*\\\\*$", name = "Thing")\n'
             'handle thing_handle;\n')


def binding(module: str, symbols: list[str], conventions: str = "c", extra: str = "") -> str:
    names = ", ".join(f'"{s}"' for s in symbols)
    return (f'[[native.bindings]]\nmodule = "{module}"\nconventions = "{conventions}"\nheader = ["t.h"]\n'
            f"symbols = [{names}]\n{extra}")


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
COM_MAIN = ("void main() {\n\tThing? t = thing_new();\n\ttry {\n\t\tif (t != null) {\n"
            '\t\t\tConsole.print(f"{add(t, Pair(3, 4))}");\n\t\t}\n'
            "\t} finally {\n\t\tif (t != null) {\n\t\t\tt.close();\n\t\t}\n\t}\n}\n")


class Bindings(unittest.TestCase):
    def conventions(self) -> dict:
        return conventions.load_conventions(loader.load(ROOT / "spec"))

    def read(self, convention: str, text: str):
        ranges = {name: (t.lowest, t.highest) for name, t in loader.load(ROOT / "spec").types.items()
                  if t.lowest is not None and t.highest is not None and t.mantissa is None}
        reader = CReader(self.conventions()[convention], type_ranges=ranges)
        reader.read_text(text)
        return reader.unit

    def bind(self, name: str, header: str, toml: str, main: str, check_only: bool = False,
             thing: str = THING):
        with tempfile.TemporaryDirectory(prefix="btrc-tags-") as td:
            tmp = Path(td)
            files = {"t.h": header, "btrc.toml": toml, "Main.btrc": f"import {name}.Raw;\n{main}"}
            for file, text in (("thing.btrd", thing), ("bad.btrd", BAD_THING)):
                if file in toml:
                    files[file] = text
            pkg = _make_pkg(tmp, name, files)
            return _run_pkg(pkg, tmp / "store", check_only=check_only)

    def assert_prints(self, expected: str, *program):
        res, out = self.bind(*program)
        self.assertEqual(res.diagnostics, [], res.diagnostics)
        self.assertEqual(out.strip(), expected)


class Tags(Bindings):
    def test_com_call_takes_a_value_record_that_has_a_tag(self):
        self.assert_prints("7", "ComPair", COM_HEADER, binding(
            "ComPair.Raw", ["thing_new"], "thing", COM_TABLES), COM_MAIN)

    def test_an_ordinary_name_spelled_like_a_value_records_tag_is_not_the_record(self):
        self.assert_prints("3:9", "TagValue", (
            "#include <stdint.h>\ntypedef struct pair_ { int32_t a; int32_t b; } PAIR;\ntypedef int32_t pair_;\n"
            "static inline int32_t sum(struct pair_ p) { return p.a + p.b; }\n"
            "static inline int32_t next(pair_ n) { return n + 1; }\n"), binding(
            "TagValue.Raw", ["sum", "next"], extra=VALUE_PAIR),
            'void main() {\n\tConsole.print(f"{sum(Pair(1, 2))}:{next(8)}");\n}\n')

    def test_an_ordinary_name_spelled_like_a_records_tag_is_not_the_record(self):
        self.assert_prints("5", "TagHeap", (
            "#include <stdint.h>\ntypedef struct node_ { int32_t v; } NODE;\ntypedef int32_t node_;\n"
            "static inline void five(node_ *out) { *out = 5; }\n"), binding(
            "TagHeap.Raw", ["five"], extra=(
                '[[native.bindings.records]]\nname = "Node"\nc-type = "NODE"\n'
                'fields = [{ name = "v", type = "i32", c-type = "int32_t" }]\n')),
            'void main() {\n\ti32 n = five();\n\tConsole.print(f"{n}");\n}\n')

    def test_a_value_record_of_a_union_declared_before_its_members(self):
        self.assert_prints("6", "TagUnion", (
            "#include <stdint.h>\n#define BODY { int32_t a; int32_t b; }\ntypedef union word_ WORD_T;\n"
            "union word_ BODY;\nstatic inline int32_t first(union word_ w) { return w.a; }\n"), binding(
            "TagUnion.Raw", ["first"], extra=(
                '[[native.bindings.records]]\nname = "Word"\nc-type = "WORD_T"\nby-value = true\n'
                'fields = [{ name = "a", type = "i32", c-type = "int32_t" }]\n')),
            'void main() {\n\tConsole.print(f"{first(Word(6))}");\n}\n')

    def test_mingw_signed_int64(self):
        res, _ = self.bind("MwInt", (
            "__MINGW_EXTENSION typedef signed __int64 INT64,*PINT64;\nINT64 Ticks(INT64 since);\n"), binding(
            "MwInt.Raw", ["Ticks"], "windows"), "i64 since(i64 a) {\n\treturn Ticks(a);\n}\nvoid main() {}\n", True)
        self.assertEqual(res.diagnostics, [], res.diagnostics)

    def test_mingw_declare_handle(self):
        res, _ = self.bind("MwWnd", (
            "DECLARE_HANDLE (HWND);\ntypedef struct tagMSGBOX { HWND owner; int kind; } MSGBOX;\n"
            "int ShowBox(const MSGBOX *box);\n"), binding("MwWnd.Raw", ["ShowBox"], "windows", (
                '[[native.bindings.records]]\nname = "MsgBox"\nc-type = "MSGBOX"\nfields = ['
                '{ name = "owner", kind = "handle", handle = "HWND", c-type = "HWND" }, '
                '{ name = "kind", type = "i32", c-type = "int" }]\n')),
            "i32 show(MsgBox box, HWND owner) {\n\tbox.setOwner(owner);\n\treturn ShowBox(box);\n}\nvoid main() {}\n",
            True)
        self.assertEqual(res.diagnostics, [], res.diagnostics)

    def test_macros_that_stand_for_type_words(self):
        self.assert_prints("42:5", "TypeWords", (
            "#include <stdint.h>\n#define WORD_TYPE long int\n#define OFFSET_TYPE WORD_TYPE\n#define STD_TYPE typedef\n"
            "STD_TYPE OFFSET_TYPE offset_;\nstruct spot { int32_t a; };\n#define SPOT_ARG const struct spot *\n"
            "static inline offset_ twice(offset_ n) { return n * 2; }\n"
            "static inline int32_t first(SPOT_ARG s) { return s->a; }\n"), binding(
            "TypeWords.Raw", ["twice", "first"], "posix", (
                '[[native.bindings.records]]\nname = "Spot"\nc-type = "struct spot"\nby-value = true\n'
                'fields = [{ name = "a", type = "i32", c-type = "int32_t" }]\n')),
            'void main() {\n\tConsole.print(f"{twice(21)}:{first(Spot(5))}");\n}\n')


class DelegateHandles(Bindings):
    @unittest.skipUnless(sys.platform == "darwin", "needs the Objective-C runtime")
    def test_a_delegate_method_keeps_an_object_that_its_caller_lent_it(self):
        self.assert_prints("true:3:true:0", "Lent", (
            "#include <objc/message.h>\n#include <objc/runtime.h>\n#include <stdint.h>\n"
            "typedef struct picker_delegate *picker_delegate_t;\n"
            "static inline id make(const char *cls) {\n"
            "    return ((id (*)(id, SEL))objc_msgSend)((id)objc_getClass(cls), sel_registerName(\"new\"));\n}\n"
            "static inline void pick(picker_delegate_t del, int32_t count) {\n"
            "    id items = make(\"NSMutableArray\");\n"
            "    for (int32_t i = 0; i < count; i++) {\n        id item = make(\"NSObject\");\n"
            "        ((void (*)(id, SEL, id))objc_msgSend)(items, sel_registerName(\"addObject:\"), item);\n"
            "        ((void (*)(id, SEL))objc_msgSend)(item, sel_registerName(\"release\"));\n    }\n"
            "    ((void (*)(id, SEL, id))objc_msgSend)((id)del, sel_registerName(\"picked:\"), count ? items : (id)0);\n"
            "    ((void (*)(id, SEL))objc_msgSend)(items, sel_registerName(\"release\"));\n}\n"), binding(
            "Lent.Raw", ["pick", "NSArray.count"], "apple", (
                'sdk-header = ["Foundation/NSArray.h"]\n'
                '[[native.bindings.delegates]]\nname = "PickerDelegate"\nobjc-name = "BtrcTestPickerDelegate"\n'
                "handle-pattern = '^picker_delegate_t$'\nhandle-c-type = \"picker_delegate_t\"\n"
                'methods = [{ selector = "picked:", name = "picked", c-result = "void", result = "void", '
                'params = [{ name = "items", role = "handle", handle = "NSArray", c-type = "id" }] }]\n')),
            "class Held {\n\tpublic NSArray? items = null;\n\tpublic i32 calls = 0;\n}\n"
            "void main() {\n\tHeld held = Held();\n"
            "\tPickerDelegate del = PickerDelegate((items) => { held.items = items; held.calls += 1; });\n"
            "\ttry {\n\t\tpick(del, 3);\n\t\tNSArray? kept = held.items;\n\t\tpick(del, 0);\n"
            '\t\tConsole.print(f"{kept != null}:{kept != null ? NSArray_count(kept) : u64(9)}:{held.items == null}:{held.calls - 2}");\n'
            "\t} finally {\n\t\tdel.close();\n\t}\n}\n")


if __name__ == "__main__":
    unittest.main()
