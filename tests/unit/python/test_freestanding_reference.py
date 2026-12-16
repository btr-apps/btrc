"""Strict behavioral contracts for the zero-libc reference runtime."""

import ctypes
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.freestanding import FreestandingRuntime
from tests.harness.toolchains import C_COMPILE_TIMEOUT, HOST_C_COMPILERS, RUN_TIMEOUT, requires_host_c_compiler

HARNESS = r"""
#define BTRC_FREESTANDING
#define BTRC_FREESTANDING_IMPL
#include <stddef.h>
static char captured[2048];
static size_t captured_length = 0U;
static void capture_output(const char *text, size_t length) {
    if (length > sizeof captured) length = sizeof captured;
    for (size_t i = 0; i < length; ++i) captured[i] = text[i];
    captured_length = length;
}
#define BTRC_RT_PUTS capture_output
#include "btrc_rt.h"

static int same(const char *actual, const char *expected) {
    return strcmp(actual, expected) == 0;
}

int main(void) {
    char text[128];
    if (snprintf(text, sizeof text, "%ld", -2147483647L) < 0
            || !same(text, "-2147483647")) return 1;
    if (snprintf(text, sizeof text, "%lld", (-9223372036854775807LL - 1LL)) < 0
            || !same(text, "-9223372036854775808")) return 2;
    if (snprintf(text, sizeof text, "%lu", 4000000000UL) < 0
            || !same(text, "4000000000")) return 3;
    if (snprintf(text, sizeof text, "%llu", 18446744073709551615ULL) < 0
            || !same(text, "18446744073709551615")) return 4;
    if (snprintf(text, sizeof text, "%zu", (size_t)123456789U) < 0
            || !same(text, "123456789")) return 5;
    if (snprintf(text, sizeof text, "%05d", -7) < 0
            || !same(text, "-0007")) return 6;
    if (snprintf(text, sizeof text, "%g", 3.5) < 0
            || !same(text, "3.5")) return 7;
    if (snprintf(text, sizeof text, "%g", 1000000.0) < 0
            || !same(text, "1e+06")) return 8;
    if (snprintf(text, sizeof text, "%Lg", 12.5L) < 0
            || !same(text, "12.5")) return 9;
    if (snprintf(text, sizeof text, "%g", 0.0) < 0
            || !same(text, "0")) return 23;
    if (snprintf(text, sizeof text, "%.2f", 3.14159) < 0
            || !same(text, "3.14")) return 10;
    if (snprintf(text, sizeof text, "%.0f", 2.7) < 0
            || !same(text, "3")) return 11;
    if (snprintf(text, 4U, "%s", "abcdef") != 6
            || !same(text, "abc")) return 12;
    if (snprintf((char *)0, 0U, "%llu", 12345ULL) != 5) return 13;

    if (snprintf(text, sizeof text, "%#.3o %#.0f %.3g", 7U, 2.0, 0.00313)
            != 14 || !same(text, "007 2. 0.00313")) return 27;
    if (snprintf(text, 4U, "%1000000d", 42) != 1000000 || !same(text, "   ")) return 28;
    const char raw[2] = {'a', 'b'};
    if (snprintf(text, sizeof text, "%*.*s|%hhu|%04X|%%", -4, 2, raw, 257U, 15U)
            != 13 || !same(text, "ab  |1|000F|%")) return 30;
    if (snprintf(text, sizeof text, "%+.*d", -4, 42) != 3 || !same(text, "+42")) return 31;
    char *end = (char *)0;
    const char *number = "  -12.5e2tail";
    double parsed = strtod(number, &end);
    if (parsed != -1250.0 || !same(end, "tail")) return 14;
    const char *invalid = "  nope";
    if (strtof(invalid, &end) != 0.0F || end != invalid) return 15;

    if (strtod("-.75E+rest", &end) != -0.75 || !same(end, "E+rest")) return 29;
    unsigned char *small = malloc(4U);
    if (!small) return 16;
    small[0] = 1U; small[1] = 2U; small[2] = 3U; small[3] = 4U;
    unsigned char *large = realloc(small, 64U);
    if (!large || large[0] != 1U || large[3] != 4U) return 17;
    if ((uintptr_t)large % (uintptr_t)_Alignof(max_align_t) != 0U) return 18;
    if (malloc(SIZE_MAX) != (void *)0) return 19;
    if (malloc((size_t)BTRC_RT_ARENA_BYTES + 1U) != (void *)0) return 24;
    if (calloc(SIZE_MAX, 2U) != (void *)0) return 20;

    char bounded[3] = {'x', 'x', 'Q'};
    strncpy(bounded, "", 2U);
    if (bounded[0] != '\0' || bounded[1] != '\0' || bounded[2] != 'Q') return 21;
    char overlap[7] = "abcdef";
    memmove(overlap + 1, overlap, 5U);
    if (!same(overlap, "aabcde")) return 22;
    char long_text[1501];
    for (size_t i = 0; i < 1500U; ++i) long_text[i] = (char)('a' + i % 26U);
    long_text[1500] = '\0';
    if (printf("%s", long_text) != 1500 || captured_length != 1500U) return 25;
    if (memcmp(captured, long_text, 1500U) != 0) return 26;
    return 0;
}
"""


@requires_host_c_compiler
@pytest.mark.parametrize("c_compiler", HOST_C_COMPILERS, ids=lambda path: Path(path).name)
@pytest.mark.parametrize("ubsan", (False, True), ids=("plain", "ubsan"))
def test_reference_runtime_is_strict_and_width_correct(
    tmp_path: Path,
    c_compiler: str,
    ubsan: bool,
):
    (tmp_path / "btrc_rt.h").write_text(FreestandingRuntime().header)
    source = tmp_path / "reference_runtime.c"
    binary = tmp_path / ("reference_runtime_ubsan" if ubsan else "reference_runtime")
    source.write_text(HARNESS)
    sanitizer_flags = ["-fsanitize=undefined", "-fno-sanitize-recover=all"] if ubsan else []
    compiled = subprocess.run(
        [
            c_compiler,
            *sanitizer_flags,
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-ffreestanding",
            "-fno-builtin",
            f"-I{tmp_path}",
            str(source),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    if (
        compiled.returncode != 0
        and ubsan
        and "ubsan" in compiled.stderr.lower()
        and "not found" in compiled.stderr.lower()
    ):
        pytest.skip("compiler wrapper does not provide its UBSan runtime")
    assert compiled.returncode == 0, compiled.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert result.returncode == 0, f"reference runtime check {result.returncode} failed"


@requires_host_c_compiler
def test_target_can_link_separate_bootstrap_capabilities(tmp_path: Path):
    """Run the same client with memory and ctype supplied by another translation unit."""
    compiler = HOST_C_COMPILERS[0]
    flags = ["-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-fno-builtin"]
    (tmp_path / "btrc_rt.h").write_text(FreestandingRuntime().header)
    source = tmp_path / "client.c"
    source.write_text(HARNESS)
    provider = tmp_path / "target.o"
    binary = tmp_path / "client"
    header = Path(__file__).resolve().parents[3] / "src/runtime/core/Bootstrap.h"
    subprocess.run(
        [
            compiler, *flags, "-DBTRC_FREESTANDING_IMPL", "-DBTRC_RT_EXTERNAL_ALLOCATOR",
            "-DBTRC_RT_EXTERNAL_STRINGS", "-DBTRC_RT_EXTERNAL_NUMBERS", "-x", "c", "-c", str(header), "-o", str(provider),
        ],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    subprocess.run(
        [
            compiler, *flags, "-DBTRC_RT_EXTERNAL_MEMORY", "-DBTRC_RT_EXTERNAL_CTYPE",
            str(source), str(provider), "-o", str(binary),
        ],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    subprocess.run([str(binary)], check=True, timeout=RUN_TIMEOUT)


@requires_host_c_compiler
@pytest.mark.parametrize("c_compiler", HOST_C_COMPILERS, ids=lambda path: Path(path).name)
def test_bootstrap_provider_has_no_host_imports(tmp_path: Path, c_compiler: str):
    """Inspect the optimized object, then call its ABI directly without the surrounding runtime."""
    symbols = shutil.which("llvm-nm") or shutil.which("nm")
    if symbols is None or sys.platform == "win32":
        pytest.skip("the host ABI check uses Unix object tools")
    header = Path(__file__).resolve().parents[3] / "src/runtime/core/Bootstrap.h"
    provider = tmp_path / "provider.o"
    binary = tmp_path / "provider.so"
    subprocess.run(
        [
            c_compiler,
            "-x", "c",
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-ffreestanding",
            "-fno-builtin",
            "-DBTRC_FREESTANDING_IMPL",
            "-fno-stack-protector",
            "-fPIC",
            "-O2",
            "-c", str(header),
            "-o", str(provider),
        ],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    imports = subprocess.check_output([symbols, "-u", str(provider)], timeout=RUN_TIMEOUT, text=True)
    assert not imports.strip(), imports
    exported = subprocess.check_output([symbols, "-g", str(provider)], timeout=RUN_TIMEOUT, text=True)
    names = {line.split()[-1].removeprefix("_") for line in exported.splitlines() if " T " in line}
    assert {
        "memcpy", "memset", "memmove", "memcmp", "strlen", "strcpy", "strncpy", "strcmp", "strncmp",
        "strchr", "strstr", "isspace", "isdigit", "isalpha", "tolower", "toupper", "btrcBoundedSize", "btrcArenaReserve", "btrcArenaResize",
        "btrcParseReal", "btrcPut", "btrcPad", "btrcDigits", "btrcEmitInteger",
        "btrcReadDecimal", "btrcNextField", "btrcResolveWidth", "btrcEmitText", "btrcFinishFormat",
        "btrcNormalize", "btrcNextDigit", "btrcSignificantDigits", "btrcEmitExponent",
        "btrcEmitFixed", "btrcEmitMagnitude", "btrcEmitReal",
    } == names
    # Darwin requires libSystem for the loader even when the object imports nothing.
    link = ["-dynamiclib"] if sys.platform == "darwin" else ["-shared", "-nostdlib", "-Wl,-Bsymbolic"]
    subprocess.run(
        [c_compiler, *link, str(provider), "-o", str(binary)],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    lib = ctypes.CDLL(str(binary))
    ptr, size = ctypes.c_void_p, ctypes.c_size_t
    lib.memcmp.argtypes = [ptr, ptr, size]
    lib.memmove.argtypes = [ptr, ptr, size]
    lib.memmove.restype = ptr
    for left, right in ((b"", b""), (b"\0\x80", b"\0\x7f"), (b"\xff", b"\0"), (b"aa", b"az")):
        actual = lib.memcmp(left, right, len(left))
        assert (actual > 0) - (actual < 0) == (left > right) - (left < right)
    for dest, source in ((0, 1), (1, 0), (0, 0)):
        data = ctypes.create_string_buffer(b"abcdef")
        start = ctypes.addressof(data)
        expected = bytearray(data.raw)
        expected[dest : dest + 5] = expected[source : source + 5]
        assert lib.memmove(start + dest, start + source, 5) == start + dest
        assert data.raw == expected

    lib.btrcBoundedSize.argtypes = [size, size, size, ctypes.POINTER(size)]
    lib.btrcBoundedSize.restype = ctypes.c_bool
    maximum = size(-1).value
    half = 1 << (ctypes.sizeof(size) * 4)
    for count, width, limit in (
        (half - 1, half - 1, maximum), (half, half, maximum),
        (half - 1, half, (half - 1) * half - 1),
        (0, maximum, 0), (maximum, 0, 0), (3, 13, 39), (3, 13, 38),
        (maximum, 1, maximum), (maximum, 2, maximum), (2, maximum, maximum),
    ):
        actual = size(17)
        fits = count * width <= limit
        assert lib.btrcBoundedSize(count, width, limit, ctypes.byref(actual)) == fits
        assert actual.value == (count * width if fits else 17)

    # An overfull request cannot consume the cursor or overwrite the previous block.
    arena = ctypes.create_string_buffer(b"\x7f" * 128)
    cursor = size()
    alignment = ctypes.sizeof(size)
    state = (arena, 128, ctypes.byref(cursor), alignment, alignment)
    lib.btrcArenaReserve.argtypes = [ptr, size, ctypes.POINTER(size), size, size, size, size, ctypes.c_int]
    lib.btrcArenaReserve.restype = ptr
    reserve = lib.btrcArenaReserve
    first = reserve(*state, 3, 5, 1)
    assert first == ctypes.addressof(arena) + alignment
    assert ctypes.string_at(first, 15) == bytes(15)
    before = cursor.value, arena.raw
    assert reserve(*state, size(-1), 2, 1) is None
    assert reserve(*state, 1, 128, 0) is None
    assert (cursor.value, arena.raw) == before
    remaining = 128 - cursor.value - alignment
    assert reserve(*state, 1, remaining, 0)
    assert cursor.value == 128
