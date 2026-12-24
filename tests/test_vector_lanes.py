"""Vectors of four 32-bit lanes are the C compiler's own vectors, so an operator on one is one instruction.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_vector_lanes
"""

import re
import unittest

from test_language import Case


class Lanes(Case):
    def test_whole_numbers_wrap_in_each_lane(self):
        """The largest i32 plus one is the lowest one, as it is for one number."""
        workspace = self.prints(
            ["-2147483648", "8", "-2147483648", "2147483647", "-6", "9", "-2147483648", "-7", "4294967295", "0", "true",
             "false", "7"],
            "i32x4 a = i32x4(2147483647, 5, -2147483648, 7);", "i32x4 b = i32x4(1, 3, 1, 2);",
            "i32x4 sum = a + b;", "Console.print(sum.x);", "Console.print(sum.y);",
            "i32x4 low = a - i32x4(-1, 0, 1, 0);", "Console.print(low.x);", "Console.print(low.z);",
            "i32x4 product = a * i32x4(3, -1, 2, 1) - 1;", "Console.print(product.y);",
            "i32x4 changed = b * 3;", "Console.print(changed.y);",
            "i32x4 negated = -a;", "Console.print(negated.z);", "Console.print(negated.w);",
            "u32x4 none = u32x4(0, 1, 2, 3) - 1;", "Console.print(none.x);", "Console.print(none.y);",
            "Console.print(a + b == b + a);", "Console.print(a == b);",
            "changed.z = 7;", "Console.print(changed.z);", before="", corpus="Gallery")
        self.vectors(workspace, "int32_t", "uint32_t")

    def test_floats_and_matrices(self):
        workspace = self.prints(
            ["5.5", "-2", "0.5", "-4", "inf", "30", "110", "90", "266", "10", "true"],
            "f32x4 a = f32x4(1, 2, 3, 4);", "f32x4 b = f32x4(4.5, 4, 6, 0);",
            "Console.print((a + b).x);", "Console.print((a - b).y);", "Console.print((a / b).z);",
            "Console.print((-a).w);", "Console.print((a / b).w);",
            "f32x4x4 m = f32x4x4(f32x4(1, 5, 9, 13), f32x4(2, 6, 10, 14), f32x4(3, 7, 11, 15), f32x4(4, 8, 12, 16));",
            "f32x4 v = m * a;", "Console.print(v.x);", "Console.print(v.z);",
            "f32x4x4 n = m * m;", "f32x4 w = n * f32x4(1, 0, 0, 0);", "Console.print(w.x);",
            "Console.print((n * f32x4(0, 0, 0, 1)).y - 14);",
            "MemoryRange<f32x4> kept = MemoryRange.allocate<f32x4>(3);", "kept[1] = a * 2;",
            "f32 sum = 0;", "for each in kept { sum += each.x + each.w; }", "Console.print(sum);",
            "Console.print(kept[1] == a + a);", before="", corpus="Gallery")
        self.vectors(workspace, "float", "float")

    def vectors(self, workspace, lane: str, math: str) -> None:
        """Whether the C of an addition is one operator on two vectors."""
        text = workspace.c("Gallery.Program")
        self.assertRegex(text, rf"typedef {lane} \w+ __attribute__\(\(vector_size\(4 \* sizeof\({lane}\)\)\)\);")
        self.assertRegex(text, rf"typedef {math} \w+ __attribute__\(\(vector_size\(4 \* sizeof\({math}\)\)\)\);")
        self.assertRegex(text, re.compile(r" btrc__add4__\w+\([^)]*\) \{\n\treturn .*a__\.lane \+ .*b__\.lane\) \};\n\}"))


if __name__ == "__main__":
    unittest.main()
