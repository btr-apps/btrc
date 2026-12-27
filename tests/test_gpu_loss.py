"""A GPU that is lost: every call that asks it for something ends with a GPUDeviceLostError, and closing it works.

A CUDA kernel writes to an address that isn't there, which breaks its device, and CUDA gives that program no other. Windows takes a Direct3D 12 device away when a
program asks it to: that needs Windows itself, or BTRC_WINDOWS_LIVE and the `wine` of a Windows guest first on PATH.
tests/test_stdlib_gpu_failing_driver_xplat.py has the driver's answer for a lost device on Vulkan and Direct3D 12, at each call
of the driver in turn. Nothing here takes a real device of Vulkan or Metal away.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_gpu_loss
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_expected import no_gpu
from real_headers import REAL_WINDOWS
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_cuda_driver, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, build, find_vulkan_loader, gpu_app_store, make_gpu_app

KERNEL = """.version 7.0
.target sm_60
.address_size 64
.visible .entry astray() {
\t.reg .b64 %at;
\tmov.b64 %at, 8;
\tst.global.u32 [%at], 1;
\tret;
}
"""

HEAD = """import Library.Core.MemoryRange;
import Library.GPU.{BACKENDCommandEncoder, Device, DeviceLoss, NativeDevice, PipelineDesc, Settings, ShaderModule};

void told(string what, Function<void()> run) {
	try {
		run();
		Console.print(f"{what}: no error");
	} catch (GPUDeviceLostError e) {
		Console.print(f"{what}: lost, {e.code}");
	} catch (IError e) {
		Console.print(f"{what}: {e.message()}");
	}
}

/// Copies a number through the device, to see that it works.
u8 through(GPUDevice dev) {
	GPUBuffer a = dev.createBuffer(4, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
	GPUBuffer b = dev.createBuffer(4, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
		Vector<u8> seven = [7, 0, 0, 0];
		a.writeBytes(0, seven.memoryRange());
		GPUCommandEncoder enc = dev.createCommandEncoder();
		enc.copyBufferToBuffer(a.id, 0, b.id, 0, 4);
		dev.queue.submit(enc.finish());
		return b.readBytes(0, 4)[0];
	} finally { b.close(); } } finally { a.close(); }
}

void again(@closes GPUDevice dev) {
	try {
		Console.print(f"{through(dev)} through the new device");
	} finally { dev.close(); }
}

/// What each call says once the device is gone. The first one has to notice it by itself.
void eachCall(GPUDevice dev, GPUBuffer kept, GPUCommandBuffer commands) {
	told("wait", () => dev.queue.waitIdle());
	told("poll", () => { dev.queue.poll(); });
	told("submit", () => { dev.queue.submit(commands); });
	told("make a buffer", () => dev.createBuffer(4, BUFFER_USAGE_COPY_SRC).close());
	told("write", () => kept.writeBytes(0, MemoryRange.allocate<u8>(4)));
	told("read", () => { kept.readBytes(0, 4); });
}
LOSE
void main() {
	GPUDevice? first = null;
	try {
		first = OPEN;
	} catch (StateError e) {
		Console.print(f"no device: {e.message()}");
		return;
	}
	try {
		Console.print(f"{through(first)} through {first.adapterInfo.name}");
		lose(first);
	} finally { first.close(); }
	Console.print("closed");
	told("a new device", () => again(OPEN));
	told("the software device", () => again(GPUDevice.createSoftware()));
	OTHER
}
"""

CUDA_LOSE = """
/// A kernel writes to an address that isn't there.
void lose(GPUDevice dev) {
	GPUBuffer kept = dev.createBuffer(4, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
	ShaderModule astray = ShaderModule.fromEmbedded(ShaderFormat.CUDA, ShaderReflection("astray", GPUShaderStage.Compute), KERNEL.toBytes());
	GPUComputePipeline pipe = dev.createComputePipeline(astray); try {
		GPUCommandEncoder enc = dev.createCommandEncoder();
		enc.beginComputePass();
		enc.setComputePipeline(pipe.id);
		enc.dispatch(1);
		enc.endComputePass();
		GPUCommandBuffer commands = enc.finish();
		told("its own submission", () => { dev.queue.submit(commands); });
		eachCall(dev, kept, commands);
	} finally { pipe.close(); } } finally { kept.close(); }
}
"""

WINDOWS_LOSE = """import LostOnWindows.DebugLayer;

void lose(GPUDevice dev) {
	GPUBuffer kept = dev.createBuffer(4, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
	GPUBuffer copied = dev.createBuffer(4, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
	GPUTexture picture = dev.createTexture(8, 8, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST); try {
	IGPUSwapchain chain = dev.createSwapchain(SwapchainDesc(16, 16)); try {
		GPUCommandEncoder enc = dev.createCommandEncoder();
		enc.copyBufferToBuffer(kept.id, 0, copied.id, 0, 4);
		GPUCommandBuffer commands = enc.finish();
		removeDevice();
		told("resize", () => chain.resize(32, 32));
		eachCall(dev, kept, commands);
		told("make a sampler", () => dev.createSampler(SamplerDesc()).close());
		told("read a texture", () => { picture.readMipBytes(); });
		told("acquire", () => { chain.acquireNextDrawable(0); });
	} finally { chain.close(); } } finally { picture.close(); } } finally { copied.close(); } } finally { kept.close(); }
}
"""

WORKS = ("7 through the new device", "the software device: no error")
CALLS = ("wait", "poll", "submit", "make a buffer", "write", "read")


def program(lose: str, opened: str, backend: str = "", other: str = "") -> str:
    # The imports of a part go to the top.
    lines = lose.splitlines(keepends=True)
    imports = "".join(line for line in lines if line.startswith("import "))
    rest = "".join(line for line in lines if not line.startswith("import "))
    return imports + HEAD.replace("BACKEND", backend).replace("LOSE", rest).replace("OPEN", opened).replace("OTHER", other)


@unittest.skipUnless(sys.platform.startswith("linux"), "needs CUDA")
class LostDevice(unittest.TestCase):
    def test_every_call_says_that_the_device_is_lost(self) -> None:
        driver = find_cuda_driver()
        if driver is None or find_vulkan_loader() is None:
            no_gpu("cuda", "found no CUDA driver, or no Vulkan loader")
        source = program(CUDA_LOSE.replace("KERNEL.", f"{json.dumps(KERNEL)}."), "GPUDevice.create(CUDABackend.open())", "Backend, CUDABackend, ",
                         'told("Vulkan", () => again(createForBackend(GPUBackendKind.Vulkan)));')
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            made = build.build(make_gpu_app(tmp, "Lost", source), gpu_app_store(), jobs=4, language=LANGUAGE)
            self.assertEqual(made.diagnostics, [])
            ran = subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=120,
                                 env={**os.environ, "LD_LIBRARY_PATH": f"{driver}:{find_vulkan_loader()}"})
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        first, *lines = ran.stdout.splitlines()
        if first.startswith("no device"):
            no_gpu("cuda", first)
        print(first, file=sys.stderr)
        self.assertTrue(first.startswith("7 through "), first)
        self.assertIn(lines[0], ("its own submission: no error", "its own submission: lost, 700"))
        self.assertEqual(lines[1:], [*(f"{call}: lost, 700" for call in CALLS), "closed", "a new device: cuCtxCreate: an error of the library (code 700)",
                                     *WORKS, "7 through the new device", "Vulkan: no error"])


@unittest.skipUnless(REAL_WINDOWS, "needs Windows: Wine's RemoveDevice does nothing")
class RemovedDevice(unittest.TestCase):
    def test_windows_takes_the_device_away(self) -> None:
        source = program(WINDOWS_LOSE, "openNativeDevice()").replace("Device, DeviceLoss", "Backend, Device, DeviceLoss, Format")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            ran = run_windows_program(build_d3d12_program(tmp, "LostOnWindows", source), tmp)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        first, *lines = ran.stdout.splitlines()
        print(first, file=sys.stderr)
        self.assertTrue(first.startswith("7 through "), first)
        removed = 0x887A0005 - (1 << 32)
        calls = ("resize", *CALLS, "make a sampler", "read a texture", "acquire")
        self.assertEqual(lines, [*(f"{call}: lost, {removed}" for call in calls), "closed", "7 through the new device", "a new device: no error", *WORKS])


if __name__ == "__main__":
    unittest.main()
