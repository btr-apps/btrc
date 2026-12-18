"""Parity, execution and rejection cases for the safe C projections.

Covers span-parameters, byte-span-parameters, output-parameters,
text-parameters, wide-text-parameters, text outputs and status tables
(package-manifest.md, "Safe C projections"). Both compilers must emit
byte-identical C and the same diagnostics.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import cross_target_environment
from tests.harness.toolchains import RUN_TIMEOUT, TRANSPILE_TIMEOUT
from tests.unit.btrc.diagnostic_harness import diagnostic_identity
from tests.unit.btrc.test_native_packages import REPO, _environment, _host_target, _manifest


def _transpile_both(semantic_btrcc: Path, tmp_path: Path, source: Path, target: str | None = None):
    target = target or _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    results = {}
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        results[name] = subprocess.run(
            [
                *command,
                "--no-stdlib",
                "--no-cache",
                "--target",
                target,
                "--emit-link-plan",
                str(tmp_path / f"{name}.json"),
                str(source),
                "-o",
                str(tmp_path / f"{name}.c"),
            ],
            cwd=REPO,
            capture_output=True,
            timeout=TRANSPILE_TIMEOUT,
            env=environment,
        )
    return results["reference"], results["selfhost"]


_POSIX_HEADER = """\
#include <errno.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
static inline int textLength(const char* text) { return (int)strlen(text); }
static inline int divide(int a, int b, int* quotient, int* remainder) {
    if (b == 0) { errno = EDOM; return -1; }
    *quotient = a / b; *remainder = a % b; return 0;
}
static inline int isEven(int value) { return value % 2 == 0; }
static inline int greeting(const char* name, char* buffer, size_t capacity) {
    return snprintf(buffer, capacity, "hello, %s,%300d", name, 7);
}
static inline void fill(char* buffer, int capacity) { if (capacity > 2) { buffer[0] = 'o'; buffer[1] = 'k'; buffer[2] = 0; } }
static inline int sumFloats(const float* values, size_t count) {
    float total = 0.0f; for (size_t i = 0; i < count; i++) { total += values[i]; } return (int)total;
}
static inline int checksum(const void* data, unsigned char count) {
    const unsigned char* bytes = (const unsigned char*)data; int total = 0;
    for (unsigned char i = 0; i < count; i++) { total += bytes[i]; } return total;
}
static inline int failWith(int code) { errno = code; return -1; }
"""

def _posix_project(tmp_path: Path, main: str) -> Path:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeSafe",
        native=(
            '\n[[native.bindings]]\nmodule = "Api"\nheader = "Api.h"\nlanguage = "c"\nstandard = "c11"\n'
            'symbols = ["textLength", "divide", "isEven", "greeting", "fill", "sumFloats", "checksum", "failWith"]\n'
            'text-parameters = ["textLength.text", "greeting.name"]\n'
            'output-parameters = ["divide.quotient", "divide.remainder"]\n'
            'span-parameters = ["sumFloats.values:count"]\n'
            'byte-span-parameters = ["checksum.data:count"]\n'
            '\n[native.bindings.text-outputs."fill.buffer:capacity"]\n'
            '\n[native.bindings.text-outputs."greeting.buffer:capacity"]\n'
            'length = "return"\ngrow = true\n'
            "\n[native.bindings.status.divide]\n"
            'success = "zero"\nerror = "errno"\n'
            "\n[native.bindings.status.isEven]\n"
            'success = "nonzero"\nfailure = "optional"\n'
            "\n[native.bindings.status.failWith]\n"
            'success = "nonnegative"\nerror = "errno"\n'
        ),
    )
    (root / "Api.h").write_text(_POSIX_HEADER, encoding="utf-8")
    (root / "src/Api.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(f"import ./Api.btrc;\n{main}", encoding="utf-8")
    return source


_POSIX_MAIN = """\
int main() {
    if (textLength("four") != 4) { return 1; }
    (int, int) parts = divide(17, 5);
    if (parts.0 != 3 || parts.1 != 2) { return 2; }
    try { divide(1, 0); return 3; }
    catch (string error) {
        var failure = PlatformError.parse(error);
        if (failure == null || failure.functionName != "divide" || failure.code == 0) { return 4; }
    }
    if (!isEven(4)) { return 5; }
    if (isEven(3)) { return 6; }
    if (fill() != "ok") { return 7; }
    string text = greeting("world");
    if (!text.startsWith("hello, world,") || text.length < 300) { return 8; }
    float values[3] = {1.0f, 2.0f, 3.0f};
    if (sumFloats(Span(values)) != 6) { return 9; }
    const unsigned char bytes[3] = {1, 2, 3};
    if (checksum(Span(bytes)) != 6) { return 10; }
    try { failWith(2); return 11; }
    catch (string error) { if (!error.startsWith("PlatformError: failWith (2): ")) { return 12; } }
    return 0;
}
"""


def test_safe_projections_parity_and_execution(semantic_btrcc: Path, tmp_path: Path) -> None:
    source = _posix_project(tmp_path, _POSIX_MAIN)
    reference, selfhost = _transpile_both(semantic_btrcc, tmp_path, source)
    assert reference.returncode == 0, reference.stderr.decode("utf-8", errors="replace")
    assert selfhost.returncode == 0, selfhost.stderr.decode("utf-8", errors="replace")
    assert (tmp_path / "selfhost.json").read_bytes() == (tmp_path / "reference.json").read_bytes()
    code = (tmp_path / "selfhost.c").read_bytes()
    assert code == (tmp_path / "reference.c").read_bytes()
    text = code.decode("utf-8")
    assert "PlatformError: divide (%lld): %s" in text
    assert "Native call textLength: text argument text holds U+0000" in text
    assert "Native call checksum: span length out of range for data" in text
    executable = tmp_path / "safe_projections"
    NativePlanBuilder().build(plan_path=tmp_path / "selfhost.json", generated_c=tmp_path / "selfhost.c", output=executable)
    completed = subprocess.run([str(executable)], capture_output=True, timeout=RUN_TIMEOUT)
    assert completed.returncode == 0, completed.stderr


def test_span_parameter_overflow_throws(semantic_btrcc: Path, tmp_path: Path) -> None:
    source = _posix_project(
        tmp_path,
        "int main() {\n"
        "    unsigned char big[300];\n"
        "    for (int i = 0; i < 300; i++) { big[i] = 1; }\n"
        "    try { checksum(Span(big)); return 1; }\n"
        '    catch (string error) { return error == "Native call checksum: span length out of range for data" ? 0 : 2; }\n'
        "}\n",
    )
    reference, selfhost = _transpile_both(semantic_btrcc, tmp_path, source)
    assert reference.returncode == 0, reference.stderr.decode("utf-8", errors="replace")
    assert selfhost.returncode == 0, selfhost.stderr.decode("utf-8", errors="replace")
    assert (tmp_path / "selfhost.c").read_bytes() == (tmp_path / "reference.c").read_bytes()
    executable = tmp_path / "overflow"
    NativePlanBuilder().build(plan_path=tmp_path / "selfhost.json", generated_c=tmp_path / "selfhost.c", output=executable)
    completed = subprocess.run([str(executable)], capture_output=True, timeout=RUN_TIMEOUT)
    assert completed.returncode == 0, completed.stderr


_WINDOWS_HEADER = """\
#include <stddef.h>
typedef unsigned short WCHAR;
typedef const WCHAR* LPCWSTR;
typedef WCHAR* LPWSTR;
typedef unsigned long DWORD;
typedef int BOOL;
typedef void* HANDLE;
typedef long HRESULT;
DWORD GetLastError(void);
int MultiByteToWideChar(unsigned int, DWORD, const char*, int, LPWSTR, int);
int WideCharToMultiByte(unsigned int, DWORD, const WCHAR*, int, char*, int, const char*, BOOL*);
DWORD FormatMessageW(DWORD, const void*, DWORD, DWORD, LPWSTR, DWORD, void*);
HANDLE OpenThing(LPCWSTR name, DWORD access);
BOOL CloseThing(HANDLE thing);
DWORD ThingName(HANDLE thing, LPWSTR buffer, DWORD size);
BOOL UserName(LPWSTR buffer, DWORD* size);
HRESULT Probe(LPCWSTR name, int* level);
"""


def test_windows_wide_text_and_status_parity(semantic_btrcc: Path, tmp_path: Path) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeWide",
        native=(
            '\n[[native.bindings]]\nmodule = "Win"\nheader = "Win.h"\nlanguage = "c"\nstandard = "c11"\n'
            'symbols = ["HANDLE", "OpenThing", "CloseThing", "ThingName", "UserName", "Probe"]\n'
            'owned-results = ["OpenThing"]\n'
            'borrowed-parameters = ["ThingName.thing"]\n'
            'wide-text-parameters = ["OpenThing.name", "Probe.name"]\n'
            'output-parameters = ["Probe.level"]\n'
            "\n[native.bindings.resources.HANDLE]\n"
            'ownership = "unique"\nrelease = "CloseThing"\n'
            '\n[native.bindings.wide-text-outputs."ThingName.buffer:size"]\n'
            'length = "return"\ngrow = true\n'
            '\n[native.bindings.wide-text-outputs."UserName.buffer:size"]\n'
            'length = "UserName.size"\ngrow = true\n'
            "\n[native.bindings.status.OpenThing]\n"
            'success = "valid-handle"\nerror = "last-error"\n'
            "\n[native.bindings.status.UserName]\n"
            'success = "true"\nerror = "last-error"\nfailure = "optional"\n'
            "\n[native.bindings.status.Probe]\n"
            'success = "hresult-ok"\n'
        ),
    )
    (root / "Win.h").write_text(_WINDOWS_HEADER, encoding="utf-8")
    (root / "src/Win.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        "import ./Win.btrc;\n"
        "int main() {\n"
        "    HANDLE thing = OpenThing(\"C:\\\\temp\\\\thing\", 1);\n"
        "    string name = ThingName(thing);\n"
        "    string? user = UserName();\n"
        '    int level = Probe("probe");\n'
        "    return name.length + level + (user == null ? 0 : 1);\n"
        "}\n",
        encoding="utf-8",
    )
    reference, selfhost = _transpile_both(semantic_btrcc, tmp_path, source, "windows-x86_64")
    assert reference.returncode == 0, reference.stderr.decode("utf-8", errors="replace")
    assert selfhost.returncode == 0, selfhost.stderr.decode("utf-8", errors="replace")
    code = (tmp_path / "selfhost.c").read_bytes()
    assert code == (tmp_path / "reference.c").read_bytes()
    text = code.decode("utf-8")
    assert "MultiByteToWideChar(65001" in text
    assert "WideCharToMultiByte(65001" in text
    assert "FormatMessageW(0x00001200" in text
    assert "GetLastError()" in text
    assert "PlatformError: OpenThing (%lld): %s" in text


_REJECT_HEADER = """\
#include <stddef.h>
static inline int scale(float* dst, size_t count, float gain) { (void)dst; (void)count; (void)gain; return 0; }
static inline int sumBytes(const void* data, int count) { (void)data; return count; }
static inline int name(const char* text) { (void)text; return 0; }
static inline int relabel(char* text) { (void)text; return 0; }
static inline void reset(int* out) { *out = 0; }
static inline int store(const char* text, char* buffer, size_t capacity) { (void)text; (void)buffer; return (int)capacity; }
"""


@pytest.mark.parametrize(
    ("extra_toml", "main_body", "expected_error"),
    [
        (
            'text-parameters = ["name.missing"]\n',
            "return 0;",
            "text-parameters names unknown parameter 'missing' on 'name'",
        ),
        (
            'output-parameters = ["scale.missing"]\n',
            "return 0;",
            "output-parameters names unknown parameter 'missing' on 'scale'",
        ),
        (
            'span-parameters = ["scale.dst:gain"]\n',
            "return 0;",
            "spans length parameter must have an integral type",
        ),
        (
            'span-parameters = ["sumBytes.data:count"]\n',
            "return 0;",
            "span-parameters requires a typed element pointer; use byte-span-parameters for void*",
        ),
        (
            'byte-span-parameters = ["scale.dst:count"]\n',
            "return 0;",
            "byte-span-parameters requires a void* or const void* pointer",
        ),
        (
            'span-parameters = ["scale.dst:count"]\n',
            "const float values[2] = {1.0f, 2.0f}; return scale(Span(values), 2.0f);",
            "expects 'Span<float>' but got 'Span<const float>'",
        ),
        (
            'text-parameters = ["relabel.text"]\n',
            "return 0;",
            "text-parameters relabel.text requires a const string pointer; a mutable buffer is a text output",
        ),
        (
            "\n[native.bindings.status.reset]\nsuccess = \"zero\"\n",
            "return 0;",
            "status.reset requires a status return, not void",
        ),
        (
            "\n[native.bindings.status.name]\nsuccess = \"sometimes\"\n",
            "return 0;",
            'status.name.success must be one of "zero", "nonzero", "nonnegative"',
        ),
        (
            "\n[native.bindings.status.name]\nsuccess = \"nonnull\"\n",
            "return 0;",
            'status.name.success = "nonnull" requires a pointer or handle return',
        ),
        (
            "\n[native.bindings.status.name]\nsuccess = \"zero\"\nerror = \"last-error\"\n",
            "return 0;",
            "status.name: last-error and hresult-ok require a Windows target",
        ),
        (
            'output-parameters = ["reset.out"]\n\n[native.bindings.status.reset]\nsuccess = "zero"\nfailure = "optional"\n',
            "return 0;",
            "status.reset requires a status return, not void",
        ),
        (
            'text-parameters = ["store.text"]\noutput-parameters = ["store.text"]\n',
            "return 0;",
            "store.text is named by both output-parameters and text-parameters",
        ),
        (
            'text-outputs = ["store.buffer"]\n',
            "return 0;",
            "text-outputs must be an array or table of selected function.buffer:capacity pairs",
        ),
        (
            '\n[native.bindings.text-outputs."store.buffer:capacity"]\ngrow = true\n',
            "return 0;",
            "grow needs a reported length",
        ),
        (
            'wide-text-parameters = ["name.text"]\n',
            "return 0;",
            "wide-text-parameters name.text requires 16-bit UTF-16 code units",
        ),
    ],
    ids=[
        "unknown-text-parameter",
        "unknown-output-parameter",
        "span-count-not-integral",
        "span-on-void-pointer",
        "byte-span-on-typed-pointer",
        "const-span-to-mutable-parameter",
        "mutable-text-parameter",
        "status-void-return",
        "status-unknown-success",
        "status-nonnull-on-integer",
        "status-last-error-off-windows",
        "status-optional-void-return",
        "parameter-projected-twice",
        "text-output-without-capacity",
        "grow-without-reported-length",
        "wide-text-on-char",
    ],
)
def test_safe_projection_rejections_match(
    semantic_btrcc: Path, tmp_path: Path, extra_toml: str, main_body: str, expected_error: str
) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeSafeReject",
        native=(
            '\n[[native.bindings]]\nmodule = "Api"\nheader = "Api.h"\nlanguage = "c"\nstandard = "c11"\n'
            'symbols = ["scale", "sumBytes", "name", "relabel", "reset", "store"]\n'
            f"{extra_toml}"
        ),
    )
    (root / "Api.h").write_text(_REJECT_HEADER, encoding="utf-8")
    (root / "src/Api.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(f"import ./Api.btrc;\nint main() {{ {main_body} }}\n", encoding="utf-8")
    reference, selfhost = _transpile_both(semantic_btrcc, tmp_path, source)
    assert reference.returncode == 1, reference.stderr
    assert selfhost.returncode == 1, selfhost.stderr
    ref_stderr = reference.stderr.decode("utf-8", errors="replace")
    sh_stderr = selfhost.stderr.decode("utf-8", errors="replace")
    if "Main.btrc:" in ref_stderr:
        ref_id = diagnostic_identity(ref_stderr)
        assert expected_error in ref_id[0], ref_id
        assert diagnostic_identity(sh_stderr) == ref_id
    else:
        assert expected_error in ref_stderr, ref_stderr
        assert expected_error in sh_stderr, sh_stderr
