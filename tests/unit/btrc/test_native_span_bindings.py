"""Byte-identical parity, runtime guards, and validation for C [[native.bindings]] spans."""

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
from tests.unit.btrc.test_native_packages import (
    REPO,
    _environment,
    _host_target,
    _manifest,
)


def _transpile_both(
    semantic_btrcc: Path,
    tmp_path: Path,
    source: Path,
) -> tuple[
    subprocess.CompletedProcess[bytes], subprocess.CompletedProcess[bytes], Path, Path
]:
    target = _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    results: dict[str, subprocess.CompletedProcess[bytes]] = {}
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        plan = tmp_path / f"{name}.json"
        generated = tmp_path / f"{name}.c"
        results[name] = subprocess.run(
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
    return (
        results["reference"],
        results["selfhost"],
        tmp_path / "selfhost.json",
        tmp_path / "selfhost.c",
    )


def test_native_span_projection_parity_and_execution(
    semantic_btrcc: Path, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeSpan",
        native=(
            '\n[[native.bindings]]\nmodule = "AudioApi"\nheader = "AudioApi.h"\n'
            'language = "c"\nstandard = "c11"\n'
            'symbols = ["scaleBuffer", "dotProduct", "xorBytes", "sumConstBytes", "sumNonnull"]\n'
            'realtime-safe = ["scaleBuffer", "dotProduct"]\n'
            "spans = [\n"
            '    "scaleBuffer.dst:count",\n'
            '    "dotProduct.a:count",\n'
            '    "dotProduct.b:count",\n'
            '    "xorBytes.data:n",\n'
            '    "sumConstBytes.data:n",\n'
            '    "sumNonnull.values:count",\n'
            "]\n"
        ),
    )
    (root / "AudioApi.h").write_text(
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        '#pragma clang diagnostic ignored "-Wnullability-extension"\n'
        '#pragma clang diagnostic ignored "-Wnullability-completeness"\n'
        "static inline void scaleBuffer(float* dst, size_t count, float gain) {\n"
        "    for (size_t i = 0; i < count; i++) { dst[i] *= gain; }\n"
        "}\n"
        "static inline float dotProduct(const float* a, const float* b, size_t count) {\n"
        "    float acc = 0.0f;\n"
        "    for (size_t i = 0; i < count; i++) { acc += a[i] * b[i]; }\n"
        "    return acc;\n"
        "}\n"
        "static inline int xorBytes(void* data, int n, unsigned char key) {\n"
        "    unsigned char* p = (unsigned char*)data;\n"
        "    for (int i = 0; i < n; i++) { p[i] ^= key; }\n"
        "    return n;\n"
        "}\n"
        "static inline unsigned int sumConstBytes(const void* data, uint32_t n) {\n"
        "    const unsigned char* p = (const unsigned char*)data;\n"
        "    unsigned int sum = 0;\n"
        "    for (uint32_t i = 0; i < n; i++) { sum += p[i]; }\n"
        "    return sum;\n"
        "}\n"
        "static inline int sumNonnull(const int* _Nonnull values, size_t count) {\n"
        "    int sum = 0;\n"
        "    for (size_t i = 0; i < count; i++) { sum += values[i]; }\n"
        "    return sum;\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "src/AudioApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        "import ./AudioApi.btrc;\n"
        "@realtime float processBlock(Span<float> dst, Span<const float> ref, float gain) {\n"
        "    scaleBuffer(dst, gain);\n"
        "    Span<float> empty = Span((float*)null, 0);\n"
        "    scaleBuffer(empty, gain);\n"
        "    return dotProduct(dst, ref);\n"
        "}\n"
        "int main() {\n"
        "    float samples[4] = {1.0f, 2.0f, 3.0f, 4.0f};\n"
        "    const float weights[4] = {2.0f, 1.0f, 0.5f, 0.25f};\n"
        "    float dot = processBlock(Span(samples), Span(weights), 2.0f);\n"
        "    if (dot != 13.0f) { return 1; }\n"
        "    if (samples[0] != 2.0f || samples[3] != 8.0f) { return 2; }\n"
        "    unsigned char bytes[3] = {10, 20, 30};\n"
        "    if (xorBytes(Span(bytes), (unsigned char)0xFF) != 3) { return 3; }\n"
        "    if (xorBytes(Span(bytes), (unsigned char)0xFF) != 3) { return 4; }\n"
        "    const unsigned char roBytes[3] = {10, 20, 30};\n"
        "    if (sumConstBytes(Span(roBytes)) != 60u) { return 5; }\n"
        "    if (sumConstBytes(Span(bytes)) != 60u) { return 6; }\n"
        "    const int nums[3] = {7, 8, 9};\n"
        "    if (sumNonnull(Span(nums)) != 24) { return 7; }\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    reference, selfhost, plan, generated = _transpile_both(
        semantic_btrcc, tmp_path, source
    )
    assert reference.returncode == 0, reference.stderr.decode("utf-8", errors="replace")
    assert selfhost.returncode == 0, selfhost.stderr.decode("utf-8", errors="replace")
    assert plan.read_bytes() == (tmp_path / "reference.json").read_bytes()
    code = generated.read_bytes()
    assert code == (tmp_path / "reference.c").read_bytes()
    text = code.decode("utf-8")
    assert "__builtin_trap()" in text
    assert "Native call scaleBuffer:" not in text
    assert "Native call dotProduct:" not in text
    assert "Native call xorBytes: invalid span argument data" in text
    assert "INT_MAX" in text
    assert "UINT_MAX" in text

    executable = tmp_path / "native_span"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    completed = subprocess.run(
        [str(executable)], capture_output=True, timeout=RUN_TIMEOUT
    )
    assert completed.returncode == 0, completed.stderr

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
        san_bin = tmp_path / "native_span_san"
        built = subprocess.run(
            [
                clang,
                "-std=c11",
                "-O1",
                "-g",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=undefined",
                f"-I{root}",
                str(generated),
                "-o",
                str(san_bin),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=RUN_TIMEOUT,
        )
        assert built.returncode == 0, built.stderr
        ran = subprocess.run(
            [str(san_bin)], capture_output=True, text=True, env=env, timeout=RUN_TIMEOUT
        )
        assert ran.returncode == 0, ran.stderr


@pytest.mark.parametrize(
    ("body", "expected_stderr"),
    [
        (
            "float a[4] = {1.0f, 2.0f, 3.0f, 4.0f};\n"
            "float b[3] = {1.0f, 2.0f, 3.0f};\n"
            "return dotProduct(Span(a), Span(b)) > 0.0f ? 0 : 1;\n",
            "",
        ),
        (
            "Span<const int> empty = Span((const int*)null, 0);\n"
            "return sumNonnull(empty);\n",
            "Native call sumNonnull: invalid span argument values",
        ),
        (
            "unsigned char big[300];\n"
            "for (size_t i = 0; i < 300; i++) { big[i] = 1; }\n"
            "return xorSmall(Span(big), (unsigned char)0x55);\n",
            "Native call xorSmall: span length out of range for data",
        ),
        (
            "Span<float> bogus = Span((float*)null, 2);\n"
            "scaleBuffer(bogus, 2.0f);\n"
            "return 0;\n",
            "",
        ),
    ],
    ids=[
        "shared-length-mismatch",
        "nonnull-empty-span",
        "narrowing-uint8-overflow",
        "realtime-invalid-span",
    ],
)
def test_native_span_runtime_guards(
    semantic_btrcc: Path, tmp_path: Path, body: str, expected_stderr: str
) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeSpanGuard",
        native=(
            '\n[[native.bindings]]\nmodule = "GuardApi"\nheader = "GuardApi.h"\n'
            'language = "c"\nstandard = "c11"\n'
            'symbols = ["scaleBuffer", "dotProduct", "xorSmall", "sumNonnull"]\n'
            'realtime-safe = ["scaleBuffer", "dotProduct"]\n'
            "spans = [\n"
            '    "scaleBuffer.dst:count",\n'
            '    "dotProduct.a:count",\n'
            '    "dotProduct.b:count",\n'
            '    "xorSmall.data:n",\n'
            '    "sumNonnull.values:count",\n'
            "]\n"
        ),
    )
    (root / "GuardApi.h").write_text(
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        '#pragma clang diagnostic ignored "-Wnullability-extension"\n'
        '#pragma clang diagnostic ignored "-Wnullability-completeness"\n'
        "static inline void scaleBuffer(float* dst, size_t count, float gain) {\n"
        "    for (size_t i = 0; i < count; i++) { dst[i] *= gain; }\n"
        "}\n"
        "static inline float dotProduct(const float* a, const float* b, size_t count) {\n"
        "    float acc = 0.0f;\n"
        "    for (size_t i = 0; i < count; i++) { acc += a[i] * b[i]; }\n"
        "    return acc;\n"
        "}\n"
        "static inline int xorSmall(void* data, uint8_t n, unsigned char key) {\n"
        "    unsigned char* p = (unsigned char*)data;\n"
        "    for (uint8_t i = 0; i < n; i++) { p[i] ^= key; }\n"
        "    return (int)n;\n"
        "}\n"
        "static inline int sumNonnull(const int* _Nonnull values, size_t count) {\n"
        "    int sum = 0;\n"
        "    for (size_t i = 0; i < count; i++) { sum += values[i]; }\n"
        "    return sum;\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "src/GuardApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        f"import ./GuardApi.btrc;\nint main() {{\n{body}}}\n", encoding="utf-8"
    )
    reference, selfhost, plan, generated = _transpile_both(
        semantic_btrcc, tmp_path, source
    )
    assert reference.returncode == 0, reference.stderr.decode("utf-8", errors="replace")
    assert selfhost.returncode == 0, selfhost.stderr.decode("utf-8", errors="replace")
    assert generated.read_bytes() == (tmp_path / "reference.c").read_bytes()

    executable = tmp_path / "guard"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    completed = subprocess.run(
        [str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT
    )
    assert completed.returncode != 0
    if expected_stderr:
        assert expected_stderr in completed.stderr
    else:
        assert completed.stderr == ""


@pytest.mark.parametrize(
    ("extra_toml", "main_body", "expected_error"),
    [
        (
            'spans = ["scale.dst:count"]\n',
            "const float vals[2] = {1.0f, 2.0f}; scale(Span(vals), 2.0f); return 0;",
            "expects 'Span<float>' but got 'Span<const float>'",
        ),
        (
            'spans = "scale.dst:count"\n',
            "return 0;",
            "must be an array",
        ),
        (
            'spans = ["scale.dst"]\n',
            "return 0;",
            "selected function.pointer:length pairs",
        ),
        (
            'spans = ["scale.dst:count", "scale.dst:count"]\n',
            "return 0;",
            "duplicate",
        ),
        (
            'spans = ["missing.dst:count"]\n',
            "return 0;",
            "selected function.pointer:length pairs",
        ),
        (
            'spans = ["scale.missing:count"]\n',
            "return 0;",
            "spans names unknown function or parameter",
        ),
        (
            'spans = ["scale.dst:missing"]\n',
            "return 0;",
            "spans names unknown length parameter 'missing' on 'scale'",
        ),
        (
            'spans = ["scale.gain:count"]\n',
            "return 0;",
            "spans pointer parameter must be a C pointer",
        ),
        (
            'spans = ["scale.dst:gain"]\n',
            "return 0;",
            "spans length parameter must have an integral type",
        ),
        (
            'spans = ["scale.dst:count"]\nread-only-borrows = ["scale.dst"]\n',
            "return 0;",
            "spans parameters cannot also declare read-only-borrows or resource mappings",
        ),
    ],
    ids=[
        "const-span-to-mutable-param",
        "spans-not-array",
        "spans-bad-syntax",
        "spans-duplicate-ptr",
        "spans-unselected-fn",
        "spans-unknown-ptr",
        "spans-unknown-len",
        "spans-non-pointer",
        "spans-non-integral-len",
        "spans-conflict-borrow",
    ],
)
def test_native_span_constness_and_validation_parity(
    semantic_btrcc: Path,
    tmp_path: Path,
    extra_toml: str,
    main_body: str,
    expected_error: str,
) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "nativeSpanReject",
        native=(
            '\n[[native.bindings]]\nmodule = "Api"\nheader = "Api.h"\n'
            'language = "c"\nstandard = "c11"\nsymbols = ["scale"]\n'
            f"{extra_toml}"
        ),
    )
    (root / "Api.h").write_text(
        "#include <stddef.h>\nstatic inline void scale(float* dst, size_t count, float gain) { (void)dst; (void)count; (void)gain; }\n",
        encoding="utf-8",
    )
    (root / "src/Api.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        f"import ./Api.btrc;\nint main() {{ {main_body} }}\n", encoding="utf-8"
    )
    reference, selfhost, _plan, _generated = _transpile_both(
        semantic_btrcc, tmp_path, source
    )
    assert reference.returncode == 1, reference.stderr
    assert selfhost.returncode == 1, selfhost.stderr
    ref_stderr = reference.stderr.decode("utf-8", errors="replace")
    sh_stderr = selfhost.stderr.decode("utf-8", errors="replace")
    if "Main.btrc:" in ref_stderr:
        ref_id = diagnostic_identity(ref_stderr)
        sh_id = diagnostic_identity(sh_stderr)
        assert expected_error in ref_id[0], ref_id
        assert sh_id == ref_id
    else:
        assert expected_error in ref_stderr, ref_stderr
        assert expected_error in sh_stderr, sh_stderr
