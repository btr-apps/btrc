"""Security regression tests for C structs, CPURun, MemoryRange, Parallel, and runtime safety.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest -v tests/test_security_core.py
"""

from __future__ import annotations

import unittest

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


if __name__ == "__main__":
    unittest.main()
