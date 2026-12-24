"""Shader math that means the same on every target: see spec/language/gpu.btrd."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from test_gpu import build, find_oracle, in_sandbox, verify_spirv

PRODUCT = """
@gpu(compute)
public void product(ReadBuffer<f32> a, ReadBuffer<f32> b, WriteBuffer<f32> output) {
	u32 i = Gpu.globalId().x;
	output[i] = a[i] * b[i];
}
"""


class GpuMath(unittest.TestCase):
    def compiled(self, source: str, target: str) -> str:
        """The path of the file that one module of kernels becomes."""
        folder = tempfile.TemporaryDirectory(prefix="btrc-gpu-math-")
        self.addCleanup(folder.cleanup)
        package = Path(folder.name) / "Shaders"
        package.mkdir()
        (package / "package.btrd").write_text("package Shaders;\n")
        (package / "Kernels.btrc").write_text(source)
        result = build(package, Path(folder.name) / "store", target=target)
        self.assertEqual(result.diagnostics, [])
        return result.outputs[0]

    def test_spirv_marks_a_product_no_contraction(self):
        """Without the mark a driver may fuse `a * b + c`, which then has other bits than on the CPU."""
        path = self.compiled(PRODUCT, "spirv")
        ops = verify_spirv(Path(path).read_bytes())["ops"]
        products = [operands[1] for op, operands in ops if op == 133]
        self.assertEqual(len(products), 1)
        self.assertEqual([operands[0] for op, operands in ops if op == 71 and operands[1] == 42], products)
        validator = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        if validator and not in_sandbox():
            checked = subprocess.run([validator, "--target-env", "vulkan1.2", path], capture_output=True, text=True, timeout=60)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)


if __name__ == "__main__":
    unittest.main()
