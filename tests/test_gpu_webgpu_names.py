"""`Library.GPU.WebGpuNames` has the names of WebGPU.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_webgpu_names.py
"""

from __future__ import annotations

import re
import unittest

from test_gpu_codes import find_webgpu_header
from test_stdlib_gpu import GPU_STDLIB, _run_gpu_prog

# The enum of each function in webgpu.h.
IN_THE_HEADER = {
    "webgpuBlendFactor": "WGPUBlendFactor", "webgpuBlendOp": "WGPUBlendOperation",
    "webgpuCompareOp": "WGPUCompareFunction", "webgpuCullMode": "WGPUCullMode", "webgpuTopology": "WGPUPrimitiveTopology",
    "webgpuLoadOp": "WGPULoadOp", "webgpuStoreOp": "WGPUStoreOp", "webgpuFilterMode": "WGPUFilterMode",
    "webgpuAddressMode": "WGPUAddressMode", "webgpuShaderStage": "WGPUShaderStage",
}


class WebGpuNameTests(unittest.TestCase):
    def test_names(self):
        printed = _run_gpu_prog("""import Library.GPU.{PipelineState, WebGpuNames};

void main() {
	Console.print(webgpuBlendFactor(GpuBlendFactor.OneMinusSrcAlpha) == "one-minus-src-alpha");
	Console.print(webgpuBlendOp(GpuBlendOp.ReverseSubtract) == "reverse-subtract");
	Console.print(webgpuCompareOp(GpuCompareOp.GreaterEqual) == "greater-equal");
	Console.print(webgpuCullMode(GpuCullMode.Front) == "front");
	Console.print(webgpuTopology(GpuTopology.TriangleStrip) == "triangle-strip");
	Console.print(webgpuLoadOp(GpuLoadOp.Load) == "load");
	Console.print(webgpuStoreOp(GpuStoreOp.DontCare) == "discard");
	Console.print(webgpuFilterMode(GpuFilterMode.Nearest) == "nearest");
	Console.print(webgpuAddressMode(GpuAddressMode.ClampToEdge) == "clamp-to-edge");
	Console.print(webgpuShaderStage(GpuShaderStage.Pixel) == "fragment");
	Console.print(webgpuResourceState(GpuResourceState.ShaderRead) == "shader-read");
}
""")
        self.assertEqual(printed, ["true"] * 11)

    def test_the_names_are_the_ones_in_the_header(self):
        header = find_webgpu_header()
        if header is None:
            self.skipTest("found no webgpu.h in the Nix store")
        source = (GPU_STDLIB / "WebGpuNames.btrc").read_text()
        for function, enum in IN_THE_HEADER.items():
            body = re.search(rf"public string {function}\(.*?\n\}}", source, re.S)[0]
            names = re.findall(r'return "([^"]*)";', body)
            self.assertGreater(len(names), 1, function)
            self.assertEqual(names.count(""), 1 if function == "webgpuAddressMode" else 0)
            # The header writes OneMinusSrcAlpha for "one-minus-src-alpha".
            there = {name.lower() for name in re.findall(rf"\b{enum}_(\w+) =", header)}
            for name in filter(None, names):
                with self.subTest(function=function, name=name):
                    self.assertIn(name.replace("-", ""), there)


if __name__ == "__main__":
    unittest.main()
