"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_language import Case


def bitcode(bc):
    """Walks an LLVM 3.7 bitstream: the ids of its blocks, and each record's block, code and operands."""
    assert bc[:4] == b"BC\xc0\xde"
    at, widths, blocks, records, open_blocks, total = 32, [2], [], [], [], int.from_bytes(bc, "little")

    def bits(width):
        nonlocal at
        at += width
        return total >> (at - width) & ((1 << width) - 1)

    def vbr(width):
        value, shift, more = 0, 0, 1 << (width - 1)
        while (piece := bits(width)) & more:
            value |= (piece & (more - 1)) << shift
            shift += width - 1
        return value | piece << shift

    while at < len(bc) * 8:
        code = bits(widths[-1])
        if code == 1:
            blocks.append(vbr(8))
            widths.append(vbr(4))
            at = (at + 31) & ~31
            size = bits(32)
            open_blocks.append((blocks[-1], at + size * 32))
        elif code == 0:
            at = (at + 31) & ~31
            assert at == open_blocks.pop()[1], "block end mismatch"
            widths.pop()
            if len(widths) == 1:
                break
        else:
            assert code == 3, f"unexpected abbreviation {code}"
            record, count = vbr(6), vbr(6)
            records.append((open_blocks[-1][0], record, [vbr(6) for _ in range(count)]))
    assert not open_blocks and at == len(bc) * 8, "one module, and nothing after it"
    return blocks, records


class KnownBugs(Case):
    def dxil(self, source):
        workspace = self.workspace("Gallery")
        workspace.write("Program.btrc", source)
        result = workspace.build(target="dxil")
        self.assertEqual(result.diagnostics, [])
        [path] = result.outputs
        data = (workspace.package / path).read_bytes()
        _, records = bitcode(data[data.index(b"BC\xc0\xde"):])
        return records

    @unittest.expectedFailure  # Wine refuses the declaration of dx.op.barrier because its pointer type is missing.
    def test_dxil_has_a_pointer_type_for_each_function(self):
        records = self.dxil("@gpu(compute) public void together() { GPU.waitForWorkgroup(); }\n")
        functions = {args[0] for block, code, args in records if block == 8 and code == 8}
        pointers = {args[0] for block, code, args in records if block == 17 and code == 8 and args[1] == 0}
        self.assertLessEqual(functions, pointers)

    @unittest.expectedFailure  # Wine only accepts a numeric array as the type of an alloca.
    def test_dxil_allocates_numbers_in_arrays(self):
        records = self.dxil("@gpu(compute) public void number(WriteBuffer<u32> out) { u32 n = 7; out[0] = n; }\n")
        types = [(code, args) for block, code, args in records if block == 17 and code not in (1, 19)]
        for block, code, args in records:
            if block == 12 and code == 19:
                self.assertEqual(types[args[0]][0], 11)

    @unittest.expectedFailure  # E0103: expected IIterable<i32>, found Vector<T>
    def test_a_list_in_a_call_takes_the_type_of_its_items_from_an_interface(self):
        self.prints(["3"], "Console.print(sum([1, 2]));", before="""i32 sum(IIterable<i32> items) {
    i32 all = 0;
    for each in items { all += each; }
    return all;
}
""", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
