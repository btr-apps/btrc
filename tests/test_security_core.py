"""Security regression tests for C structs, CPURun, MemoryRange, Parallel, and runtime safety.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest -v tests/test_security_core.py
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from manifests import manifest
from test_interop_safety import Interop

COUNT_WRAP_HEADER = """
#include <stddef.h>
#include <stdint.h>
typedef struct ScBuf { size_t size; const uint8_t *data; int32_t signedCount; const uint8_t *items; } ScBuf;
static inline uint64_t sc_check(const ScBuf *b) { return (uint64_t)b->size + (uint64_t)(b->signedCount > 0 ? b->signedCount : 0); }
"""

COUNT_WRAP_MANIFEST = """symbols = ["sc_check"]
[native.bindings.fields]
"ScBuf.data" = "bytes:size"
"ScBuf.items" = "count:signedCount"
[native.bindings.overrides]
sc_check = { status = "none" }
"""


class TestCoreSecurityHardening(Interop):
    def test_c_struct_count_wraparound_negative_and_alloc_overflow_rejected(self) -> None:
        self.prints(
            ["wrap_blocked", "neg_blocked", "alloc_blocked", "ok:4"],
            COUNT_WRAP_MANIFEST,
            COUNT_WRAP_HEADER,
            """void main() {
	ScBuf b = ScBuf();
	b.data = MemoryRange.allocate<u8>(4);
	b.items = MemoryRange.allocate<u8>(4);
	try {
		b.size = u64(0x8000000000000001);
		Console.print("wrap_allowed");
	} catch (PlatformError ignored) {
		Console.print("wrap_blocked");
	}
	try {
		b.signedCount = -1;
		Console.print("neg_allowed");
	} catch (PlatformError ignored) {
		Console.print("neg_blocked");
	}
	try {
		ScBuf huge = ScBuf(I64_MAX / 2);
		Console.print(huge.length);
	} catch (PlatformError ignored) {
		Console.print("alloc_blocked");
	}
	b.signedCount = 0;
	Console.print(f"ok:{sc_check(b)}");
}
""",
        )


class TestCoreRuntimeAndCPURunSecurity(unittest.TestCase):
    def test_cpurun_stage_uaf_overflow_and_parallel_range_overflow(self) -> None:
        with tempfile.TemporaryDirectory(prefix="btrc-sec-core-") as tmp:
            root = Path(tmp)
            pkg = root / "SecCore"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(manifest("SecCore", "Library.Core"))
            (pkg / "Main.btrc").write_text(
                r"""import Library.Core.Collections.Handle;
import Library.Core.Concurrency.{Atomic, Parallel};
import Library.Core.GPU.{CPUShader, GPUArguments};

@gpu(compute) public void writeOne(ReadWriteBuffer<u32> out) {
	if (GPU.globalId().x == 0) {
		out[0] = 42;
	}
}

class NoTextures implements ICPUTextures {
	public NoTextures() {}
	@send public u32x4 texel(i32 slot, CPUTexel kind, u32x3 at, u32 level) { return u32x4(0); }
	@send public f32x4 filtered(i32 slot, i32 sampler, f32x3 at, i32 layer, f32 level) { return f32x4(0.0); }
	@send public f32x4 sampled(i32 slot, i32 sampler, f32x3 at, i32 layer) { return f32x4(0.0); }
	@send public void store(i32 slot, u32x2 at, f32x4 color) {}
	@send public u32x3 size(i32 slot, u32 level) { return u32x3(0); }
}

void bindTemporary(CPURun run) {
	MemoryRange<u8> temp = MemoryRange.allocate<u8>(16);
	run.setMemory(0, temp);
}

void main() {
	// 1. Parallel.forRange overflow check.
	bool rangeOverflow = false;
	try {
		Parallel.forRange(I64_MIN, I64_MAX, (i64 i) => {});
	} catch (InvalidArgumentError ignored) {
		rangeOverflow = true;
	}
	Console.print(rangeOverflow ? "range_ok" : "range_bad");

	// 2. Empty string switch + empty subrange (no NULL UB).
	string empty = "";
	i64 sw = 0;
	switch (empty) {
		case "a": sw = 1;
		case "": sw = 2;
		default: sw = 3;
	}
	MemoryRange<u8> z = MemoryRange.allocate<u8>(0).subrange(0, 0);
	Console.print(sw == 2 && z.length == 0 ? "empty_ok" : "empty_bad");

	// 3. CPURun stage confusion, UAF retention, dispatch overflow, and setPixel bounds.
	CPUShader? maybe = GPUArguments.onCPU(GPU.call(writeOne, GPUArguments.buffer<ReadWriteBuffer<u32>, u8>(Handle<u8>(1))));
	if (maybe == null) {
		Console.print("no_cpu_shader");
		return;
	}
	CPUShader compute = maybe;
	CPURun run = CPURun(NoTextures());
	// Retain slot memory after bindTemporary returns (would UAF without keptMemory).
	bindTemporary(run);
	run.dispatch(compute, 1, 1, 1);
	Console.print("retain_ok");

	// Compute shader rejected by pixel() and vertices().
	bool stageBad = false;
	try {
		run.pixel(compute);
	} catch (InvalidArgumentError ignored) {
		stageBad = true;
	}
	bool vertBad = false;
	try {
		CPUVertices v = CPUVertices(MemoryRange.allocate<f32x4>(1), MemoryRange.allocate<f32x4>(16), MemoryRange.allocate<u32x4>(16));
		run.vertices(compute, v, 0, 1, 0);
	} catch (InvalidArgumentError ignored) {
		vertBad = true;
	}
	Console.print(stageBad && vertBad ? "stage_ok" : "stage_bad");

	// Dispatch group count overflow rejected.
	bool dispOverflow = false;
	try {
		run.dispatch(compute, I32_MAX, I32_MAX, 4);
	} catch (InvalidArgumentError ignored) {
		dispOverflow = true;
	}
	Console.print(dispOverflow ? "disp_ok" : "disp_bad");

	// Undersized CPUPixel rejected.
	bool pixSmall = false;
	try {
		run.setPixel(CPUPixel(MemoryRange.allocate<f32x4>(1), MemoryRange.allocate<f32x4>(1), MemoryRange.allocate<u32x4>(1), MemoryRange.allocate<f32x4>(1), MemoryRange.allocate<f32x4>(1), MemoryRange.allocate<f32x4>(1), MemoryRange.allocate<u32x4>(1)));
	} catch (InvalidArgumentError ignored) {
		pixSmall = true;
	}
	Console.print(pixSmall ? "pix_ok" : "pix_bad");
}
"""
            )
            res = build(pkg, root / "store", jobs=4)
            self.assertEqual(res.diagnostics, [], "\n".join(res.diagnostics))
            assert res.executable is not None
            ran = subprocess.run([res.executable], capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            self.assertEqual(ran.stdout.splitlines(), ["range_ok", "empty_ok", "retain_ok", "stage_ok", "disp_ok", "pix_ok"])


if __name__ == "__main__":
    unittest.main()
