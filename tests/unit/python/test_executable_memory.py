"""Regression tests for Library.System.Memory.ExecutableMemory (btrc#331).

Verifies W^X executable memory allocation, batched beginWrite/endWrite emission,
atomic patchU32 hot-patching + icache invalidation, typed invocation trampolines,
RAII cleanup, and Windows cross-compilation.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.generated import TARGET_ROWS
from src.runtime.link_plan.native_plan import NativePlanBuilder, TargetToolchain
from tests.harness.runner import TargetEnvironment

ROOT = Path(__file__).resolve().parents[3]


EXEC_MEM_ARM64_SOURCE = r"""
import Library.Core.Bytes;
import Library.System.Memory.ExecutableMemory;

int main() {
	if (!ExecutableMemory.isSupported()) { return 1; }
	long long page = ExecutableMemory.pageSize();
	if (page < 4096LL) { return 2; }

	var mem = ExecutableMemory.allocate(1024LL);
	if (!mem.isOpen() || mem.isWritable()) { return 3; }
	if (mem.capacity() < page || (mem.capacity() % page) != 0LL) { return 4; }
	unsigned long long base = mem.baseAddress();
	if (base == 0ULL || mem.addressAt(64LL) != base + 64ULL) { return 5; }

	/* Emit two ARM64 blocks in one batched W^X write window:
	 *   offset 0:  add x0, x0, x1; ret          (0x8B010000, 0xD65F03C0)
	 *   offset 16: add x0, x0, x1; add x0, x0, x2; add x0, x0, x3; ret
	 *   offset 64: movz x0, #7; ret             (0xD28000E0, 0xD65F03C0)
	 *   offset 96: movz x0, #99; ret            (0xD2800C60, 0xD65F03C0)
	 */
	mem.beginWrite();
	if (!mem.isWritable()) { return 6; }
	mem.writeU32(0LL, 0x8B010000u);
	mem.writeU32(4LL, 0xD65F03C0u);
	mem.writeU32(16LL, 0x8B010000u);
	mem.writeU32(20LL, 0x8B020000u);
	mem.writeU32(24LL, 0x8B030000u);
	mem.writeU32(28LL, 0xD65F03C0u);
	mem.writeU32(64LL, 0xD28000E0u);
	mem.writeU32(68LL, 0xD65F03C0u);
	mem.writeU32(96LL, 0xD2800C60u);
	mem.writeU32(100LL, 0xD65F03C0u);

	/* Executing while writable must throw. */
	bool refusedWriteExec = false;
	try { mem.call0(64LL); } catch (string err) { refusedWriteExec = true; }
	if (!refusedWriteExec) { return 7; }
	mem.endWrite();
	if (mem.isWritable()) { return 8; }

	if (mem.callWithU64(0LL, 40ULL, 2ULL) != 42ULL) { return 9; }
	if (mem.call2(0LL, 0x100000000ULL, 0x23456789ULL) != 0x123456789ULL) { return 10; }
	if (mem.call4(16LL, 10ULL, 20ULL, 30ULL, 40ULL) != 100ULL) { return 11; }
	if (mem.call0(64LL) != 7ULL) { return 12; }

	/* Hot-patch offset 64 to direct-chain `b +32` (offset 64 -> offset 96): 0x14000008. */
	mem.patchU32(64LL, 0x14000008u);
	if (mem.readU32(64LL) != 0x14000008u) { return 13; }
	if (mem.call0(64LL) != 99ULL) { return 14; }

	/* WriteBytes + literal pool writeU64 bounds check */
	mem.writeU64(128LL, 0x1122334455667788ULL);
	if (mem.readU32(128LL) != 0x55667788u || mem.readU32(132LL) != 0x11223344u) { return 15; }
	bool oobCaught = false;
	try { mem.writeU32(mem.capacity(), 0u); } catch (string err) { oobCaught = true; }
	if (!oobCaught) { return 16; }

	mem.close();
	mem.close(); /* idempotent */
	if (mem.isOpen() || mem.capacity() != 0LL || mem.baseAddress() != 0ULL) { return 17; }

	/* Verify RAII __del__ cleanup when dropped without explicit close(). */
	{
		var autoMem = ExecutableMemory.allocate(4096LL);
		if (!autoMem.isOpen()) { return 18; }
	}
	return 0;
}
"""

EXEC_MEM_X86_64_SOURCE = r"""
import Library.Core.Bytes;
import Library.System.Memory.ExecutableMemory;

int main() {
	if (!ExecutableMemory.isSupported()) { return 1; }
	var mem = ExecutableMemory.allocate(4096LL);
	if (!mem.isOpen() || mem.baseAddress() == 0ULL) { return 2; }

	/* SysV x86-64 ABI: arg0=rdi, arg1=rsi, ret=rax.
	 *   offset 0:  lea rax, [rdi + rsi]; ret  -> 48 8D 04 37 C3
	 *   offset 16: mov eax, 7; ret            -> B8 07 00 00 00 C3
	 *   offset 32: mov eax, 99; ret           -> B8 63 00 00 00 C3
	 */
	var addFn = Bytes.fromHex("488d0437c3");
	var ret7 = Bytes.fromHex("b807000000c3");
	var ret99 = Bytes.fromHex("b863000000c3");
	if (addFn == null || ret7 == null || ret99 == null) { return 3; }

	mem.beginWrite();
	mem.writeBytes(0LL, addFn);
	mem.writeBytes(16LL, ret7);
	mem.writeBytes(32LL, ret99);
	mem.endWrite();

	if (mem.callWithU64(0LL, 40ULL, 2ULL) != 42ULL) { return 4; }
	if (mem.call0(16LL) != 7ULL) { return 5; }

	/* Hot-patch offset 16 to `jmp +14` (16 + 2 + 14 = 32): EB 0E 90 90 -> 0x90900EEB. */
	mem.patchU32(16LL, 0x90900EEBu);
	if (mem.call0(16LL) != 99ULL) { return 6; }

	mem.close();
	return 0;
}
"""


def _host_target_label() -> str:
    if sys.platform == "darwin":
        return "macos-aarch64" if os.uname().machine == "arm64" else "macos-x86_64"
    return "linux-x86_64"


def _transpile(source: Path, output_c: Path, target_label: str) -> tuple[subprocess.CompletedProcess, Path]:
    plan_path = output_c.with_suffix(".json")
    cmd = [
        sys.executable,
        "-m",
        "src.compiler.python.main",
        str(source),
        "--strict-imports",
        "--target",
        target_label,
        "--emit-link-plan",
        str(plan_path),
        "--no-cache",
        "-o",
        str(output_c),
    ]
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
    return res, plan_path


@pytest.mark.parametrize("sanitize", [False, True])
def test_executable_memory_jit_execution_and_hot_patch(sanitize: bool, tmp_path: Path) -> None:
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    arch = platform.machine().lower()
    if arch in ("arm64", "aarch64"):
        code = EXEC_MEM_ARM64_SOURCE
    elif arch in ("x86_64", "amd64"):
        code = EXEC_MEM_X86_64_SOURCE
    else:
        pytest.skip(f"unsupported host arch for native machine code fixture: {arch}")

    source = tmp_path / "ExecMemCheck.btrc"
    source.write_text(code, encoding="utf-8")
    out_c = tmp_path / "ExecMemCheck.c"
    res, plan_path = _transpile(source, out_c, _host_target_label())
    assert res.returncode == 0, res.stderr

    exe = tmp_path / ("ExecMemCheck_san" if sanitize else "ExecMemCheck")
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
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env=env)
    assert run.returncode == 0, f"exit={run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}"


def test_executable_memory_build_for_windows(tmp_path: Path) -> None:
    if not shutil.which("zig"):
        pytest.skip("zig unavailable for Windows build")
    source = tmp_path / "ExecMemWin.btrc"
    source.write_text(EXEC_MEM_X86_64_SOURCE, encoding="utf-8")
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    with TargetEnvironment(windows_row, TargetToolchain(windows_row), tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, tmp_path / "ExecMemWin.c", "windows-x86_64")
        assert res.returncode == 0, res.stderr
        output = tmp_path / "ExecMemWin.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=tmp_path / "ExecMemWin.c",
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file() and output.stat().st_size > 0
