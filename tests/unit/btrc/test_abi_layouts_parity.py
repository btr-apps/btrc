"""Byte-identical parity and strict C11 verification for @packed, @align(N), unions, volatile, and C bitfields."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import cross_target_environment
from tests.harness.toolchains import RUN_TIMEOUT, TRANSPILE_TIMEOUT, sanitizer_clang
from tests.unit.btrc.diagnostic_harness import diagnostic_identity
from tests.unit.btrc.production_readiness_harness import compile_diagnostic_pair
from tests.unit.btrc.selfhost_snippet_harness import (
    CC,
    compile_reference_source,
    compile_source,
    strict_build_and_run,
)
from tests.unit.btrc.test_native_packages import (
    REPO,
    _environment,
    _host_target,
    _manifest,
)

REFUSALS = [
    pytest.param(
        "@packed class C { public int x = 0; }\nint main() { return 0; }\n",
        ("@packed applies only to struct and union declarations", 1, 1),
        id="packed-on-class",
    ),
    pytest.param(
        "@align(16) void f() {}\nint main() { return 0; }\n",
        ("@align applies only to struct and union declarations", 1, 1),
        id="align-on-function",
    ),
    pytest.param(
        "@packed struct Fwd;\nint main() { return 0; }\n",
        ("@packed cannot be applied to a forward declaration", 1, 1),
        id="packed-forward",
    ),
    pytest.param(
        "@align(16) struct Fwd;\nint main() { return 0; }\n",
        ("@align cannot be applied to a forward declaration", 1, 1),
        id="align-forward",
    ),
    pytest.param(
        "@packed(3) struct Bad { int x; };\nint main() { return 0; }\n",
        ("@packed alignment must be 1, 2, 4, 8, or 16", 1, 1),
        id="packed-bad-align",
    ),
    pytest.param(
        "@packed @packed struct Dup { int x; };\nint main() { return 0; }\n",
        ("duplicate @packed annotation", 1, 9),
        id="packed-duplicate",
    ),
    pytest.param(
        "@align(3) struct Bad { int x; };\nint main() { return 0; }\n",
        ("@align requires a power-of-two alignment from 1 to 4096", 1, 1),
        id="align-not-pow2",
    ),
    pytest.param(
        "@align(8192) struct Bad { int x; };\nint main() { return 0; }\n",
        ("@align requires a power-of-two alignment from 1 to 4096", 1, 1),
        id="align-too-large",
    ),
    pytest.param(
        "@align struct Bad { int x; };\nint main() { return 0; }\n",
        ("@align requires a power-of-two alignment from 1 to 4096", 1, 1),
        id="align-missing-arg",
    ),
    pytest.param(
        "@align(16) @align(32) struct Dup { int x; };\nint main() { return 0; }\n",
        ("duplicate @align annotation", 1, 12),
        id="align-duplicate",
    ),
    pytest.param(
        "@align(0) struct Zero { int x; };\nint main() { return 0; }\n",
        ("@align requires a power-of-two alignment from 1 to 4096", 1, 1),
        id="align-zero",
    ),
    pytest.param(
        "@packed @align(16) struct Both { unsigned char tag; unsigned int val; };\nint main() { return 0; }\n",
        (
            "@packed and @align cannot be combined on the same declaration; "
            "nest a @packed struct inside an @align struct",
            1,
            1,
        ),
        id="packed-and-align-combined",
    ),
]


@pytest.mark.parametrize(("source", "expected"), REFUSALS)
def test_layout_decorator_refusals_match_in_both_compilers(
    semantic_btrcc: Path, tmp_path: Path, source: str, expected: tuple[str, int, int]
) -> None:
    selfhost, reference = compile_diagnostic_pair(semantic_btrcc, tmp_path, source)
    assert selfhost.returncode != 0 and reference.returncode != 0
    assert diagnostic_identity(selfhost.stderr) == expected
    assert diagnostic_identity(reference.stderr) == expected


def test_empty_rich_enum_variants_initialize_the_union(semantic_btrcc: Path, tmp_path: Path) -> None:
    """Copying a conditional result must not read an uninitialized payload (#268)."""
    source = """\
enum class Turn {
    Unchanged,
    Changed(int index),
    Range(int first, int last),
    Dismissed
}

Turn tick(int index) {
    if (index < 0) { return Turn.Dismissed(); }
    if (index > 1) { return Turn.Range(1, index); }
    return index > 0 ? Turn.Changed(index) : Turn.Unchanged();
}

int main() {
    Turn unchanged = tick(0);
    Turn changed = tick(1);
    Turn span = tick(2);
    Turn dismissed = tick(-1);
    if (unchanged.tag != Turn.Unchanged || dismissed.tag != Turn.Dismissed) { return 1; }
    if (changed.tag != Turn.Changed || changed.data.Changed.index != 1) { return 2; }
    if (span.tag != Turn.Range || span.data.Range.first != 1 || span.data.Range.last != 2) { return 3; }
    return 0;
}
"""
    selfhost, selfhost_c = compile_source(semantic_btrcc, tmp_path, source)
    reference, reference_c = compile_reference_source(tmp_path, source)
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference.returncode == 0, reference.stderr
    assert selfhost_c.read_bytes() == reference_c.read_bytes()
    # Keep the check effective on compilers that miss the GCC 16 warning.
    assert selfhost_c.read_text().count("Turn __result = {0};") == 2
    strict_build_and_run(selfhost_c, tmp_path / "turn", optimization="-O2")


def test_packed_aligned_union_volatile_bitfields_strict_c11_parity(semantic_btrcc: Path, tmp_path: Path) -> None:
    source = """\
#include <stddef.h>
#include <stdint.h>

@packed
struct WireHeader {
    uint8_t tag;
    uint32_t length;
};

@packed(2)
struct HalfPacked {
    uint8_t tag;
    uint32_t value;
};

@align(64)
struct CacheLine {
    uint32_t sequence;
    uint32_t payload;
};

@align(16)
struct AlignedWireFrame {
    struct WireHeader header;
    uint8_t checksum;
};

@align(32)
union MmioWord {
    uint32_t raw;
    float asFloat;
    uint8_t bytes[4];
};

@align(16)
struct DeviceRegs {
    volatile uint32_t status;
    volatile uint32_t control;
    union {
        uint32_t irqMask;
        uint8_t irqBytes[4];
    };
};

int main() {
    if (sizeof(struct WireHeader) != (size_t)5) { return 1; }
    if (sizeof(struct HalfPacked) != (size_t)6) { return 2; }
    if (sizeof(struct CacheLine) != (size_t)64) { return 3; }
    if (sizeof(struct AlignedWireFrame) != (size_t)16) { return 4; }
    if (sizeof(union MmioWord) != (size_t)32) { return 5; }
    struct WireHeader hdr = {0x7Au, 0x12345678u};
    if (hdr.tag != 0x7Au || hdr.length != 0x12345678u) { return 6; }
    union MmioWord w;
    w.raw = 0x3F800000u;
    if (w.asFloat != 1.0f) { return 7; }
    struct DeviceRegs regs;
    regs.status = 0x11u;
    regs.control = 0x22u;
    regs.irqMask = 0x05040302u;
    if (regs.status != 0x11u || regs.control != 0x22u || regs.irqMask != 0x05040302u) { return 8; }
    struct CacheLine cl = {7u, 99u};
    struct CacheLine* clPtr = &cl;
    uintptr_t clAddr = (uintptr_t)clPtr;
    if (clAddr % (uintptr_t)64 != (uintptr_t)0) { return 9; }
    if (sizeof(struct DeviceRegs) != (size_t)16) { return 10; }
    return 0;
}
"""
    selfhost, selfhost_c = compile_source(semantic_btrcc, tmp_path, source)
    reference, reference_c = compile_reference_source(tmp_path, source)
    assert selfhost.returncode == 0, selfhost.stderr
    assert reference.returncode == 0, reference.stderr
    assert selfhost_c.read_bytes() == reference_c.read_bytes()

    binary = tmp_path / "layouts"
    built = subprocess.run(
        [
            *CC,
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            str(selfhost_c),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert built.returncode == 0, built.stderr
    ran = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr

    clang = sanitizer_clang()
    if clang is not None:
        env = dict(os.environ)
        if sys.platform == "darwin":
            for key in (
                "DEVELOPER_DIR",
                "SDKROOT",
                "NIX_CFLAGS_COMPILE",
                "NIX_LDFLAGS",
                "LIBRARY_PATH",
                "MACOSX_DEPLOYMENT_TARGET",
            ):
                env.pop(key, None)
            env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        san_bin = tmp_path / "layouts_san"
        built_san = subprocess.run(
            [
                clang,
                "-std=c11",
                "-O1",
                "-g",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=undefined",
                str(selfhost_c),
                "-o",
                str(san_bin),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        assert built_san.returncode == 0, built_san.stderr
        ran_san = subprocess.run([str(san_bin)], capture_output=True, text=True, env=env, timeout=60)
        assert ran_san.returncode == 0, ran_san.stderr


def test_native_c_bitfield_and_union_projection_parity(semantic_btrcc: Path, tmp_path: Path) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeLayout",
        native=(
            '\n[[native.bindings]]\nmodule = "HwApi"\nheader = "HwApi.h"\n'
            'language = "c"\nstandard = "c11"\n'
            'symbols = ["VirtqFlags", "MmioPayload", "MmioPacket", "checkFlags", "checkPacket"]\n'
            'realtime-safe = ["checkFlags", "checkPacket"]\n'
        ),
    )
    (root / "HwApi.h").write_text(
        "#include <stdint.h>\n"
        "typedef struct VirtqFlags {\n"
        "    uint32_t next : 1;\n"
        "    uint32_t write : 1;\n"
        "    uint32_t indirect : 1;\n"
        "    uint32_t : 13;\n"
        "    uint32_t extra : 16;\n"
        "} VirtqFlags;\n"
        "typedef union MmioPayload {\n"
        "    uint32_t u32;\n"
        "    float f32;\n"
        "} MmioPayload;\n"
        "typedef struct MmioPacket {\n"
        "    uint8_t kind;\n"
        "    MmioPayload payload;\n"
        "    VirtqFlags flags;\n"
        "} MmioPacket;\n"
        "static inline int checkFlags(const VirtqFlags* f) {\n"
        "    return (f->next == 1u && f->write == 0u && f->indirect == 1u && f->extra == 0xBEEFu) ? 0 : 1;\n"
        "}\n"
        "static inline int checkPacket(const MmioPacket* p) {\n"
        "    return (p->kind == 3u && p->payload.u32 == 0x3F800000u && checkFlags(&p->flags) == 0) ? 0 : 1;\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "src/HwApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        "import ./HwApi.btrc;\n"
        "@realtime int verifyHardware() {\n"
        "    VirtqFlags f;\n"
        "    f.next = 1u;\n"
        "    f.write = 0u;\n"
        "    f.indirect = 1u;\n"
        "    f.extra = 0xBEEFu;\n"
        "    if (checkFlags(&f) != 0) { return 1; }\n"
        "    MmioPacket p;\n"
        "    p.kind = 3u;\n"
        "    p.payload.f32 = 1.0f;\n"
        "    p.flags = f;\n"
        "    if (p.payload.u32 != 0x3F800000u) { return 2; }\n"
        "    return checkPacket(&p);\n"
        "}\n"
        "int main() { return verifyHardware(); }\n",
        encoding="utf-8",
    )
    target = _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        plan = tmp_path / f"{name}.json"
        generated = tmp_path / f"{name}.c"
        result = subprocess.run(
            [
                *command,
                "--no-stdlib",
                "--no-cache",
                "--target",
                target,
                "--emit-link-plan",
                str(plan),
                str(source),
                "-o",
                str(generated),
            ],
            cwd=REPO,
            capture_output=True,
            timeout=TRANSPILE_TIMEOUT,
            env=environment,
        )
        assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    plan = tmp_path / "selfhost.json"
    generated = tmp_path / "selfhost.c"
    assert plan.read_bytes() == (tmp_path / "reference.json").read_bytes()
    assert generated.read_bytes() == (tmp_path / "reference.c").read_bytes()

    executable = tmp_path / "hw"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    completed = subprocess.run([str(executable)], capture_output=True, timeout=RUN_TIMEOUT)
    assert completed.returncode == 0, completed.stderr

    # Taking the address of a projected C bit-field must fail identically in both compilers.
    bad_source = root / "src/BadAddr.btrc"
    bad_source.write_text(
        "import ./HwApi.btrc;\nint main() { VirtqFlags f; uint32_t* p = &f.next; return p == null ? 0 : 1; }\n",
        encoding="utf-8",
    )
    bad_results = {}
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        bad_results[name] = subprocess.run(
            [
                *command,
                "--no-stdlib",
                "--no-cache",
                "--target",
                target,
                str(bad_source),
                "-o",
                str(tmp_path / f"bad_{name}.c"),
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=TRANSPILE_TIMEOUT,
            env=environment,
        )
    assert bad_results["reference"].returncode == 1
    assert bad_results["selfhost"].returncode == 1
    ref_id = diagnostic_identity(bad_results["reference"].stderr)
    sh_id = diagnostic_identity(bad_results["selfhost"].stderr)
    assert "Cannot take the address of bit-field 'VirtqFlags.next'" in ref_id[0]
    assert sh_id == ref_id
