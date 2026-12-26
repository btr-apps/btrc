"""What `btrc.toml` says about a library: what every system has, what one system has, and mistakes that are errors."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path

from native_macos import live_macos
import manifests
from test_interop_safety import BINDING, BOX, BOX_RULES, LATE, ROOT, TICK, Interop

from btrc import bind_checks, bind_gen, bind_rules, conventions, loader
from btrc.conventions import RawTypeRef

HOST, OTHER = ("macos", "linux") if sys.platform == "darwin" else ("linux", "macos")


def read(files: list[tuple[str, bool, str]], symbols: list[str], target: str, rules: str = "c", folder: str = "") -> tuple:
    """What the reader has of some headers, and the words of each declaration."""
    language, texts = loader.load(ROOT / "spec"), {}
    job = {"module": "App.Raw", "conventions": rules, "target": target, "processor": "", "flags": [], "other": "",
           "native": True, "language": str(ROOT / "spec"), "identity": "", "cc": ["cc"], "files": files, "symbols": symbols,
           "extras": {}, "overrides": {}, "quote_dirs": [folder] if folder else [], "search_dirs": [],
           "store": os.environ["BTRC_TOOL_STORE"]}
    return bind_gen.read_unit(job, language, conventions.load_surface(language), statements=texts)[1], texts


def read_text(header: str, symbols: list[str], rules: str = "c", target: str = "linux") -> tuple:
    with tempfile.TemporaryDirectory(prefix="btrc-bind-") as folder:
        (Path(folder) / "all.h").write_text(header)
        return read([("all.h", False, "")], symbols, target, rules, folder)


class OnSystems(Interop):
    """One entry binds one module for several systems, and `on` says what differs."""

    HEADER = (
        "#include <stdint.h>\nstatic inline int32_t everywhere(void) { return 1; }\n"
        "#ifdef __APPLE__\nstatic inline void with_macos(int32_t *more) { *more = 3; }\n"
        "#else\nstatic inline void with_linux(int32_t *more) { *more = 3; }\n#endif\n")
    MANIFEST = f'os = ["{HOST}", "{OTHER}"]\nsymbols = ["everywhere"]\n' + "".join(
        f'[native.bindings.on.{system}]\nconventions = "box"\nsymbols = ["with_{system}"]\n'
        f'[native.bindings.on.{system}.overrides.with_{system}]\nparameters = {{ more = "out" }}\n'
        for system in (HOST, OTHER))

    def test_a_module_has_what_every_system_has_and_what_this_one_adds(self):
        self.prints(["1 3"], self.MANIFEST, self.HEADER,
                    f'void main() {{\n\tConsole.print(f"{{everywhere()}} {{with_{HOST}()}}");\n}}\n')

    def test_what_does_not_fit_together_is_an_error(self):
        for message, manifest in (
                ("btrc.toml:8:1: error E0144: 'native.bindings.on.windows' isn't one of its keys, which are " + HOST,
                 f'os = ["{HOST}"]\nsymbols = []\n[native.bindings.on.windows]\nsymbols = ["everywhere"]\n'),
                ("btrc.toml:7:1: error E0144: 'native.bindings.on.beos' isn't one of its keys, which are macos, ",
                 'symbols = []\n[native.bindings.on.beos]\nsymbols = ["everywhere"]\n'),
                (f"'App.Raw' has 'everywhere' in 'symbols' and again in 'on.{OTHER}'",
                 f'symbols = ["everywhere"]\n[native.bindings.on.{OTHER}]\nsymbols = ["everywhere"]\n'),
                (f"btrc.toml:8:1: error E0144: 'native.bindings.on.{OTHER}.module' isn't one of its keys, which are ",
                 f'symbols = ["everywhere"]\n[native.bindings.on.{OTHER}]\nmodule = "App.Other"\n'),
                # A text takes the place of the entry's own, so it isn't there twice.
                ("App.Raw: cannot locate conventions file 'away.btrd'",
                 f'symbols = ["everywhere"]\n[native.bindings.on.{HOST}]\nconventions-file = "away.btrd"\n'),
                (f"btrc.toml:8:1: error E0144: 'native.bindings.on.{OTHER}.symbol' isn't one of its keys, which are ",
                 f'symbols = []\n[native.bindings.on.{OTHER}]\nsymbol = []\n')):
            with self.subTest(message=message):
                self.refuses(message, manifest, self.HEADER)


class ClassesOfResults(Interop):
    """A function that returns `void *` has the handle class that the manifest names."""

    HEADER = (
        "#include <stdio.h>\n#include <stdlib.h>\n#include <stdint.h>\n"
        "struct proxy { uint32_t id; };\nstruct other { uint32_t id; };\n"
        "static inline void *bind_object(uint32_t id) {\n"
        "    struct proxy *proxy = id ? malloc(sizeof *proxy) : NULL;\n    if (proxy) proxy->id = id;\n    return proxy;\n}\n"
        "static inline const void *look_up(uint32_t id) { (void)id; return NULL; }\n"
        "static inline struct other *other(uint32_t id) { (void)id; return NULL; }\n"
        "static inline struct proxy *same(uint32_t id) { return bind_object(id); }\n"
        "static inline uint32_t id_of(struct proxy *proxy) { return proxy->id; }\n"
        'static inline void destroy(struct proxy *proxy) {\n    printf("destroy %u\\n", (unsigned)proxy->id);\n'
        "    fflush(stdout);\n    free(proxy);\n}\n")
    RULES = BOX_RULES + (
        '\n@map(pattern = "^proxy\\\\s*\\\\*$", recTag = "struct", name = "Proxy", ownership = "unique", '
        'release = "destroy")\nhandle proxy_handle;\n'
        '\n@map(pattern = "^other\\\\s*\\\\*$", recTag = "struct", name = "Other", ownership = "borrowed")\n'
        "handle other_handle;\n")

    @staticmethod
    def entry(symbol: str, result: str) -> str:
        return f'symbols = ["{symbol}", "id_of"]\n[native.bindings.overrides.{symbol}]\nresult = "{result}"\n'

    def test_a_result_is_destroyed_as_its_class_says(self):
        for symbol in ("bind_object", "same"):
            self.prints(["7", "destroy 7", "no object"], self.entry(symbol, "handle:Proxy"), self.HEADER, (
                f"void show(u32 id) {{\n\tProxy proxy = {symbol}(id);\n\tConsole.print(id_of(proxy));\n}}\n\n"
                "void main() {\n\tshow(7);\n\ttry {\n\t\tshow(0);\n\t} catch (PlatformError error) {\n"
                '\t\tConsole.print("no object");\n\t}\n}\n'), self.RULES)

    def test_a_result_that_can_be_null(self):
        self.prints(["true", "destroy 7"], self.entry("bind_object", "nullable_handle:Proxy"), self.HEADER, (
            "void main() {\n\tProxy? none = bind_object(0);\n\tConsole.print(none == null);\n"
            "\tProxy? proxy = bind_object(7);\n}\n"), self.RULES)

    def test_a_null_from_a_function_that_never_gives_one_is_an_error(self):
        # The header says so of the first two, and the manifest of the third. A null in an object would pass every check.
        # gcc has no word for it, so there the manifest says it of the first, and the text is an optional.
        # `box_most` has another value for an error, and the manifest says that it can give null.
        self.prints(
            ["close 7", "7", "box_sure", "seven", "box_name", "close 7", "7", "box_told", "true", "true", "close 0"],
            'symbols = ["box_sure", "box_name", "box_told", "box_most", "box_open", "box_value"]\n\n'
            '[native.bindings.overrides]\nbox_told = { result = "handle:BoxHandle" }\n'
            + ('box_sure = { result = "handle:BoxHandle" }\n' if HOST == "linux" else "") +
            'box_most = { result = "nullable_handle:BoxHandle", status = "invalidErrno" }\n',
            "#pragma GCC system_header\n#ifndef __clang__\n#define _Nonnull\n#endif\n" + BOX
            + "static inline Box *_Nonnull box_sure(int32_t value) { return value ? box_open(value) : NULL; }\n"
              'static inline const char *_Nonnull box_name(int32_t value) { return value ? "seven" : NULL; }\n'
              "static inline Box *box_told(int32_t value) { return value ? box_open(value) : NULL; }\n"
              "static inline Box *box_most(void) { return NULL; }\n"
              "static inline int32_t box_value(Box *box) { return box->value; }\n",
            "string fails(Function<string()> call) {\n\ttry {\n\t\treturn call();\n\t} catch (PlatformError error) {\n"
            "\t\treturn error.operation;\n\t}\n}\n\n"
            "void main() {\n\tfor (i32 value = 7; value >= 0; value -= 7) {\n"
            '\t\tConsole.print(fails(() => f"{box_value(box_sure(value))}"));\n\t}\n'
            "\tfor (i32 value = 7; value >= 0; value -= 7) {\n\t\tConsole.print(fails(() => box_name(value)"
            + (' || "box_name"' if HOST == "linux" else "") + "));\n\t}\n"
            "\tfor (i32 value = 7; value >= 0; value -= 7) {\n"
            '\t\tConsole.print(fails(() => f"{box_value(box_told(value))}"));\n\t}\n'
            "\tConsole.print(box_most() == null);\n\tConsole.print(box_open(0) != null);\n}\n")

    def test_a_class_that_does_not_fit_is_refused(self):
        for symbol, result in (("bind_object", "handle:Nothing"), ("other", "handle:Proxy"), ("look_up", "handle:Proxy"),
                               ("id_of", "handle:Proxy")):
            with self.subTest(symbol=symbol, result=result):
                found = self.package(self.entry(symbol, result).replace(', "id_of"', ""), self.HEADER, "void main() {}\n",
                                     self.RULES)
                self.assertIn(f"result override '{result}' is incompatible with '{symbol}'", "\n".join(found.diagnostics))

    def test_an_object_that_c_keeps_needs_retain(self):
        header = self.HEADER + "static inline void lend(struct proxy **out) { (void)out; }\n"
        rules = self.RULES.replace('release = "destroy"', 'release = "destroy", outRetain = "true"')
        found = self.package('symbols = ["lend"]\n[native.bindings.overrides.lend]\nparameters = { out = "out" }\n',
                             header, "void main() {}\n", rules)
        self.assertIn("C keeps the 'proxy **' that it gives, and 'Proxy' would end it: it needs 'retain'",
                      "\n".join(found.diagnostics))


class ConstElements(Interop):
    """The C compiler agrees on the type of an array's elements, whatever is const about them."""

    HEADER = (
        "typedef struct { float x, y; } point_t;\nstruct pair { int first, second; };\ntypedef float four_t[4];\n"
        "static inline float last(const float of[4]) { return of[3]; }\n"
        "static inline void clear(float all[2]) { all[0] = all[1] = 0; }\n"
        "static inline float far(const point_t points[2]) { return points[1].x; }\n"
        "static inline int names(const char *const list[2], char *const own[2], const char *other[2]) {\n"
        "    return !list + !own + !other;\n}\n"
        "static inline int pairs(const struct pair all[2], struct pair *const each[2]) { return !all + !each; }\n"
        "static inline int four(const four_t all, const int more) { return !all + more; }\n")

    def test_the_compiler_agrees_on_each_type(self):
        self.prints(["4.5 2.5 3 2 5"], (
            'symbols = ["last", "clear", "far", "names", "pairs", "four"]\n'
            '[native.bindings.overrides]\nlast = { parameters = { of = "in_array" } }\n'
            'clear = { parameters = { all = "out_array" } }\n'
            'names = { parameters = { list = "null", own = "null", other = "null" } }\n'
            'pairs = { parameters = { all = "null", each = "null" } }\nfour = { parameters = { all = "null" } }\n'),
            self.HEADER, (
                "void main() {\n\tMemoryRange<point_t> points = MemoryRange.allocate<point_t>(2);\n"
                "\tpoints[1] = point_t(x = 2.5, y = 0.0);\n\tMemoryRange<f32> of = MemoryRange.allocate<f32>(4);\n"
                '\tof[3] = 4.5;\n\tConsole.print(f"{last(of)} {far(points)} {names()} {pairs()} {four(4)}");\n}\n'))


class LeftOut(Interop):
    """A pointer that the manifest gives as "null" is no parameter in btrc, and C gets a null pointer."""

    HEADER = (
        "#include <stdint.h>\n#include <stddef.h>\ntypedef void (*done_fn)(void *context, unsigned low, unsigned high);\n"
        "typedef union { const int *number; const char *text; } either __attribute__((__transparent_union__));\n"
        "struct unknown;\n"
        "static inline int set_timer(int timer, const long long *due, int period, done_fn done, void *context,\n"
        "                            int resume) {\n"
        "    return timer + 2 * (due == 0) + 4 * (done == 0) + 8 * (context == 0) + 100 * period + 1000 * resume;\n}\n"
        "static inline int take_all(const struct unknown *a, struct unknown **b, int (*c)(struct unknown *u, int n),\n"
        "                           either d, const char e[4], const struct unknown *f) {\n"
        "    return !a + !b + !c + !d.number + !e + !f;\n}\n"
        "static inline int64_t sum(const int32_t *from, size_t count) { return from ? *from : (int64_t)count; }\n"
        "int listed(int count, int *a, int *b) __attribute__((__nonnull__(2)));\n"
        "__attribute__((nonnull)) int each(int *a);\n")

    @staticmethod
    def leave_out(symbol: str, *names: str) -> str:
        pairs = ", ".join(f'{name} = "null"' for name in names)
        return f'symbols = ["{symbol}"]\n[native.bindings.overrides.{symbol}]\nparameters = {{ {pairs} }}\n'

    def test_c_gets_null(self):
        more = self.leave_out("take_all", *"abcdef") + BINDING.replace("App.Raw", "App.Timer") + self.leave_out(
            "set_timer", "due", "arg3", "context") + BINDING.replace("App.Raw", "App.Sum") + self.leave_out("sum", "from")
        self.prints(["6", "5215", "7"], more, self.HEADER, (
            "import App.Timer;\nimport App.Sum;\n\nvoid main() {\n\tConsole.print(take_all());\n"
            "\tConsole.print(set_timer(1, 2, 5));\n\tConsole.print(sum(7));\n}\n"))

    def test_a_list_of_arguments_ends_with_the_constant_itself(self):
        """GCC refuses null in a variable there, and a target can pass a variable of another width."""
        header = (
            "#include <stdarg.h>\n#include <stddef.h>\n#pragma GCC diagnostic error \"-Wformat\"\n"
            "__attribute__((sentinel)) static inline int count_all(const char *first, ...) {\n"
            "    int count = 0;\n    va_list list;\n    va_start(list, first);\n"
            "    for (const char *each = first; each; each = va_arg(list, const char *)) count++;\n"
            "    va_end(list);\n    return count;\n}\n")
        self.prints(["3"], (
            'symbols = ["count_all"]\n[native.bindings.overrides.count_all]\n'
            'variadic = ["const char *", "const char *", "void *"]\n'
            'parameters = { first = "text", varg0 = "text", varg1 = "text", varg2 = "null" }\n'), header,
            'void main() {\n\tConsole.print(count_all("a", "b", "c"));\n}\n')

    def test_a_parameter_that_is_never_null_is_refused(self):
        marked = self.HEADER + "int marked(int *_Nonnull a, int *b);\n"
        for symbol, name in (("marked", "a"), ("listed", "a"), ("each", "a")):
            with self.subTest(symbol=symbol, name=name):
                self.refuses(f"parameter '{name}' of '{symbol}' is never null", self.leave_out(symbol, name), marked)
        sal = "static inline int read(_In_ int *a) { return *a; }\n"
        sal += "static inline int try_read(_In_opt_ int *a) { return !a; }\n"
        rules = BOX_RULES.replace("@extends(c)", "@extends(windows)")
        for symbol, message in (("read", "parameter 'a' of 'read' is never null"), ("try_read", "")):
            result = self.package(self.leave_out(symbol, "a"), sal, "void main() {}\n", rules, check_only=True)
            self.assertIn(message, "\n".join(result.diagnostics))
            self.assertEqual(bool(message), bool(result.diagnostics), result.diagnostics)

    CONSTANTS = (
        "typedef void (*free_fn)(void *);\n#define TRANSIENT ((free_fn)-1)\n#define POLICY_SSL ((const char *)4)\n"
        "static inline int take(const char *policy, int n, free_fn done) {\n"
        "    return n + (policy == POLICY_SSL) + 2 * (done == TRANSIENT);\n}\n")

    def test_c_gets_a_constant_of_its_header(self):
        """SQLITE_TRANSIENT and CERT_CHAIN_POLICY_SSL are numbers in place of a pointer, which a program can't choose."""
        entry = 'symbols = ["take"]\n[native.bindings.overrides.take]\nparameters = { policy = "constant:%s", done = "constant:TRANSIENT" }\n'
        self.prints(["13"], entry % "POLICY_SSL", self.CONSTANTS, "void main() {\n\tConsole.print(take(10));\n}\n")
        self.refuses("'take.parameters.policy' names 'POLICY_TLS', which no header defines", entry % "POLICY_TLS", self.CONSTANTS)

    def test_a_number_is_refused(self):
        self.refuses("only a pointer of a C function can be left out, not 'period' of 'set_timer'",
                     self.leave_out("set_timer", "due", "done", "context", "period"), self.HEADER)


class Methods(Interop):
    """`<type>_<method>` is a function in a table that an object of that type leads to: in COM, in Apple's plugins and in
    PipeWire, each by its own way."""

    HEADER = (
        "#include <stdint.h>\n#include <stddef.h>\ntypedef int32_t HRESULT;\ntypedef float FLOAT;\n"
        "typedef struct Unit Unit;\ntypedef struct UnitVtbl {\n    HRESULT (*Add)(Unit *This, int32_t by, int32_t *sum);\n"
        "    void (*Reset)(Unit *This);\n    FLOAT (*Share)(Unit *This, uint8_t of);\n    int32_t (*Gone)(Unit *This);\n"
        "    Unit *(*Other)(Unit *This);\n    HRESULT (*Fill)(Unit *This, uint8_t *data, size_t size);\n} UnitVtbl;\n"
        "struct Unit { const struct UnitVtbl *lpVtbl; int32_t sum; };\n"
        "static HRESULT unit_add(Unit *This, int32_t by, int32_t *sum) {\n"
        "    if (by < 0) return -5;\n    *sum = This->sum += by;\n    return 0;\n}\n"
        "static void unit_reset(Unit *This) { This->sum = 0; }\n"
        "static FLOAT unit_share(Unit *This, uint8_t of) { return (float)This->sum / (float)of; }\n"
        "static Unit *unit_other(Unit *This) { return This; }\n"
        "static HRESULT unit_fill(Unit *This, uint8_t *data, size_t size) {\n"
        "    for (size_t i = 0; i < size; i++) data[i] = (uint8_t)This->sum;\n    return 0;\n}\n"
        "static inline Unit *unit_make(void) {\n    static const UnitVtbl table = { unit_add, unit_reset, unit_share, NULL,\n"
        "        unit_other, unit_fill };\n    static Unit unit = { &table, 0 };\n    return &unit;\n}\n"
        "typedef struct Plugin {\n    void *reserved;\n    int32_t (*Count)(void *self, int32_t from);\n} Plugin;\n"
        "static int32_t plugin_count(void *self, int32_t from) { return from + (((Plugin **)self)[0]->reserved != NULL); }\n"
        "static inline Plugin **plugin_make(void) {\n    static Plugin plugin = { NULL, plugin_count };\n"
        "    static Plugin *made = &plugin;\n    return &made;\n}\n"
        "struct face { const char *type; uint32_t version; struct { const void *funcs; void *data; } cb; };\n"
        "struct pw_core;\nstruct pw_core_methods {\n    uint32_t version;\n    int32_t (*sync)(void *object, int32_t seq);\n"
        "    int32_t (*ping)(void *object);\n};\n"
        "static int32_t core_sync(void *object, int32_t seq) { return *(int32_t *)object + seq; }\n"
        "static inline struct pw_core *core_make(int32_t all) {\n    static int32_t base = 40;\n"
        "    static const struct pw_core_methods methods = { 0, core_sync, NULL };\n"
        "    static struct face full = { \"core\", 3, { &methods, &base } };\n"
        "    static struct face bare = { \"core\", 3, { NULL, NULL } };\n"
        "    return (struct pw_core *)(all ? &full : &bare);\n}\n")
    RULES = BOX_RULES + "".join(
        f'\n@map(pattern = "{pattern}", name = "{name}", ownership = "borrowed")\nhandle {name.lower()}_handle;\n'
        for pattern, name in (("^Unit\\\\s*\\\\*$", "Unit"), ("^Plugin\\\\s*\\\\*\\\\s*\\\\*$", "Plugin"))) + (
        '\n@map(kind = "status", types = "HRESULT", check = "negative", consumes = "true")\nrule hresult;\n')
    CORE = (
        '[native.bindings.resources.Core]\ntypes = ["struct pw_core"]\nownership = "borrowed"\n'
        'methods = { record = "struct face", table = "cb.funcs", functions = "struct {type}_methods", first = "cb.data" }\n')
    MADE = '"unit_make", "plugin_make", "core_make"'

    def test_the_header_says_all_of_a_method(self):
        self.prints(
            ["5 12 6 1", "-5", "3 3", "0 0", "4 47"],
            f'symbols = [{self.MADE}, "Unit_Add", "Unit_Reset", "Unit_Share", "Unit_Other", "Unit_Fill", "Plugin_Count", '
            '"pw_core_sync"]\n[native.bindings.overrides]\nUnit_Add = { parameters = { sum = "out" } }\n'
            'Unit_Other = { result = "handle:Unit" }\nunit_make = { result = "handle:Unit" }\n'
            'plugin_make = { result = "handle:Plugin" }\ncore_make = { result = "handle:Core" }\n'
            'pw_core_sync = { realtime = true }\n' + self.CORE, self.HEADER,
            "@realtime i32 later(Core core) {\n\treturn pw_core_sync(core, 7);\n}\n\n"
            "void main() {\n\tUnit unit = unit_make();\n\ti32 first = Unit_Add(unit, 5);\n"
            "\ti32 second = Unit_Add(Unit_Other(unit), 7);\n"
            '\tConsole.print(f"{first} {second} {Unit_Share(unit, 2)} {Unit_Share(unit, 12)}");\n'
            "\ttry {\n\t\tUnit_Add(unit, -1);\n\t} catch (PlatformError error) {\n\t\tConsole.print(error.code);\n\t}\n"
            "\tUnit_Reset(unit);\n\ti32 third = Unit_Add(unit, 3);\n\tMemoryRange<u8> data = MemoryRange.allocate<u8>(2);\n"
            '\tUnit_Fill(unit, data);\n\tConsole.print(f"{data[0]} {data[1]}");\n'
            "\tUnit_Reset(unit);\n\tUnit_Fill(unit, data);\n"
            '\tConsole.print(f"{data[0]} {later(core_make(0))}");\n'
            '\tConsole.print(f"{Plugin_Count(plugin_make(), 4)} {later(core_make(1))}");\n}\n', self.RULES)

    def test_a_method_that_is_not_there_is_an_error_before_the_call(self):
        self.prints(
            ["Unit_Gone", "pw_core_ping", "pw_core_sync"],
            f'symbols = [{self.MADE}, "Unit_Gone", "pw_core_ping", "pw_core_sync"]\n[native.bindings.overrides]\n'
            'unit_make = { result = "handle:Unit" }\nplugin_make = { result = "handle:Plugin" }\n'
            'core_make = { result = "handle:Core" }\n' + self.CORE, self.HEADER,
            "void main() {\n" + "".join(
                f"\ttry {{\n\t\ti32 got = {call};\n\t}} catch (PlatformError error) {{\n\t\tConsole.print(error.operation);\n\t}}\n"
                for call in ("Unit_Gone(unit_make())", "pw_core_ping(core_make(1))", "pw_core_sync(core_make(0), 1)"))
            + "}\n", self.RULES)

    def test_a_method_that_the_header_does_not_have(self):
        for name in ("Unit_Nothing", "Nothing_Add", "pw_core_nothing", "pw_other_sync", "Unit_", "_Add"):
            with self.subTest(name=name):
                self.refuses(f"symbol '{name}' not found in declared headers/sources", f'symbols = ["{name}"]\n' + self.CORE,
                             self.HEADER)

    # A machine is a unit with more functions, as an interface in COM is with those of its base before its own.
    MACHINE = HEADER + (
        "#include <stdarg.h>\ntypedef struct Machine Machine;\ntypedef struct { int32_t x; double y; } Pair;\n"
        "typedef struct MachineVtbl {\n    HRESULT (*Add)(Machine *This, int32_t by, int32_t *sum);\n"
        "    void (*Reset)(Machine *This);\n    FLOAT (*Share)(Machine *This, uint8_t of);\n"
        "    int32_t (*Gone)(Machine *This);\n    Machine *(*Other)(Machine *This);\n"
        "    HRESULT (*Fill)(Machine *This, uint8_t *data, size_t size);\n    HRESULT (*Open)(Machine *This, int which, void **made);\n"
        "    Pair (*Both)(Machine *This, Pair more);\n    int (*All)(Machine *This, int count, ...);\n} MachineVtbl;\n"
        "struct Machine { const MachineVtbl *lpVtbl; int32_t sum; };\n"
        "static HRESULT machine_open(Machine *This, int which, void **made) {\n"
        "    *made = which ? (void *)unit_make() : (void *)This;\n    return 0;\n}\n"
        "static Pair machine_both(Machine *This, Pair more) { more.x += This->sum; return more; }\n"
        "static int machine_all(Machine *This, int count, ...) {\n    va_list rest;\n    va_start(rest, count);\n"
        "    int sum = This->sum;\n    for (int i = 0; i < count; i++) sum += va_arg(rest, int);\n    va_end(rest);\n"
        "    return sum;\n}\n"
        "static inline Machine *machine_make(void) {\n    static const MachineVtbl table = { .Open = machine_open,\n"
        "        .Both = machine_both, .All = machine_all };\n    static Machine machine = { &table, 30 };\n    return &machine;\n}\n"
        "static inline int32_t sum_of(Unit *unit) { return unit->sum; }\n")

    def test_one_function_of_a_header_with_several_classes(self):
        rules = self.RULES + (
            '\n@map(pattern = "^Machine\\\\s*\\\\*$", name = "Machine", ownership = "borrowed")\nhandle machine_handle;\n')
        entry = (
            'symbols = ["machine_make", "openUnit", "openMachine", "Machine_Both", "Machine_All", "sum_of", "sumOf"]\n'
            '[native.bindings.overrides]\nmachine_make = { result = "handle:Machine" }\n'
            'openUnit = { of = "Machine_Open", parameters = { made = "out_handle:Unit" } }\n'
            'openMachine = { of = "Machine_Open", parameters = { made = "out_handle:Machine" } }\n'
            'Machine_All = { variadic = ["int", "int"] }\nsumOf = { of = "sum_of", parameters = { unit = "handle:%s" } }\n')
        self.prints(
            ["0 30 30", "32 2.5", "41"], entry % "Machine", self.MACHINE,
            "void main() {\n\tMachine machine = machine_make();\n"
            '\tConsole.print(f"{sum_of(openUnit(machine, 1))} {sumOf(openMachine(machine, 0))} {sumOf(machine)}");\n'
            "\tPair both = Machine_Both(machine, Pair(2, 2.5));\n"
            '\tConsole.print(f"{both.x} {both.y}");\n\tConsole.print(Machine_All(machine, 2, 5, 6));\n}\n', rules)
        # A plugin's functions don't begin with those of a unit, so none stands for one.
        found = self.package(entry % "Plugin", self.MACHINE, "void main() {}\n", rules)
        self.assertIn("override 'handle:Plugin' is incompatible with 'sum_of'", "\n".join(found.diagnostics))


class FieldTypes(Interop):
    """A field of a struct has the type that the header says."""

    HEADER = (
        "#include <stdbool.h>\n#include <stdint.h>\n#include <stddef.h>\ntypedef uint16_t port;\n"
        "typedef enum { LOW = -1, HIGH = 1 } level;\nstruct pair { float x; double y; };\ntypedef struct pair pair_t;\n"
        "typedef struct { port at; level now; size_t size; bool on; pair_t both; int list[2]; void *more; } state_t;\n"
        "static inline void change(state_t *state) {\n    state->at++;\n    state->now = LOW;\n    state->size *= 2;\n"
        "    state->on = !state->on;\n}\n"
        "static inline pair_t turned(pair_t pair) { pair_t made = {(float)pair.y, pair.x}; return made; }\n")

    def test_a_field_has_the_type_of_the_header(self):
        self.prints(
            ["1 65535 false", "2 0 -1 6 true", "2.5 1.5"], 'symbols = ["change", "turned"]\n', self.HEADER,
            "void main() {\n\tstate_t state = state_t();\n\tstate.at = u16(65535);\n\tstate.now = 1;\n"
            '\tstate.size = 3;\n\tConsole.print(f"{state.now} {state.at} {state.on}");\n\tchange(state);\n'
            '\tConsole.print(f"2 {state.at} {state.now} {state.size} {state.on}");\n'
            "\tpair_t pair = turned(pair_t(f32(1.5), 2.5));\n"
            '\tConsole.print(f"{pair.x} {pair.y}");\n}\n')

    def test_a_fact_about_a_field_that_the_struct_has_not(self):
        self.refuses("no field or parameter is named 'state_t.missing'",
                     'symbols = ["change"]\n[native.bindings.fields]\n"state_t.missing" = "any"\n', self.HEADER)


class StructsOfObjectiveC(Interop):
    """No C file can include the headers of Metal, so the binding's C declares their structures itself."""

    @live_macos
    def test_a_method_takes_and_gives_a_structure(self):
        row = "MTLRenderPassColorAttachmentDescriptor"
        flat = "MTLTextureDescriptor.texture2DDescriptorWithPixelFormat:width:height:mipmapped:"
        manifest = (
            'symbols = []\n[[native.bindings]]\nmodule = "App.Metal"\nconventions = "apple"\n'
            'sdk-header = ["objc/runtime.h", "Metal/MTLRenderPass.h", "Metal/MTLTexture.h"]\n'
            f'symbols = ["MTLRenderPassDescriptor.renderPassDescriptor", "MTLRenderPassDescriptor.colorAttachments", "{flat}", '
            f'"{row}Array.objectAtIndexedSubscript:", "{row}.clearColor", "{row}.setClearColor:", '
            '"MTLTextureDescriptor.pixelFormat", "MTLPixelFormatRGBA8Unorm", '
            '"MTLTexture.getBytes:bytesPerRow:fromRegion:mipmapLevel:"]\n[native.bindings.overrides.'
            '"MTLTexture.getBytes:bytesPerRow:fromRegion:mipmapLevel:"]\nparameters = { pixelBytes = "raw_buffer" }\n')
        self.prints(["0.25 0.5 0.75 1", "70"], manifest, "", (
            "import App.Metal;\n\nvoid main() {\n\tMTLRenderPassDescriptor pass = MTLRenderPassDescriptor_renderPassDescriptor();\n"
            f"\t{row} first = {row}Array_objectAtIndexedSubscript(MTLRenderPassDescriptor_colorAttachments(pass), 0);\n"
            f"\t{row}_setClearColor(first, MTLClearColor(0.25, 0.5, 0.75, 1.0));\n\tMTLClearColor color = {row}_clearColor(first);\n"
            '\tConsole.print(f"{color.red} {color.green} {color.blue} {color.alpha}");\n'
            f"\tMTLTextureDescriptor flat = {flat.replace('.', '_').replace(':', '_')[:-1]}(MTLPixelFormatRGBA8Unorm(), 4, 4, false);\n"
            "\tConsole.print(MTLTextureDescriptor_pixelFormat(flat));\n}\n"))


    def test_the_copy_of_a_structure_has_the_limit_of_its_header(self):
        language, blocks = loader.load(ROOT / "spec"), {}
        conv, part = conventions.load_conventions(language)["c"], conventions.load_surface(language).part
        unit = read_text(
            "#pragma pack(push, 2)\ntypedef struct { char pitch; double length; } note_t;\n#pragma pack(pop)\n"
            "struct chord { double length; };\n", ["note_t", "chord"])[0]
        unit.objc_types |= {"note_t", "chord"}
        for ref in (RawTypeRef("note_t", "note_t"), RawTypeRef("chord", "chord", c_tag="struct")):
            bind_checks.in_c(conv, unit, ref, blocks, partial(part, "module"))
        self.assertEqual({
            "note_t": '@externRecordCopy("note_t", "note_t", " char pitch; double length;", ", 2");',
            "struct chord": '@externTagCopy("struct chord", "struct_chord", " double length;", "");'}, blocks)

    @live_macos
    def test_a_function_and_a_variable_of_an_objective_c_header(self):
        self.prints(["true", "true", "true"], (
            'symbols = []\n[[native.bindings]]\nmodule = "App.Metal"\n'
            'sdk-header = ["objc/runtime.h", "Foundation/NSString.h", "Metal/MTLDevice.h", "Metal/MTLCommandBuffer.h"]\n'
            'symbols = ["MTLCreateSystemDefaultDevice", "MTLDevice.hasUnifiedMemory", "MTLCommandBufferErrorDomain", '
            '"NSString.length"]\n[native.bindings.resources]\nMTLObject = { types = ["id"], prefixes = ["MTL"] }\n'), "", (
            "import App.Metal;\n\nvoid main() {\n\tMTLObject? device = MTLCreateSystemDefaultDevice();\n"
            "\tConsole.print(device != null);\n\tif (device != null) {\n"
            "\t\tConsole.print(MTLDevice_hasUnifiedMemory(device));\n\t}\n"
            "\tNSString domain = MTLCommandBufferErrorDomain();\n\tConsole.print(NSString_length(domain) > 5);\n}\n"))


class MethodsOfObjectiveC(Interop):
    """A method is named by the class that gets the message, wherever the headers declare it."""

    @staticmethod
    def entry(symbols: str, tables: str = "") -> str:
        listed = ", ".join(f'"{name}"' for name in symbols.split())
        return ('symbols = []\n[[native.bindings]]\nmodule = "App.Kit"\nsdk-header = ["objc/runtime.h", '
                '"Foundation/Foundation.h", "AppKit/NSMenuItem.h"]\n'
                f"symbols = [{listed}]\n[native.bindings.resources]\nText = {{ types = [\"NSString\"] }}\n"
                f'Any = {{ types = ["id"], prefixes = ["NS"] }}\n{tables}')

    def runs(self, lines: list[str], entry: str, program: str) -> None:
        self.prints(lines, entry, "", f"import App.Kit;\n\nvoid main() {{\n{program}}}\n")

    @live_macos
    def test_a_class_gets_the_methods_of_its_superclass_and_protocols(self):
        self.runs(["1", "true"], self.entry(
            "NSMutableArray.new NSMutableArray.addObject: NSMutableArray.count NSMutableArray.isEqual:"), (
            "\tAny? list = NSMutableArray_new();\n\tif (list != null) {\n\t\tNSMutableArray_addObject(list, list);\n"
            "\t\tConsole.print(NSMutableArray_count(list));\n"
            "\t\tConsole.print(NSMutableArray_isEqual(list, list));\n\t}\n"))

    @live_macos
    def test_a_property_with_a_getter_leaves_its_name_to_a_method(self):
        self.runs(["true"], self.entry("NSMenuItem.separatorItem NSMenuItem.isSeparatorItem"), (
            "\tConsole.print(NSMenuItem_isSeparatorItem(NSMenuItem_separatorItem()));\n"))

    @live_macos
    def test_a_name_of_a_class_method_and_of_another_says_which(self):
        self.refuses("bind '+NSThread.isMainThread' or '-NSThread.isMainThread'", self.entry("NSThread.isMainThread"), "")
        self.runs(["true", "true"], self.entry("+NSThread.isMainThread -NSThread.isMainThread NSThread.currentThread"), (
            "\tConsole.print(NSThread_isMainThread());\n"
            "\tConsole.print(NSThread_isMainThread_1(NSThread_currentThread()));\n"))

    @live_macos
    def test_an_override_names_the_class_of_an_id(self):
        self.runs(["5", "true", "true"], self.entry(
            "NSString.stringWithUTF8String: NSString.length NSArray.arrayWithObject: NSArray.objectAtIndex: "
            "NSMenuItem.new NSMenuItem.target NSMenuItem.setTarget:", (
                '[native.bindings.overrides]\n"NSArray.arrayWithObject:" = { parameters = { anObject = "handle:Text" } }\n'
                '"NSArray.objectAtIndex:" = { result = "nullable_handle:Text" }\n'
                '"NSMenuItem.setTarget:" = { parameters = { target = "nullable_handle:Clicked" } }\n'
                '[[native.bindings.delegates]]\nname = "Clicked"\nobjc-name = "BtrcTestClicked"\nsuper = "NSObject"\nthread = "ui"\n'
                'methods = [{ name = "onClick", selector = "onClick:", c-result = "void", result = "void", params = '
                '[{ name = "sender", c-type = "uintptr_t", type = "u64" }] }]\n')), (
            '\tText? five = NSString_stringWithUTF8String("fünf!");\n\tif (five == null) {\n\t\treturn;\n\t}\n'
            "\tText? first = NSArray_objectAtIndex(NSArray_arrayWithObject(five), 0);\n"
            "\tif (first != null) {\n\t\tConsole.print(NSString_length(first));\n\t}\n"
            "\tAny? item = NSMenuItem_new();\n\tif (item == null) {\n\t\treturn;\n\t}\n"
            "\tClicked clicked = Clicked((u64 sender) => {});\n\ttry {\n\t\tNSMenuItem_setTarget(item, clicked);\n"
            "\t\tConsole.print(NSMenuItem_target(item) != null);\n\t\tNSMenuItem_setTarget(item, null);\n"
            "\t\tConsole.print(NSMenuItem_target(item) == null);\n\t} finally {\n\t\tclicked.close();\n\t}\n"))

    @live_macos
    def test_a_method_takes_a_block(self):
        work = '[[native.bindings.callbacks]]\nname = "Work"\nmode = "objcBlock"\nthread = "caller"\nc-result = "void"\n'
        rule = ('[native.bindings.overrides]\n"NSBlockOperation.blockOperationWithBlock:" = { parameters = '
                '{ block = "callback_fn:Work" } }\n')
        symbols = "NSBlockOperation.blockOperationWithBlock: NSBlockOperation.start"
        self.runs(["ran", "true"], self.entry(symbols + " NSBlockOperation.isFinished", rule + work), (
            '\tWork work = Work(() => Console.print("ran"));\n\ttry {\n'
            "\t\tAny operation = NSBlockOperation_blockOperationWithBlock(work);\n\t\tNSBlockOperation_start(operation);\n"
            "\t\tConsole.print(NSBlockOperation_isFinished(operation));\n\t} finally {\n\t\twork.close();\n\t}\n"))
        for changed, message in (
                (work + 'params = [{ name = "count", c-type = "int" }]\n', "takes (), not (int)"),
                (work.replace("void", "int"), "gives void, not int"),
                (work.replace('mode = "objcBlock"\n', "") + 'params = [{ name = "data", c-type = "void *", role = "context" }]\n',
                 "takes a callback that the binding declares with mode = \"objcBlock\", not 'Work'")):
            with self.subTest(message=message):
                self.refuses(f"'block' of 'NSBlockOperation.blockOperationWithBlock:' {message}",
                             self.entry(symbols, rule + changed), "")

    @live_macos
    def test_an_object_of_the_programs_own_class_is_one_of_its_superclass(self):
        """An operation whose `main` is a closure goes wherever Objective-C wants an operation."""
        own = ('Work = { types = ["NSOperation"] }\n[[native.bindings.delegates]]\nname = "Job"\nthread = "ui"\n'
               'objc-name = "BtrcTestJob"\nsuper = "%s"\nmethods = [{ name = "onRun", selector = "main" }]\n')
        symbols = "NSOperation.start NSOperation.isFinished NSOperation.addDependency: NSOperation.dependencies NSArray.count"
        program = (
            "\ti64 ran = 0;\n\tJob job = Job(() => { ran += 1; });\n\ttry {\n\t\tWork last = Job(() => { ran += 10; });\n"
            "\t\tNSOperation_addDependency(last, job);\n\t\tConsole.print(NSArray_count(NSOperation_dependencies(last)));\n"
            "\t\tNSOperation_start(job);\n\t\tNSOperation_start(last);\n"
            '\t\tConsole.print(f"{ran} {NSOperation_isFinished(job)} {last.rawAddress() != 0}");\n'
            "\t} finally {\n\t\tjob.close();\n\t}\n")
        for above in ("NSOperation", "NSBlockOperation"):  # the second is an operation too, and has no class of its own here
            with self.subTest(above=above):
                self.runs(["1", "11 true true"], self.entry(symbols, own % above).replace(', prefixes = ["NS"]', ""), program)

    @live_macos
    def test_a_method_and_a_block_give_an_object(self):
        """Its caller gets an object that lives until the pool ends, and owns the one of a method such as `copy`. Then
        the program is the only owner again. A closure that gives none, or a closed one, gives null."""
        own = ('Thing = { types = ["NSObject"] }\nPool = { types = ["NSAutoreleasePool"], ownership = "borrowed" }\n'
               '[native.bindings.overrides]\n"NSObject.autoContentAccessingProxy" = { result = "nullable_handle:Thing" }\n'
               '"NSObject.copy" = { result = "nullable_handle:Thing" }\n'
               '"NSExpression.expressionValueWithObject:context:" = { result = "nullable_handle:Thing" }\n'
               '"NSExpression.expressionForBlock:arguments:" = { parameters = { block = "callback_fn:Work" } }\n'
               '[[native.bindings.callbacks]]\nname = "Work"\nmode = "objcBlock"\nthread = "ui"\nc-result = "id"\nresult = "handle:Thing"\n'
               'params = [{ name = "a", c-type = "id", role = "handle", handle = "Any" }, '
               '{ name = "b", c-type = "id", role = "handle", handle = "Any" }, '
               '{ name = "c", c-type = "id", role = "handle", handle = "Any" }]\n'
               '[[native.bindings.delegates]]\nname = "Giver"\nobjc-name = "BtrcTestGiver"\nthread = "ui"\nmethods = [\n'
               '\t{ name = "onCopy", selector = "copyWithZone:", result = "handle:Thing", params = '
               '[{ name = "zone", c-type = "uintptr_t", type = "u64" }] },\n'
               '\t{ name = "onProxy", selector = "autoContentAccessingProxy", result = "nullable_handle:Thing" },\n]\n')
        self.runs(["1", "true true true false", "true", "1"], self.entry(
            "NSObject.new NSObject.retainCount NSObject.autoContentAccessingProxy NSObject.copy NSAutoreleasePool.new NSAutoreleasePool.drain "
            "NSExpression.expressionForBlock:arguments: NSExpression.expressionValueWithObject:context:", own), (
            "\tThing? made = NSObject_new();\n\tif (made == null) {\n\t\treturn;\n\t}\n\tThing thing = made;\n"
            "\tConsole.print(NSObject_retainCount(thing));\n"
            "\tPool? pool = NSAutoreleasePool_new();\n"
            "\tpart(thing);\n"
            "\tif (pool != null) {\n\t\tNSAutoreleasePool_drain(pool);\n\t}\n"
            "\tConsole.print(NSObject_retainCount(thing));\n}\n\n"
            "void part(Thing thing) {\n\tbool some = true;\n"
            "\tGiver giver = Giver((u64 zone) => thing, () => some ? thing : null);\n\ttry {\n"
            "\t\tbool lent = same(NSObject_autoContentAccessingProxy(giver), thing);\n"
            "\t\tbool copied = same(NSObject_copy(giver), thing);\n\t\tsome = false;\n"
            '\t\tConsole.print(f"{lent} {copied} {worked(thing)} {NSObject_autoContentAccessingProxy(giver) != null}");\n'
            "\t} finally {\n\t\tgiver.close();\n\t}\n\tConsole.print(NSObject_retainCount(thing) > 1);\n}\n\n"
            "bool worked(Thing thing) {\n\tWork work = Work((Any? a, Any? b, Any? c) => thing);\n\ttry {\n"
            "\t\treturn same(NSExpression_expressionValueWithObject_context("
            "NSExpression_expressionForBlock_arguments(work, null), null, null), thing);\n"
            "\t} finally {\n\t\twork.close();\n\t}\n}\n\n"
            "bool same(Thing? one, Thing other) {\n"
            "\treturn one != null && one.rawAddress() == other.rawAddress();\n"))
        self.refuses("callback 'Work' can't give an object of 'Thing'", self.entry("NSObject.new", (
            'Thing = { types = ["NSObject"] }\n[[native.bindings.callbacks]]\nname = "Work"\nthread = "ui"\nresult = "handle:Thing"\n'
            'params = [{ name = "data", c-type = "void *", role = "context" }]\n')), "")

    @live_macos
    def test_a_header_says_who_owns_an_object(self):
        header = (
            "#include <CoreFoundation/CoreFoundation.h>\n"
            "static inline CFArrayRef made(void) { return CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks); }\n"
            "CF_RETURNS_RETAINED static inline CFArrayRef box_get(void) { return made(); }\n"
            "static inline CFArrayRef box_all(void) CF_RETURNS_RETAINED;\n"
            "static inline CFArrayRef box_all(void) { return made(); }\n"
            "static CFArrayRef kept;\n"
            "static inline CFArrayRef box_copy(void) CF_RETURNS_NOT_RETAINED;\n"
            "static inline CFArrayRef box_copy(void) { if (!kept) kept = made(); return kept; }\n"
            "static inline void box_lend(CFArrayRef *CF_RETURNS_NOT_RETAINED out) { *out = box_copy(); }\n"
            "static inline void box_give(CFArrayRef *CF_RETURNS_RETAINED out) { *out = made(); }\n"
            "static inline int64_t box_owners(CFArrayRef box) { return CFGetRetainCount(box); }\n")
        for name, owners in (("box_get", 1), ("box_all", 1), ("box_copy", 2), ("box_lend", 2), ("box_give", 1)):
            with self.subTest(name=name):
                self.prints([str(owners)], (
                    'symbols = []\n[[native.bindings]]\nmodule = "App.Box"\nheader = ["box.h"]\n'
                    f'symbols = ["{name}", "box_owners"]\n[native.bindings.resources]\nBox = {{ types = ["CFArrayRef"] }}\n'
                    + f'[native.bindings.overrides.{name}]\nparameters = {{ out = "out" }}\n' * (name in ("box_lend", "box_give"))
                    + '[[native.libraries]]\nframework = "CoreFoundation"\n'),
                    header, (
                    f"import App.Box;\n\nvoid main() {{\n\tBox? box = {name}();\n\tif (box != null) {{\n"
                    "\t\tConsole.print(box_owners(box));\n\t}\n}\n"))


class Resources(Interop):
    """`[native.bindings.resources]` says which class holds a library's objects, and which function ends one."""

    HEADER = (
        "#include <stdio.h>\n#include <stdlib.h>\n#include <stdint.h>\n"
        "typedef struct lib_db { int32_t number; int32_t count; } lib_db;\ntypedef struct lib_row lib_row;\n"
        "typedef struct lib_db lib_file;\ntypedef enum { LIB_OK, LIB_FULL } lib_result;\ntypedef uint32_t lib_port;\n"
        "static inline lib_db *lib_open(int32_t number) {\n    lib_db *db = number ? malloc(sizeof *db) : NULL;\n"
        "    if (db) *db = (lib_db){ number, 1 };\n    return db;\n}\n"
        "static inline lib_file *lib_file_open(int32_t number) { return lib_open(number); }\n"
        "static inline lib_db *lib_retain(lib_db *db) { db->count++; return db; }\n"
        "static inline void lib_release(lib_db *db) {\n"
        '    printf("release %d, %d left\\n", (int)db->number, (int)--db->count);\n    fflush(stdout);\n}\n'
        'static inline void lib_close(lib_db *db) { printf("close %d\\n", (int)db->number); fflush(stdout); free(db); }\n'
        "static inline lib_row *lib_first(lib_db *db) { return (lib_row *)db; }\n"
        "static inline int32_t lib_number(const lib_db *db) { return db->number; }\n"
        "static inline int32_t lib_row_number(const lib_row *row) { return ((const lib_db *)row)->number; }\n"
        "static inline lib_result lib_fill(int32_t count) { return count > 2 ? LIB_FULL : LIB_OK; }\n"
        "static inline lib_result lib_state(void) { return LIB_FULL; }\n"
        "static inline lib_port lib_connect(void) { return 9; }\n"
        'static inline void lib_leave(lib_port port) { printf("leave %u\\n", (unsigned)port); fflush(stdout); }\n')

    @staticmethod
    def entry(symbols: str, tables: str) -> str:
        listed = ", ".join(f'"{name}"' for name in symbols.split())
        return ('symbols = []\n[[native.bindings]]\nmodule = "App.Lib"\nheader = ["box.h"]\n'
                f"symbols = [{listed}]\n{tables}")

    def runs(self, lines: list[str], symbols: str, tables: str, program: str) -> None:
        self.prints(lines, self.entry(symbols, tables), self.HEADER, f"import App.Lib;\n\nvoid main() {{\n{program}}}\n")

    def test_an_object_ends_with_its_owner(self):
        self.runs(["4", "4", "close 4"], "lib_open lib_number lib_first lib_row_number", (
            '[native.bindings.resources]\nDatabase = { types = ["lib_db"], release = "lib_close" }\n'
            'Row = { types = ["lib_row"], ownership = "borrowed" }\n'), (
            "\tDatabase? database = lib_open(4);\n\tif (database != null) {\n\t\tConsole.print(lib_number(database));\n"
            "\t\tRow? row = lib_first(database);\n\t\tif (row != null) {\n"
            "\t\t\tConsole.print(lib_row_number(row));\n\t\t}\n\t}\n"))

    def test_without_types_a_class_has_the_name_of_its_type(self):
        self.runs(["true", "close 5"], "lib_open", (
            '[native.bindings.resources]\nlib_db = { release = "lib_close", nullable = true }\n'),
            "\tlib_db? none = lib_open(0);\n\tConsole.print(none == null);\n\tlib_db? database = lib_open(5);\n")

    def test_a_counted_object_is_retained_for_each_owner(self):
        self.runs(["6", "release 6, 1 left", "release 6, 0 left"], "lib_open lib_first", (
            '[native.bindings.resources]\nDatabase = { types = ["lib_db", "lib_row"], retain = "lib_retain", '
            'release = "lib_release" }\n[native.bindings.overrides]\n'
            'lib_open = { result = "owned" }\nlib_first = { result = "borrowed" }\n'), (
            "\tDatabase? database = lib_open(6);\n\tif (database != null) {\n"
            "\t\tDatabase? again = lib_first(database);\n\t\tConsole.print(\"6\");\n\t}\n"))

    def test_an_object_can_be_a_number(self):
        self.runs(["leave 9"], "lib_connect", (
            '[native.bindings.resources]\nPort = { types = ["lib_port"], release = "lib_leave" }\n'),
            "\tPort port = lib_connect();\n")

    def test_a_result_that_is_an_error_throws(self):
        self.runs(["full", "1"], "lib_fill lib_state", (
            'errors = { lib_result = "nonZero" }\ninfallible = ["lib_state"]\n'), (
            "\tlib_fill(1);\n\ttry {\n\t\tlib_fill(3);\n\t} catch (PlatformError error) {\n"
            '\t\tConsole.print("full");\n\t}\n\tConsole.print(lib_state());\n'))

    def test_what_does_not_fit_together_is_an_error(self):
        for message, line in (
                ("btrc.toml:12:1: error E0144: 'native.bindings.resources.Database.close' isn't one of its keys, "
                 "which are module, types, prefixes, ownership, retain, release", 'Database = { close = "lib_close" }'),
                ("btrc.toml:12:1: error E0144: 'native.bindings.resources.Database.types' has to be a list",
                 'Database = { types = "lib_db" }'),
                ("btrc.toml:12:1: error E0144: 'shared' in 'native.bindings.resources.Database.ownership' "
                 "isn't one of unique, counted, borrowed", 'Database = { types = ["lib_db"], ownership = "shared" }'),
                ("resource 'Database': 'release' ends the one owner",
                 'Database = { types = ["lib_db"], retain = "lib_retain" }'),
                ("resource 'Database' needs 'release'", 'Database = { types = ["lib_db"] }'),
                ("no header of the binding declares 'lib_database'",
                 'Database = { types = ["lib_database"], release = "lib_close" }'),
                ("resource 'Database' has pointers and numbers",
                 'Database = { types = ["lib_db", "lib_port"], ownership = "borrowed" }')):
            with self.subTest(message=message):
                self.refuses(message, self.entry("lib_open", f"[native.bindings.resources]\n{line}\n"), self.HEADER)

    @live_macos
    def test_a_class_can_hold_objects_of_core_foundation_and_of_objective_c(self):
        self.prints(["true", "true"], (
            'symbols = []\n[[native.bindings]]\nmodule = "App.Lists"\n'
            'sdk-header = ["objc/runtime.h", "CoreFoundation/CFBase.h", '
            '"Foundation/NSString.h", "Foundation/NSError.h"]\n'
            'symbols = ["NSString.stringWithUTF8String:", "NSString.stringWithContentsOfFile:encoding:error:", '
            '"CFCopyDescription"]\n'
            '[native.bindings.resources]\nAny = { types = ["CFTypeRef", "id"], prefixes = ["CF", "NS"] }\n'), "", (
            "import App.Lists;\n\nvoid main() {\n\tfor (i64 i = 0; i < 2; i += 1) {\n"
            '\t\tAny? path = NSString_stringWithUTF8String("/no such file");\n\t\tif (path == null) {\n'
            "\t\t\treturn;\n\t\t}\n"
            "\t\tvar (text, error) = NSString_stringWithContentsOfFile_encoding_error(path, 4);\n"
            "\t\tConsole.print(text == null && error != null);\n\t\tif (error != null) {\n"
            "\t\t\tAny? described = CFCopyDescription(error);\n\t\t}\n\t}\n}\n"))


class SharedClasses(Interop):
    """A binding can take the class of an object from another one, so a program has one class for it."""

    OWNER = 'symbols = ["lib_open"]\n[native.bindings.resources]\nDatabase = { types = ["lib_db"], release = "lib_close" }\n'
    PROGRAM = (
        "\tDatabase? database = lib_open(4);\n\tif (database != null) {\n\t\tConsole.print(lib_number(database));\n\t}\n"
        "\tDatabase? file = lib_file_open(6);\n\tif (file != null) {\n\t\tConsole.print(lib_number(file));\n\t}\n")

    @staticmethod
    def more(module: str, facts: str = "", symbols: str = '"lib_number", "lib_file_open"') -> str:
        return ('[[native.bindings]]\nmodule = "App.More"\nheader = ["box.h"]\n'
                f'symbols = [{symbols}]\n[native.bindings.resources]\nDatabase = {{ module = "{module}"{facts} }}\n')

    def test_a_binding_takes_a_class_from_one_above(self):
        self.prints(["4", "6", "close 6", "close 4"], self.OWNER + self.more("App.Raw"), Resources.HEADER,
                    f"import App.More;\n\nvoid main() {{\n{self.PROGRAM}}}\n")

    def test_a_binding_takes_a_class_from_another_package(self):
        library = self.folder / "Lib"
        library.mkdir()
        core = ROOT / "stdlib" / "Core"
        (library / "box.h").write_text(Resources.HEADER)
        # Lib gives its dependency as a dotted key. App uses inline tables for the same package and Lib.
        (library / "btrc.toml").write_text(
            '[[native.bindings]]\nmodule = "Lib.Raw"\nheader = ["box.h"]\n' + self.OWNER
            + f'[package]\nname = "Lib"\n[dependencies]\n"Library.Core".path = "{core.as_posix()}"\n')
        self.prints(["4", "6", "close 6", "close 4"], (
            "symbols = []\n" + self.more("Lib.Raw") + manifests.manifest("App", folders={"Library.Core": core, "Lib": library})),
            Resources.HEADER, f"import App.More;\nimport Lib.Raw;\n\nvoid main() {{\n{self.PROGRAM}}}\n")

    def test_what_does_not_fit_together_is_an_error(self):
        missing = "no binding above and no package in 'uses' has the module"
        (self.folder / "App").mkdir()
        (self.folder / "App" / "other.h").write_text(
            "typedef struct other { int number; } lib_db;\n"
            "static inline int other_number(const lib_db *db) { return db->number; }\n")
        for message, manifest in (
                (f"'Database' of 'App.More': {missing} 'App.Rwa'", self.OWNER + self.more("App.Rwa")),
                (f"'Database' of 'App.More': {missing} 'App.More'", self.OWNER + self.more("App.More")),
                ("'Database' of 'App.More': what holds for the resource stands with 'App.Raw', and here only 'module'",
                 self.OWNER + self.more("App.Raw", ', release = "lib_close"')),
                ("App.Raw has no resource 'Database', which App.More takes from it",
                 self.OWNER.replace("lib_open", "lib_fill") + self.more("App.Raw")),
                ("'Database' has the C type lib_db 'struct other' in App.More, and 'struct lib_db' in App.Raw",
                 self.OWNER + self.more("App.Raw", symbols='"other_number"').replace("box.h", "other.h"))):
            with self.subTest(message=message):
                self.refuses(message, manifest, Resources.HEADER)

    def test_a_structure_that_one_header_only_names_is_the_same_type(self):
        (self.folder / "App").mkdir()
        (self.folder / "App" / "other.h").write_text(
            "typedef struct lib_db lib_db;\nstatic inline int other_number(const lib_db *db) { return db != 0; }\n")
        self.prints(["1", "close 4"], self.OWNER + self.more("App.Raw", symbols='"other_number"').replace("box.h", "other.h"),
                    Resources.HEADER, "import App.More;\n\nvoid main() {\n\tDatabase? database = lib_open(4);\n"
                    "\tif (database != null) {\n\t\tConsole.print(other_number(database));\n\t}\n}\n")


class FunctionsThatWait(Interop):
    """`@ui` code can't call a function that the convention of its system lists, or that the manifest marks."""

    HEADER = "static inline int lib_wait(void) { return 1; }\nstatic inline int lib_now(void) { return 2; }\n"

    @staticmethod
    def entry(overrides: str = "") -> str:
        return ('symbols = []\n[[native.bindings]]\nmodule = "App.Lib"\nheader = ["box.h"]\nsdk-header = ["unistd.h"]\n'
                f'symbols = ["lib_wait", "lib_now", "usleep", "getpid"]\n[native.bindings.overrides]\n{overrides}')

    @staticmethod
    def program(*lines: str) -> str:
        body = "".join(f"\t{line}\n" for line in lines)
        return (f"import App.Lib;\n\n@ui void press() {{\n{body}}}\n\n"
                'void main() {\n\tpress();\n\tConsole.print("pressed");\n}\n')

    def test_the_convention_or_the_manifest_says_which_function_waits(self):
        for name, kind, overrides in (("usleep", "threadWait", ""), ("lib_wait", "io", 'lib_wait.blocking = "io"\n')):
            with self.subTest(function=name):
                self.refuses(f"'{name}' has effect 'blocks:{kind}'", self.entry(overrides), self.HEADER,
                             self.program("usleep(1);" if name == "usleep" else "lib_wait();"))

    def test_a_manifest_can_take_the_mark_away(self):
        self.prints(["pressed"], self.entry('usleep.blocking = ""\n'), self.HEADER,
                    self.program("usleep(1);", "getpid();", "lib_now();", "lib_wait();"))

    @live_macos
    def test_a_method_waits_in_each_class_that_has_it(self):
        self.refuses("'NSRecursiveLock_lock' has effect 'blocks:threadWait'", (
            'symbols = []\n[[native.bindings]]\nmodule = "App.Lib"\nsdk-header = ["Foundation/Foundation.h"]\n'
            'symbols = ["NSRecursiveLock.new", "NSRecursiveLock.lock"]\n'), "",
            self.program("NSRecursiveLock? lock = NSRecursiveLock_new();", "if (lock != null) { NSRecursiveLock_lock(lock); }"))


class WhatHeadersSay(unittest.TestCase):
    """The compiler gives the reader attributes in place of macros, and what they say of an object is easily lost."""

    OWNERS = ("cf_returns_retained", "cf_returns_not_retained", "ns_returns_retained", "ns_returns_not_retained")
    CONSUMED = ("cf_consumed", "ns_consumed")

    @live_macos
    def test_owners_and_availability_are_read(self):
        headers = [(name, True, "") for name in ("Foundation/Foundation.h", "Metal/Metal.h", "CoreVideo/CoreVideo.h")]
        unit, texts = read(headers, ["NSObject.new"], "macos", "apple")
        functions = unit.functions
        kinds = {kind: [fn for fn in functions.values() if fn.kind == kind] for kind in ("c_fn", "objc_msg")}
        for kind, found in kinds.items():
            with self.subTest(kind=kind):
                self.assertGreater(sum(bool(fn.result.ownership_attr) for fn in found), 0)
                self.assertGreater(sum(any(p.type.ownership_attr for p in fn.params) for fn in found), 0)
                self.assertGreater(sum(bool(fn.availability) for fn in found), 0)
        lost = []
        for name in texts.keys() & functions.keys():
            words, fn = set(texts[name]), functions[name]
            if fn.kind == "c_fn" and (
                    not words.isdisjoint(self.OWNERS) and not (
                        fn.result.ownership_attr or any(p.type.ownership_attr for p in fn.params))
                    or not words.isdisjoint(self.CONSUMED) and not any(p.type.ownership_attr for p in fn.params)
                    or "availability" in words and not fn.availability):
                lost.append(name)
        self.assertEqual([], sorted(lost))


class Records(unittest.TestCase):
    """What the reader gives for the fields of a struct: each one, with the type that C has for it."""

    def fields(self, body: str, before: str = "") -> list[tuple]:
        unit = read_text(f"{before}\nstruct all {{ {body} }};\n", ["all"])[0]
        return [(each.name, each.type.raw, tuple(each.type.dims), each.bits) for each in unit.tags["all"].fields]

    def test_the_length_of_each_dimension(self):
        self.assertEqual(
            [("matrix", "float [3][4]", (3, 4), None), ("keys", "const char * [2]", (2,), None),
             ("odd", "char []", (0,), None), ("rest", "int []", (0,), None)],  # 0 where only the C compiler knows it
            self.fields("float matrix[3][4]; const char *keys[TWO]; char odd[sizeof(float)]; int rest[];",
                        "#define TWO (1 + 1)"))

    def test_bit_fields_and_several_names_in_one_declaration(self):
        self.assertEqual(
            [("low", "unsigned", (), 3), ("high", "unsigned", (), 5), ("", "int", (), 0), ("a", "int", (), None),
             ("b", "int *", (), None), ("c", "int [2]", (2,), None)],
            self.fields("unsigned low : 3, high : 2 + 3; int : 0; _Alignas(8) int a, *b, c[2];"))

    def test_a_member_without_a_name_is_a_field_without_a_name(self):
        unit = read_text("struct all { int kind; union { int whole; struct { short low, high; }; }; union { int n; } u; };\n",
                         ["all"])[0]
        kind, unnamed, named = unit.tags["all"].fields
        self.assertEqual(("kind", "", "u"), (kind.name, unnamed.name, named.name))
        self.assertEqual("union_agg", unit.tags[unnamed.type.base].kind)
        self.assertEqual(["kind", "whole", "low", "high", "u"],
                         [each.name for each in bind_rules.fields_of(RawTypeRef("all", "all", c_tag="struct"), unit)])

    def test_words_of_objective_c_are_names_in_c(self):
        self.assertEqual([("nullable", "int", (), None), ("out", "int", (), None), ("id", "int", (), None)],
                         self.fields("int nullable; int out; int id;"))


class MethodWords(unittest.TestCase):
    """The words that Objective-C has only in the type of a method or a property."""

    HEADER = (
        "#define OPEN extern __attribute((visibility(\"default\")))\n@class NSString, NSError;\n"
        "#pragma clang assume_nonnull begin\nOPEN __attribute__((availability(macos,introduced=10.7)))\n"
        "@interface Curve\n@property (null_unspecified) NSString *title;\n@property (nullable, readonly) NSString *note;\n"
        "+ (Curve *)curveWithPoints:(float)c1x :(float)c1y :(float)c2x :(float)c2y;\n"
        "- (oneway void)release;\n- (null_unspecified NSString *)name:(out NSError **)error;\n@end\n"
        "OPEN NSString *nameOf(Curve *curve, __nullable id other, ...);\n#pragma clang assume_nonnull end\n")

    @live_macos
    def test_they_are_no_part_of_the_type(self):
        functions = read_text(self.HEADER, ["Curve.release"], "apple", "macos")[0].functions
        points = functions["Curve.curveWithPoints::::"]
        self.assertEqual(["c1x", "c1y", "c2x", "c2y"], [each.name for each in points.params])
        self.assertEqual("void", functions["Curve.release"].result.raw)
        name = functions["Curve.name:"]
        self.assertEqual(("NSString *", True), (name.result.raw, name.result.nullable))
        self.assertEqual("NSError **", name.params[0].type.raw)
        self.assertEqual((True, True), (functions["Curve.title"].result.nullable, functions["Curve.note"].result.nullable))
        self.assertNotIn("Curve.setNote:", functions)
        free = functions["nameOf"]
        self.assertEqual((False, True, True), (free.result.nullable, free.params[1].type.nullable, free.variadic))


class Statements(unittest.TestCase):
    """What `btrc-build bind` writes a file of declarations from."""

    HEADER = (
        "typedef struct point { int x, y; } point;\nstruct list { struct node { int n; } first; const point *points; };\n"
        "typedef enum mode { FAST = 1, SLOW } mode;\ntypedef union { int whole; float part; } either;\nstruct hidden;\n"
        "extern int counter;\n__attribute__((const)) int area_v2(point size);\n#define area area_v2\n"
        "typedef int number, *place;\ntypedef struct hidden hidden;\nstruct hidden;\nstruct point;\n"
        "static inline int twice(int n) { return 2 * n; }\nint area_v2(point size);\n")

    def test_each_name_has_the_tokens_of_its_declaration(self):
        unit, texts = read_text(self.HEADER, ["area"])
        point, mode = "typedef struct point { int x , y ; } point", "typedef enum mode { FAST = 1 , SLOW } mode"
        nested = "struct list { struct node { int n ; } first ; const point * points ; }"
        self.assertEqual(
            {"struct point": point, "point": point, "struct list": nested, "struct node": nested, "enum mode": mode,
             "mode": mode, "FAST": mode, "SLOW": mode, "either": "typedef union { int whole ; float part ; } either", "struct hidden": "struct hidden",
             "counter": "extern int counter", "area_v2": "__attribute__ ( ( const ) ) int area_v2 ( point size )",
             "number": "typedef int number , * place", "place": "typedef int number , * place",
             "hidden": "typedef struct hidden hidden", "twice": "static inline int twice ( int n ) { return 2 * n ; }"},
            {name: " ".join(tokens) for name, tokens in texts.items()})
        self.assertEqual(("area_v2", ""), (unit.functions["area"].symbol, unit.functions["area_v2"].symbol))


class Threads(Interop):
    """Each callback says which thread C calls it on. tests/test_threads.py has what a closure can touch there."""

    FIRE = 'symbols = ["fire"]\n'
    CALL = 'calls = [{ symbol = "keep", fn = "fn", ctx = "ctx" }]\n'

    def test_a_callback_says_which_thread_calls_it(self):
        message = "must say which thread C calls it on"
        for wrong in ("", "realtime = false\n", 'realtime = true\nthread = "worker"\n'):
            with self.subTest(wrong=wrong):
                self.refuses(f"callback 'Tick' {message}", self.FIRE + TICK + wrong + self.CALL, LATE)
        self.refuses("'main' in 'native.bindings.callbacks.thread' isn't one of ui, caller, worker",
                     self.FIRE + TICK + 'thread = "main"\n' + self.CALL, LATE)
        for table, more in (("delegate", 'objc-name = "Other"\n'), ("com-sink", "")):
            with self.subTest(table=table):
                self.refuses(f"{table} 'Other' {message}",
                             f'symbols = []\n[[native.bindings.{table}s]]\nname = "Other"\n{more}', LATE)

    def test_a_module_says_it_for_each_that_says_nothing_else(self):
        entry = (
            'thread = "%s"\nsymbols = ["fire", "area", "rest"]\n[native.bindings.overrides]\n'
            'area = { thread = "" }\nrest = { blocking = "io" }\n' + TICK + self.CALL
            + TICK.replace("Tick", "Fast") + "realtime = true\n" + TICK.replace("Tick", "Late") + 'thread = "worker"\n')
        header = LATE + "static inline int area(int n) { return n * n; }\nstatic inline int rest(void) { return 0; }\n"
        for thread, said, promised in (("ui", "@ui ", "@noThrow @ui "), ("caller", "", "@noThrow ")):
            with self.subTest(thread=thread):
                self.assertEqual([], self.package(entry % thread, header, "void main() {}\n", check_only=True).diagnostics)
                made = next(self.folder.rglob("App.Raw.btrc")).read_text()
                for text in (f"{said}public i32 fire(", f"Tick({promised}Function<",
                             "Fast(@realtime @send Function<", "Late(@noThrow @send Function<"):
                    self.assertIn(text, made)
                for name in ("i32 area(", "i32 rest("):
                    self.assertNotIn(f"@ui public {name}", made)

    def test_a_callback_during_a_call_can_change_what_the_caller_has(self):
        self.prints(["2"], self.FIRE + TICK + 'thread = "caller"\n' + self.CALL, LATE, (
            "class Counter {\n\tpublic i32 count = 0;\n}\n\nvoid main() {\n\tCounter counter = Counter();\n"
            "\tTick tick = Tick((i32 n) => {\n\t\tcounter.count += n;\n\t\treturn n;\n\t});\n\ttry {\n\t\tkeep(tick);\n"
            "\t\ti32 got = fire(2);\n\t} finally {\n\t\ttick.close();\n\t}\n\tConsole.print(counter.count);\n}\n"))


class CallbacksInStructs(Interop):
    def test_a_callback_in_a_struct_inside_a_struct_is_called(self):
        self.prints(["3"], """symbols = []
[[native.bindings.callbacks]]
name = "Added"
sig-type = "added_fn"
thread = "caller"
calls = [{ symbol = "add", fn = "outer.ops.added", ctx = "outer.ops.data" }]
""", """#include <stdint.h>
typedef void (*added_fn)(void *ctx, int32_t n);
struct outer { struct { added_fn added; void *data; } ops; };
static inline void add(const struct outer *outer, int32_t n) { outer->ops.added(outer->ops.data, n); }
""", """void main() {
	Added added = Added((i32 n) => { Console.print(n); });
	try {
		add(added, 3);
	} finally {
		added.close();
	}
}
""")


class Tables(Interop):
    def test_a_table_that_btrc_does_not_read_is_an_error(self):
        for table in ("[[native.pkg-config]]", "[needs]", "[[native.sources]]", "[native.binding]", "[native.library]"):
            with self.subTest(table=table):
                self.refuses(f"btrc.toml:7:1: error E0144: '{table.strip('[]')}' isn't one of its tables, which are ",
                             f'symbols = []\n{table}\nzlib = "1"\n', "")
        for name in ("package", "dependencies"):
            with self.subTest(table=name):
                self.refuses(f"btrc.toml:7:1: error E0144: '{name}' has to be a table",
                             f'symbols = []\n[[{name}]]\nzlib = "1"\n', "")

    def test_a_value_that_does_not_fit_is_an_error_with_its_line(self):
        for line, message, manifest in (
                (6, "'native.bindings.symbols' has to be a list", 'symbols = "everywhere"\n'),
                (8, "'../../Out' in 'platform.modules.module' isn't the name of a module",
                 'symbols = []\n[[platform.modules]]\nmodule = "../../Out"\nos = ["linux"]\n'),
                (8, "'dependencies.zlib' has to be a table", 'symbols = []\n[dependencies]\nzlib = "1"\n'),
                (6, "'native.bindings.symbols' has to be a text", 'symbols = [3]\n'),
                (6, "'beos' in 'native.bindings.os' isn't one of macos, ", 'os = ["beos"]\nsymbols = []\n'),
                (7, "'native.bindings.callbacks' has no 'name'", 'symbols = []\n[[native.bindings.callbacks]]\nmode = "c"\n'),
                (8, "'a point' in 'native.bindings.callbacks.name' isn't a name",
                 'symbols = []\n[[native.bindings.callbacks]]\nname = "a point"\n'),
                (8, "'native.bindings.callbacks.realtime' has to be true or false",
                 'symbols = []\n[[native.bindings.callbacks]]\nrealtime = 1\nname = "Point"\n'),
                (8, "'maybe' in 'native.bindings.overrides.everywhere.status' isn't one of none, errno, ",
                 'symbols = []\n[native.bindings.overrides.everywhere]\nstatus = "maybe"\n')):
            with self.subTest(message=message):
                self.refuses(f"btrc.toml:{line}:1: error E0144: {message}", manifest, "")


if __name__ == "__main__":
    unittest.main()
