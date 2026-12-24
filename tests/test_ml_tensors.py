"""What `Library.ML.Tensor` and `Library.ML.Quantization` compute, against the rules of the formats and of numpy.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_ml_tensors
"""

from __future__ import annotations

import unittest

from test_stdlib_scripting_structs import _SharedStoreTestCase

DEPS = ["Library.Core", "Library.ML"]

HEADER = """
import Library.ML.{DTypeTables, Quantization, Tensor};
"""


class Tensors(_SharedStoreTestCase):
    def program(self, body: str) -> list[str]:
        return self._run(DEPS, HEADER + body)

    def test_the_layout_of_the_largest_tensors_of_published_models(self):
        """The embedding of Gemma 3 27B has 262,208 rows of 5,376 numbers, more than 2^30."""
        lines = self.program("""
void main() {
	var (count, strides) = Tensor.checkedLayout([262208, 5376]);
	Console.print(f"{count} {strides[0]}");
	var (most, _) = Tensor.checkedLayout([TENSOR_MAX_ELEMENTS / 4096, 4096]);
	Console.print(most == TENSOR_MAX_ELEMENTS);
	try {
		Tensor.checkedLayout([TENSOR_MAX_ELEMENTS / 4096 + 1, 4096]);
	} catch (OutOfMemory e) {
		Console.print("too large");
	}
}
""")
        self.assertEqual(lines, ["1409630208 5376", "true", "too large"])


if __name__ == "__main__":
    unittest.main()
