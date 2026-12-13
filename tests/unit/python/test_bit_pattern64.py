"""Regression tests for BitPattern64 in Library.Core.Bytes.BitPattern (btrc#328)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder

ROOT = Path(__file__).resolve().parents[3]

BIT_PATTERN_SOURCE = r"""
import Library.Core.Bytes.BitPattern;

int main() {
	/* 64-bit normal doubles */
	if (BitPattern64.fromFloatingPoint(1.0) != 0x3FF0000000000000ULL) { return 1; }
	if (BitPattern64.floatingPoint(0x4000000000000000ULL) != 2.0) { return 2; }
	if (BitPattern64.fromFloatingPoint(-2.5) != 0xC004000000000000ULL) { return 3; }
	if (BitPattern64.floatingPoint(0xC004000000000000ULL) != -2.5) { return 4; }

	/* Signed zeros */
	double posZero = BitPattern64.floatingPoint(0x0000000000000000ULL);
	double negZero = BitPattern64.floatingPoint(0x8000000000000000ULL);
	if (BitPattern64.fromFloatingPoint(posZero) != 0x0000000000000000ULL) { return 5; }
	if (BitPattern64.fromFloatingPoint(negZero) != 0x8000000000000000ULL) { return 6; }

	/* Subnormals */
	unsigned long long minSub = 0x0000000000000001ULL;
	unsigned long long negMaxSub = 0x800FFFFFFFFFFFFFULL;
	if (BitPattern64.fromFloatingPoint(BitPattern64.floatingPoint(minSub)) != minSub) { return 7; }
	if (BitPattern64.fromFloatingPoint(BitPattern64.floatingPoint(negMaxSub)) != negMaxSub) { return 8; }

	/* Infinities */
	unsigned long long posInf = 0x7FF0000000000000ULL;
	unsigned long long negInf = 0xFFF0000000000000ULL;
	if (BitPattern64.fromFloatingPoint(BitPattern64.floatingPoint(posInf)) != posInf) { return 9; }
	if (BitPattern64.fromFloatingPoint(BitPattern64.floatingPoint(negInf)) != negInf) { return 10; }

	/* Quiet NaN payload preservation (positive and negative sign bit) */
	unsigned long long qnan1 = 0x7FF8000000000001ULL;
	unsigned long long qnan2 = 0x7FF8123456789ABCULL;
	unsigned long long negQnan = 0xFFF8DEADBEEFCAFEULL;
	if (BitPattern64.fromFloatingPoint(BitPattern64.floatingPoint(qnan1)) != qnan1) { return 11; }
	if (BitPattern64.fromFloatingPoint(BitPattern64.floatingPoint(qnan2)) != qnan2) { return 12; }
	if (BitPattern64.fromFloatingPoint(BitPattern64.floatingPoint(negQnan)) != negQnan) { return 13; }

	/* 64-bit signed integer bit-exact conversions */
	if (BitPattern64.signedInteger(0xFFFFFFFFFFFFFFFFULL) != -1LL) { return 14; }
	if (BitPattern64.fromSignedInteger(-2LL) != 0xFFFFFFFFFFFFFFFEULL) { return 15; }
	long long minI64 = BitPattern64.signedInteger(0x8000000000000000ULL);
	if (BitPattern64.fromSignedInteger(minI64) != 0x8000000000000000ULL) { return 16; }
	long long maxI64 = BitPattern64.signedInteger(0x7FFFFFFFFFFFFFFFULL);
	if (BitPattern64.fromSignedInteger(maxI64) != 0x7FFFFFFFFFFFFFFFULL) { return 17; }

	/* 32-bit parity check (signed zero & qNaN payload) */
	if (BitPattern32.fromFloatingPoint(BitPattern32.floatingPoint(0x80000000u)) != 0x80000000u) { return 18; }
	if (BitPattern32.fromFloatingPoint(BitPattern32.floatingPoint(0x7FC12345u)) != 0x7FC12345u) { return 19; }
	return 0;
}
"""


def _host_target_label() -> str:
    if sys.platform == "darwin":
        return "macos-aarch64" if os.uname().machine == "arm64" else "macos-x86_64"
    return "linux-x86_64"


@pytest.mark.parametrize("sanitize", [False, True])
def test_bit_pattern64_roundtrip_and_edge_cases(sanitize: bool, tmp_path: Path) -> None:
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    source = tmp_path / "BitPattern64Check.btrc"
    source.write_text(BIT_PATTERN_SOURCE, encoding="utf-8")
    out_c = tmp_path / "BitPattern64Check.c"
    plan_path = tmp_path / "BitPattern64Check.json"
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--strict-imports",
            "--target",
            _host_target_label(),
            "--emit-link-plan",
            str(plan_path),
            "--no-cache",
            "-o",
            str(out_c),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr

    exe = tmp_path / ("BitPattern64Check_san" if sanitize else "BitPattern64Check")
    compile_flags = ["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"] if sanitize else ["-O2"]
    link_flags = ["-fsanitize=address,undefined"] if sanitize else []
    NativePlanBuilder().build(
        plan_path=plan_path,
        generated_c=out_c,
        output=exe,
        cc=cc,
        compile_flags=compile_flags,
        link_flags=link_flags,
    )
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    env = {k: v for k, v in os.environ.items() if sys.platform != "darwin" or k not in nix_on_apple}
    if sanitize:
        env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, env=env)
    assert run.returncode == 0, f"exit={run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}"
