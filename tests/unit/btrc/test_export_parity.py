"""`@export("symbol")` is checked and emitted the same way by both compilers.

Every refusal is pinned to one diagnostic (message, line and column) that the
reference compiler and btrcc must both report. Every accepted export compiles
to the same C in both, under strict C11, with the symbol as the function's C
name and `__BTRC_EXPORT` on its declaration and definition.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.btrc.diagnostic_harness import diagnostic_identity
from tests.unit.btrc.production_readiness_harness import compile_diagnostic_pair
from tests.unit.btrc.selfhost_snippet_harness import (
    CC,
    compile_reference_source,
    compile_source,
)

TOP_LEVEL = "@export applies only to top-level functions or immutable data"
DATA = (
    "@export data 'entry' requires a const struct with a complete positional initializer "
    "of C scalars, records and matching named @noThrow callbacks"
)
ONE_LITERAL = "@export takes one string literal naming the C symbol"
BODY = "@export function '{}' must be an ordinary function with a body"
NO_C_TYPE = "@export function 'f': parameter '{}' has no C type"
SIGNATURE = "@noThrow int f(int x) { return x; }\n"

REFUSALS = [
    pytest.param(
        'class C {\n    @export("c_m") public int m() { return 1; }\n}\n',
        (TOP_LEVEL, 2, 5),
        id="method",
    ),
    pytest.param('@export("s") struct S { int x; };\n', (TOP_LEVEL, 1, 1), id="struct"),
    pytest.param(
        'struct Header { int version; };\n@export("entry")\nstruct Header entry = {1};\n',
        (DATA, 3, 1),
        id="mutable-data",
    ),
    pytest.param(
        'struct Header { int version; };\n@export("abi")\nconst struct Header entry = {1};\n',
        ("@export data must use its declared name", 3, 1),
        id="renamed-data",
    ),
    pytest.param(
        'struct Header { int major; int minor; };\n@export("entry")\nconst struct Header entry = {1};\n',
        (DATA, 3, 1),
        id="incomplete-data",
    ),
    pytest.param(
        'struct Header { CFunction<void> stop; };\nvoid stop() {}\n'
        '@export("entry")\nconst struct Header entry = {stop};\n',
        (DATA, 4, 1),
        id="callback-without-nothrow",
    ),
    pytest.param(
        'struct Header { CFunction<void> stop; };\n@noThrow void stop() {}\n'
        '@export("entry")\nconst struct Header entry = {stop};\n'
        '@export("entry") @noThrow int other() { return 1; }\n',
        ("@export symbol 'entry' is already exported by data 'entry'", 5, 27),
        id="data-function-collision",
    ),
    pytest.param(
        '@export("a") @export("b") ' + SIGNATURE,
        ("function 'f' is exported twice", 1, 14),
        id="exported-twice",
    ),
    pytest.param("@export " + SIGNATURE, (ONE_LITERAL, 1, 1), id="no-argument"),
    pytest.param('@export("a", "b") ' + SIGNATURE, (ONE_LITERAL, 1, 1), id="two-arguments"),
    pytest.param("@export(f) " + SIGNATURE, (ONE_LITERAL, 1, 1), id="identifier-argument"),
    pytest.param(
        '@export("vk_" "icd") ' + SIGNATURE,
        ("@export symbol must be one string literal, not a concatenation", 1, 9),
        id="concatenated-symbol",
    ),
    pytest.param(
        '@export("vk-icd") ' + SIGNATURE,
        ('@export symbol "vk-icd" is not a plain C identifier', 1, 1),
        id="not-an-identifier",
    ),
    pytest.param(
        '@export("a\\x41") ' + SIGNATURE,
        ('@export symbol "a\\x41" is not a plain C identifier', 1, 1),
        id="escape",
    ),
    pytest.param(
        '@export("__btrc_entry") ' + SIGNATURE,
        ("@export symbol '__btrc_entry' is reserved for the btrc runtime", 1, 1),
        id="reserved-runtime-double-underscore",
    ),
    pytest.param(
        '@export("__BTRC_ENTRY") ' + SIGNATURE,
        ("@export symbol '__BTRC_ENTRY' is reserved for the btrc runtime", 1, 1),
        id="reserved-runtime-upper",
    ),
    pytest.param(
        '@export("_Entry") ' + SIGNATURE,
        ("@export symbol '_Entry' is reserved for the C implementation", 1, 1),
        id="reserved-underscore-capital",
    ),
    pytest.param(
        '@export("malloc") ' + SIGNATURE,
        ("@export symbol 'malloc' names a C library function", 1, 1),
        id="c-library-name",
    ),
    pytest.param(
        '@export("entry") @noThrow int main() { return 0; }\n',
        (BODY.format("main"), 1, 27),
        id="main",
    ),
    pytest.param(
        '@export("entry") @noThrow int f(int x);\nint f(int x) { return x; }\n',
        (BODY.format("f"), 1, 27),
        id="prototype",
    ),
    pytest.param(
        '@export("entry") int f(int x) { return x; }\n',
        (
            "@export function 'f' must be @noThrow: an error cannot cross the C ABI",
            1,
            18,
        ),
        id="may-throw",
    ),
    pytest.param(
        '@export("entry") @noThrow int f(int x = 2) { return x; }\n',
        ("@export function 'f': parameter 'x' cannot have a default value", 1, 33),
        id="default-argument",
    ),
    pytest.param(
        '@export("entry") @noThrow int f(string s) { return 1; }\n',
        (NO_C_TYPE.format("s"), 1, 33),
        id="string",
    ),
    pytest.param(
        'class C { public int v; }\n@export("entry") @noThrow int f(C c) { return 1; }\n',
        (NO_C_TYPE.format("c"), 2, 33),
        id="class",
    ),
    pytest.param(
        '@export("entry") @noThrow int f(int? v) { return 1; }\n',
        (NO_C_TYPE.format("v"), 1, 33),
        id="nullable-int",
    ),
    pytest.param(
        '@export("entry") @noThrow int f(int v[4]) { return 1; }\n',
        (NO_C_TYPE.format("v"), 1, 33),
        id="array",
    ),
    pytest.param(
        'enum class Shape { Circle(float r), Square(float s) }\n@export("entry") @noThrow int f(Shape s) { return 1; }\n',
        (NO_C_TYPE.format("s"), 2, 33),
        id="rich-enum",
    ),
    pytest.param(
        'struct Named { string name; };\n@export("entry") @noThrow void f(struct Named n) { }\n',
        (NO_C_TYPE.format("n"), 2, 34),
        id="struct-holding-a-string",
    ),
    pytest.param(
        '@export("entry") @noThrow void f(CFunction<void, string> cb) { }\n',
        (NO_C_TYPE.format("cb"), 1, 34),
        id="callback-taking-a-string",
    ),
    pytest.param(
        '@export("entry") @noThrow string f() { return "x"; }\n',
        ("@export function 'f': its return type has no C type", 1, 27),
        id="string-result",
    ),
    pytest.param(
        '@export("entry") @noThrow int f() { return 1; }\n@export("entry") @noThrow int g() { return 2; }\n',
        ("@export symbol 'entry' is already exported by function 'f'", 2, 27),
        id="exported-symbol-twice",
    ),
    pytest.param(
        'int other() { return 2; }\n@export("other") @noThrow int f() { return 1; }\n',
        ("@export symbol 'other' is the name of another declaration", 2, 27),
        id="function-name",
    ),
    pytest.param(
        'int entry = 3;\n@export("entry") @noThrow int f() { return 1; }\n',
        ("@export symbol 'entry' is the name of another declaration", 2, 27),
        id="global-name",
    ),
    pytest.param(
        '@export("Rust", name = "entry") ' + SIGNATURE,
        ('@export ABI must be "C"', 1, 9),
        id="unsupported-abi",
    ),
    pytest.param(
        '@export("C", name = "vk_" "icd") ' + SIGNATURE,
        ("@export symbol must be one string literal, not a concatenation", 1, 21),
        id="c-abi-concatenated-symbol",
    ),
    pytest.param(
        '@export("C", name = "vk-icd") ' + SIGNATURE,
        ('@export symbol "vk-icd" is not a plain C identifier', 1, 1),
        id="c-abi-not-an-identifier",
    ),
    pytest.param(
        '@export("C", symbol = "entry") ' + SIGNATURE,
        (ONE_LITERAL, 1, 1),
        id="c-abi-wrong-keyword",
    ),
]


@pytest.mark.parametrize(("source", "expected"), REFUSALS)
def test_refusal_is_identical_in_both_compilers(
    semantic_btrcc: Path, tmp_path: Path, source: str, expected: tuple[str, int, int]
) -> None:
    selfhost, reference = compile_diagnostic_pair(semantic_btrcc, tmp_path, source)

    assert selfhost.returncode != 0 and reference.returncode != 0
    assert diagnostic_identity(selfhost.stderr) == expected
    assert diagnostic_identity(reference.stderr) == expected


def test_exported_callback_cannot_change_const_qualifiers(
    semantic_btrcc: Path, tmp_path: Path
) -> None:
    source = (
        "typedef const char* ReadOnlyText;\n"
        "struct Header { CFunction<bool, ReadOnlyText> init; };\n"
        "@noThrow bool writeText(char* text) { text[0] = 0; return true; }\n"
        '@export("entry") const struct Header entry = {writeText};\n'
    )
    selfhost, reference = compile_diagnostic_pair(semantic_btrcc, tmp_path, source)
    assert selfhost.returncode != 0 and reference.returncode != 0
    assert diagnostic_identity(selfhost.stderr) == diagnostic_identity(reference.stderr)
    assert diagnostic_identity(reference.stderr)[1] == 4


ACCEPTED = [
    pytest.param(
        "#include <stdint.h>\n"
        "int helper(int x) { return x * 3; }\n"
        '@export("lib_square") @noThrow int square(int x) { return helper(x) * x; }\n'
        '@export("lib_version") @noThrow void version(uint32_t* major, uint32_t* minor) { *major = 1; *minor = 3; }\n',
        {"lib_square", "lib_version"},
        id="renamed-and-pointers",
    ),
    pytest.param(
        "struct Pair { int left; float right; };\n"
        "enum Mode { FAST, SAFE };\n"
        '@export("pair_sum") @noThrow double pair_sum(struct Pair pair, struct Pair* other, enum Mode mode, bool flag) {\n'
        "    return (double)(pair.left + other->left) + (flag ? 1.0 : 0.0) + (double)mode;\n"
        "}\n",
        {"pair_sum"},
        id="same-name-structs-enums-bool",
    ),
    pytest.param(
        "void ping(int code) { }\n"
        '@export("lookup") @noThrow CFunction<void, int>? lookup(const char* name, void** slot, int*? count) {\n'
        "    if (name == null) { return null; }\n"
        "    return ping;\n"
        "}\n",
        {"lookup"},
        id="nullable-pointers-and-callbacks",
    ),
    pytest.param(
        "#include <stdint.h>\n"
        '@export("__egl_Main") @noThrow int eglMain(uint32_t apiVersion, const void* imports, void* vendor, void* exports) {\n'
        "    if (imports == null || vendor == null || exports == null) { return 0; }\n"
        "    return apiVersion > 0 ? 1 : 0;\n"
        "}\n"
        '@export("__glx_Main") @noThrow int glxMain(uint32_t apiVersion, const void* imports, void* vendor, void* exports) {\n'
        "    if (imports == null || vendor == null || exports == null) { return 0; }\n"
        "    return apiVersion > 0 ? 1 : 0;\n"
        "}\n",
        {"__egl_Main", "__glx_Main"},
        id="double-underscore-plugin-abi-symbols",
    ),
    pytest.param(
        "#include <stdint.h>\n"
        '@export("btrc_graph_create") @noThrow void* graphCreate(uint32_t flags) {\n'
        "    return flags == 0 ? null : (void*)(uintptr_t)flags;\n"
        "}\n"
        '@export("btrc_graph_destroy") @noThrow void graphDestroy(void* handle) {\n'
        "    (void)handle;\n"
        "}\n",
        {"btrc_graph_create", "btrc_graph_destroy"},
        id="btrc-prefixed-library-abi-symbols",
    ),
    pytest.param(
        "@realtime void drawImpl(int mode, int first, int count) { (void)mode; (void)first; (void)count; }\n"
        '@export("C", name = "vkGetInstanceProcAddr") @realtime CFunction<void, int, int, int>? '
        "lookupProc(const char* name) {\n"
        "    if (name == null) { return null; }\n"
        "    return drawImpl;\n"
        "}\n"
        '@export("C", name = "glDrawArrays") @realtime void drawArrays(int mode, int first, int count) {\n'
        "    drawImpl(mode, first, count);\n"
        "}\n",
        {"vkGetInstanceProcAddr", "glDrawArrays"},
        id="c-abi-named-export-with-realtime",
    ),
]


@pytest.mark.parametrize(("source", "symbols"), ACCEPTED)
def test_export_compiles_to_the_same_strict_c_in_both_compilers(
    semantic_btrcc: Path, tmp_path: Path, source: str, symbols: set[str]
) -> None:
    selfhost, selfhost_c = compile_source(semantic_btrcc, tmp_path, source)
    reference, reference_c = compile_reference_source(tmp_path, source)
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference.returncode == 0, reference.stderr
    assert selfhost_c.read_bytes() == reference_c.read_bytes()

    generated = reference_c.read_text()
    assert "#define __BTRC_EXPORT __declspec(dllexport)" in generated
    exported = re.findall(r"^__BTRC_EXPORT .*?(\w+)\(", generated, re.MULTILINE)
    assert sorted(exported) == sorted([*symbols, *symbols])
    built = subprocess.run(
        [
            *CC,
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-c",
            str(reference_c),
            "-o",
            str(tmp_path / "unit.o"),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert built.returncode == 0, built.stderr


def test_program_without_exports_has_no_export_macro(semantic_btrcc: Path, tmp_path: Path) -> None:
    source = "int helper(int x) { return x; }\nint main() { return helper(0); }\n"
    selfhost, selfhost_c = compile_source(semantic_btrcc, tmp_path, source)
    reference, reference_c = compile_reference_source(tmp_path, source)
    assert selfhost.returncode == 0 and reference.returncode == 0
    assert selfhost_c.read_bytes() == reference_c.read_bytes()
    assert "__BTRC_EXPORT" not in reference_c.read_text()


def test_export_c_abi_realtime_shared_library_dlopen_proof(semantic_btrcc: Path, tmp_path: Path) -> None:
    """A shared library built from `@export("C", name = "...")` `@realtime` BTRC loads via dlopen/dlsym."""
    import sys

    if sys.platform == "win32":
        pytest.skip("dlopen proof targets POSIX hosts")
    source = (
        "@realtime void scaleSamples(float* data, size_t count, float gain) {\n"
        "    Span<float> view = Span(data, count);\n"
        "    for (size_t i = 0; i < view.length; i++) { view[i] = view[i] * gain; }\n"
        "}\n"
        '@export("C", name = "btrc_plugin_scale")\n'
        "@realtime void pluginScale(float* data, size_t count, float gain) {\n"
        "    scaleSamples(data, count, gain);\n"
        "}\n"
        '@export("C", name = "vkGetInstanceProcAddr")\n'
        "@realtime CFunction<void, float*, size_t, float>? lookupProc(const char* name) {\n"
        "    if (name == null || name[0] != 's') { return null; }\n"
        "    return scaleSamples;\n"
        "}\n"
    )
    selfhost, selfhost_c = compile_source(semantic_btrcc, tmp_path, source)
    reference, reference_c = compile_reference_source(tmp_path, source)
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference.returncode == 0, reference.stderr
    assert selfhost_c.read_bytes() == reference_c.read_bytes()

    suffix = ".dylib" if sys.platform == "darwin" else ".so"
    lib_path = tmp_path / f"libplugin{suffix}"
    built_lib = subprocess.run(
        [
            *CC,
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            "-fPIC",
            "-shared",
            "-fvisibility=hidden",
            str(selfhost_c),
            "-o",
            str(lib_path),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert built_lib.returncode == 0, built_lib.stderr

    host_c = tmp_path / "host.c"
    host_c.write_text(
        "#include <dlfcn.h>\n"
        "#include <stddef.h>\n"
        "#include <stdio.h>\n"
        "typedef void (*ScaleFn)(float*, size_t, float);\n"
        "typedef ScaleFn (*LookupFn)(const char*);\n"
        "int main(int argc, char** argv) {\n"
        "    if (argc < 2) return 10;\n"
        "    void* h = dlopen(argv[1], RTLD_NOW);\n"
        '    if (!h) { fprintf(stderr, "%s\\n", dlerror()); return 1; }\n'
        '    ScaleFn direct = (ScaleFn)dlsym(h, "btrc_plugin_scale");\n'
        '    LookupFn lookup = (LookupFn)dlsym(h, "vkGetInstanceProcAddr");\n'
        "    if (!direct || !lookup) return 2;\n"
        '    if (dlsym(h, "pluginScale") != NULL || dlsym(h, "scaleSamples") != NULL) return 3;\n'
        "    float vals[4] = {1.0f, 2.0f, 3.0f, 4.0f};\n"
        "    direct(vals, 4, 2.0f);\n"
        "    if (vals[0] != 2.0f || vals[3] != 8.0f) return 4;\n"
        '    ScaleFn indirect = lookup("scale");\n'
        '    if (!indirect || lookup("other") != NULL) return 5;\n'
        "    indirect(vals, 4, 0.5f);\n"
        "    if (vals[0] != 1.0f || vals[3] != 4.0f) return 6;\n"
        "    dlclose(h);\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    host_bin = tmp_path / "host"
    built_host = subprocess.run(
        [
            *CC,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(host_c),
            "-o",
            str(host_bin),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert built_host.returncode == 0, built_host.stderr
    ran = subprocess.run([str(host_bin), str(lib_path)], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
