"""Tests for `Library.ML`, with its kernels for a GPU."""

import unittest
from pathlib import Path

from manifests import manifest
from ptx_text import verify_ptx_files
from test_gpu import verify_dxil_files, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase


ROOT = Path(__file__).resolve().parents[1]


class KernelsForGPUs(GpuCase):
    """The package's own tests run the kernels and compare their numbers. Here every target's compiler or validator reads them."""

    def test_every_target_accepts_the_kernels(self):
        names = {"mlMatMul", "mlReLUCompute", "mlSaxpyCompute"}
        package = self.package("Shaders", {"Kernels.btrc": (ROOT / "stdlib" / "ML" / "Kernels.btrc").read_text()})
        (package / "btrc.toml").write_text(manifest("Shaders", "Library.Core", "Library.ML"))
        for target in ("metal", "wgsl", "spirv", "ptx", "dxil"):
            with self.subTest(target=target):
                paths = [Path(each) for each in self.built(package, target).outputs]
                if target == "dxil":
                    self.assertEqual(set(verify_dxil_files(paths)), names)
                elif target == "ptx":
                    self.assertEqual(set(verify_ptx_files(paths)), names)
                else:
                    [path] = paths
                    self.validate(target, str(path))
                    if target == "metal":
                        verify_metal_live(str(path), tuple(f"Shaders_qKernels_q{name}" for name in names))
                    elif target == "spirv":
                        found = {name.rpartition("_q")[2] for _, name in verify_spirv(path.read_bytes())["entries"]}
                        self.assertEqual(found, names)
                    else:
                        entries = path.read_text().count("@compute @workgroup_size(64, 1, 1)")
                        self.assertEqual(entries, len(names))


if __name__ == "__main__":
    unittest.main()
