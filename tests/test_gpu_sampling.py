"""A sampler that a texture's format can't be filtered with is an error that names both, on a device that can't filter the format.

Apple's GPUs up to the M2 don't filter 32-bit floats, and Metal doesn't tell which texture a function samples with which sampler, so
btrc reads that from the source. On a device that filters them, the same program has nothing wrong.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_sampling
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_gpu_math import GpuCase
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, make_gpu_app

HELPER = """f32x4 read(Texture2D<f32> picture, Sampler how, f32x2 at) {
	return sampleLevel(picture, how, at, 0.0);
}

public f32x4 both(Texture2D<f32> one, Texture2D<f32> two, Sampler first, Sampler second, f32x2 at) {
	return read(one, first, at) + read(two, second, at);
}
"""

MAIN = """import Library.GPU.{CommandEncoder, Device, Format, NativeDevice, PipelineDesc, Settings, ShaderCalls, ShaderModule};
import Sampling.Helper;

/// Reads both textures through a function of another file, and the third one without a sampler.
@gpu(compute)
public void mixed(Texture2D<f32> left, Texture2D<f32> right, Texture2D<f32> table, Sampler smooth, Sampler exact, WriteBuffer<f32x4> to) {
	u32 me = GPU.globalId().x;
	f32x2 at = f32x2(f32(me) / 64.0, 0.5);
	to[me] = both(left, right, smooth, exact, at) + load(table, u32x2(me & 7, 0), 0);
}

class Rig {
	GPUDevice dev;
	GPUTexture floats;
	GPUTexture bytes;
	GPUSampler linear;
	GPUSampler nearest;
	GPUBuffer out;

	Rig(GPUDevice dev) {
		u32 usage = TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST;
		self.dev = dev;
		self.floats = dev.createTexture(8, 8, GPUFormat.RGBA32Float, usage);
		self.bytes = dev.createTexture(8, 8, GPUFormat.RGBA8Unorm, usage);
		self.linear = dev.createSampler(SamplerDesc());
		self.nearest = dev.createSampler(SamplerDesc(minFilter = GPUFilterMode.Nearest, magFilter = GPUFilterMode.Nearest, mipFilter = GPUFilterMode.Nearest));
		self.out = dev.createBuffer(64 * 16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC);
	}

	void close() {
		self.floats.close();
		self.bytes.close();
		self.linear.close();
		self.nearest.close();
		self.out.close();
	}
}

void told(string what, Function<void()> run) {
	try {
		run();
		Console.print(f"{what}: fine");
	} catch (InvalidArgumentError e) {
		Console.print(f"{what}: {e.message()}");
	}
}

void call(Rig rig, ShaderCalls shaders, GPUTexture left, GPUTexture right, GPUSampler smooth) {
	GPUCommandEncoder encoder = rig.dev.createCommandEncoder();
	encoder.beginComputePass();
	shaders.dispatch(encoder, GPU.call(mixed, left.argument(), right.argument(), rig.floats.argument(), smooth.argument(), rig.nearest.argument(), rig.out.argument()), 64);
	encoder.endComputePass();
	rig.dev.queue.submit(encoder.finish());
}

/// Runs the function `go` of `source`, whose texture 0 has 32-bit floats and whose sampler 0 is linear.
void own(Rig rig, string source) {
	GPUComputePipeline pipe = rig.dev.createComputePipeline(ShaderModule.fromMSL("go", GPUShaderStage.Compute, source)); try {
		GPUCommandEncoder encoder = rig.dev.createCommandEncoder();
		encoder.beginComputePass();
		encoder.setComputePipeline(pipe.id);
		encoder.bindTexture(0, rig.floats.id);
		encoder.bindTexture(1, rig.bytes.id);
		encoder.bindSampler(0, rig.linear.id);
		encoder.bindSampler(1, rig.nearest.id);
		encoder.bindBuffer(0, rig.out.id);
		encoder.dispatch(1);
		encoder.endComputePass();
		rig.dev.queue.submit(encoder.finish());
	} finally { pipe.close(); }
}

void main() {
	GPUDevice dev = openNativeDevice(); try {
	Rig rig = Rig(dev); try {
		Console.print(f"{dev.adapterInfo.name} filters 32-bit floats: {dev.formatSupport(GPUFormat.RGBA32Float).canFilter}");
		ShaderCalls shaders = ShaderCalls(dev);
		told("floats with a linear sampler", () => call(rig, shaders, rig.floats, rig.bytes, rig.linear));
		told("floats with a nearest sampler", () => call(rig, shaders, rig.bytes, rig.floats, rig.linear));
		told("only nearest samplers", () => call(rig, shaders, rig.floats, rig.floats, rig.nearest));
		OWN
	} finally { rig.close(); } } finally { dev.close(); }
}
"""

HEAD = """#include <metal_stdlib>
using namespace metal;
// a.sample(s, at) stands in a comment
/* and a.sample(s, at) in this one */
#define MANY(x) x.sample(s, float2(0.5f))
"""
ENTRY = "kernel void go(texture2d<float> a [[texture(0)]], texture2d<float, access::sample> b [[texture(1)]], sampler s [[sampler(0)]], sampler t [[sampler(1)]], device float4 *to [[buffer(0)]]) {\n"
LINEAR, FINE = "error", "fine"
OWN = {  # Metal source of an app's own, and whether it samples the floats with the linear sampler
    "in the function itself": ("", "to[0] = a.sample(s, float2(0.5f), level(0));", LINEAR),
    "each with its own": ("", "to[0] = a.sample(t, float2(0.5f), level(0)) + b.sample(s, float2(0.5f), level(0));", FINE),
    "through two functions": (
        "static float4 inner(sampler how, const texture2d<float> from);\n"
        "static float4 inner(sampler how, const texture2d<float> from) { return from.sample(how, float2(0.5f), level(0)); }\n"
        "static float4 outer(float2x2 m, texture2d<float> one, sampler how) { return inner(how, one) + m[0][0]; }\n",
        "to[0] = outer(float2x2(1.0f), a, s) + outer(float2x2(2.0f), b, t);", LINEAR),
    "through functions, each with its own": (
        "struct Two { float x, y; };\n"
        "static float4 inner(sampler how, texture2d<float> from) { if (from.get_width() > 1) { return from.sample(how, float2(0.5f), level(0)); } return 0; }\n",
        "Two two = { 1.0f, 2.0f }; to[0] = inner(t, a) + inner(s, b) + two.x;", FINE),
    "a function that isn't called": ("static float4 unused(texture2d<float> a, sampler s) { return a.sample(s, float2(0.5f), level(0)); }\n",
                                     "to[0] = a.read(uint2(0)) + b.sample(s, float2(0.5f), level(0)) + unused(b, t);", FINE),
}
ERROR = "this device can't filter rgba32float, the format of the shader's texture 0: give sampler {} the filters GPUFilterMode.Nearest"


class Sampling(GpuCase):
    maxDiff = None

    def run_program(self, tmp: Path, helper: str, main: str) -> tuple[bool, list[str]]:
        """Whether the device filters 32-bit floats, and what the program found. A second run builds only what changed."""
        app = tmp / "Sampling" if (tmp / "Sampling").exists() else make_gpu_app(tmp, "Sampling", main)
        (app / "Helper.btrc").write_text(helper)
        with cross_target_sdkroot("macos" if sys.platform == "darwin" else "linux", tmp):
            made = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        env = {**os.environ, "BTRC_GUI_BACKGROUND": "1"}
        if (loader := find_vulkan_loader()) is not None:
            env["LD_LIBRARY_PATH"] = str(loader)
        ran = subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=300, env=env)
        if "found no GPU" in ran.stderr:
            self.skipTest(ran.stderr.strip())
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *lines = (re.sub(r" \(command \d+, \w+\)$", "", line) for line in ran.stdout.splitlines())
        print(device, file=sys.stderr)
        return device.endswith("true"), lines

    def test_a_format_that_is_not_filtered(self) -> None:
        """And a change of a helper in another file reaches the function that calls it, in a build that has the rest already."""
        own = [f"told({json.dumps(name)}, () => own(rig, {json.dumps(HEAD + functions + ENTRY + body + chr(10) + '}' + chr(10))}));"
               for name, (functions, body, _) in OWN.items()] if sys.platform == "darwin" else []
        swapped = HELPER.replace("read(one, first, at) + read(two, second, at)", "read(one, second, at) + read(two, first, at)")
        self.assertNotEqual(swapped, HELPER)
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            main = MAIN.replace("OWN", "\n\t\t".join(own))
            filters, first = self.run_program(tmp, HELPER, main)
            _, second = self.run_program(tmp, swapped, main)
        by_parameter = lambda texture: "fine" if filters else ERROR.replace("texture 0", f"texture {texture}").format(3)
        expected = [f"{name}: {'fine' if filters or found == FINE else ERROR.format(0)}" for name, (*_, found) in OWN.items()] if own else []
        self.assertEqual(first, [f"floats with a linear sampler: {by_parameter(0)}", "floats with a nearest sampler: fine", "only nearest samplers: fine", *expected])
        self.assertEqual(second[:3], ["floats with a linear sampler: fine", f"floats with a nearest sampler: {by_parameter(1)}", "only nearest samplers: fine"])


if __name__ == "__main__":
    unittest.main()
