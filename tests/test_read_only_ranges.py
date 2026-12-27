"""`const MemoryRange<T>`: a range that its holder reads and doesn't write, and `@writes` on the methods that write.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_read_only_ranges
"""

import unittest

from test_language import Case

RANGE = "MemoryRange<f32> a = MemoryRange.allocate<f32>(4);", "a.fill(2.0);", "const MemoryRange<f32> b = a;"


class ReadOnlyRanges(Case):
    def test_an_interface_keeps_a_borrowed_result_read_only(self):
        self.prints(["2"], *RANGE, "IIterable<f32> items = b;", "Console.print(items.get(0));",
                    before="", corpus="Gallery")
        source = """interface ISource<T> { T first(); }
interface IRows extends ISource<MemoryRange<u8>> { }
struct Rows implements IRows {
    public Vector<u8> bytes;
    @writes public void clear() { self.bytes[0] = 0; }
    public MemoryRange<u8> first() { return self.bytes.memoryRange(); }
}
"""
        for target in ("ISource<MemoryRange<u8>>", "IRows"):
            with self.subTest(target):
                before = source + f"""void write(const Rows rows) {{
    {target} items = rows;
    items.first().fill(1);
}}
"""
                result = self.program(('Console.print("1");',), before, "Gallery", {}).build()
                self.assertEqual(len(result.diagnostics), 1, result.diagnostics)
                self.assertIn(f"error E0103: expected {target}, found const Rows", result.diagnostics[0])


if __name__ == "__main__":
    unittest.main()
