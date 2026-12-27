"""Tests for `@closes` linear resource obligation tracking (`E0141`, `E0122`)."""

from __future__ import annotations

import unittest

from test_language import Case


FENCE = """
class GPUFence {
    public i64 id;
    public GPUFence(i64 id) { self.id = id; }
    @noThrow public i64 tag() { return self.id; }
    @closes @noThrow public void wait(i64 ms) { i64 x = ms; }
    @closes @noThrow public void close() {}
    @closes @noThrow public void finish() { self.close(); }
}

@noThrow GPUFence openFence(i64 id) { return GPUFence(id); }
@noThrow GPUFence? maybeFence(bool ok, i64 id) { return ok ? GPUFence(id) : null; }
void mayFail(bool fail) { if (fail) { throw Error("boom"); } }
@noThrow void safeStep(GPUFence f) { i64 t = f.tag(); }
"""


class ClosesCase(Case):
    def reports_code(self, code, *lines, before="", contains="", corpus="Gallery", **modules):
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertTrue(any(f"error {code}:" in d for d in result.diagnostics),
                        f"expected {code}, got {result.diagnostics}")
        if contains:
            self.assertTrue(any(contains in d for d in result.diagnostics),
                            f"expected {contains!r} in {result.diagnostics}")


class ClosesObligations(ClosesCase):
    def test_a_list_can_not_drop_an_object_that_has_to_be_closed(self):
        # Only the check of `Vector.clear` for a type with @closes finds it, and the error is where the program calls it.
        empty = "void empty(Vector<GPUFence> all) {\n\tall.clear();\n}\n"
        self.reports_code("E0141", "Vector<GPUFence> all = [];", "empty(all);", before=FENCE + empty,
                          contains="error E0141: 'Vector.clear' can't be used with 'GPUFence': 'ended' must be closed")


if __name__ == "__main__":
    unittest.main()
