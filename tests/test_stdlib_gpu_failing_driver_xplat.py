"""What the Vulkan and Direct3D 12 backends do when a call into the driver fails, once for every call that an operation
makes.

From the repository root, on Linux:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_failing_driver_xplat.py

`gpu_failing_driver.py` tells how. Vulkan runs on lavapipe, and Direct3D 12 through Wine.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gpu_failing_driver import NO_BYTES_C, Changed, changed_files, failing_source, library_for_tests, rebuild, run_tool, runs_of
from test_stdlib_gpu_faults import find_lavapipe
from test_stdlib_gpu_rules import D3D12_MAIN, VULKAN_MAIN, compile_hlsl, find_glslang
from test_stdlib_gpu_vk_d3d12 import HLSL_CONVENTION, HLSL_TOML, find_wine, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, find_zig_bin, make_gpu_app

# Vulkan. A lost device gives -4, and anything else that goes wrong is a lack of memory. A failing present still waits
# for the frame's semaphore, as the real one does.
VULKAN_FAILURES = [
    "vkCreateInstance", "vkEnumeratePhysicalDevices", "vkEnumerateDeviceExtensionProperties", "vkCreateDevice", "vkQueueSubmit", "vkDeviceWaitIdle",
    "vkAllocateMemory", "vkMapMemory", "vkCreateBuffer", "vkBindBufferMemory", "vkCreateImage", "vkBindImageMemory", "vkCreateImageView", "vkCreateSampler",
    "vkCreateShaderModule", "vkCreateDescriptorSetLayout", "vkCreatePipelineLayout", "vkCreateDescriptorPool", "vkAllocateDescriptorSets",
    "vkCreateGraphicsPipelines", "vkCreateComputePipelines", "vkCreateCommandPool", "vkResetCommandPool", "vkAllocateCommandBuffers",
    "vkBeginCommandBuffer", "vkEndCommandBuffer", "vkCreateFence", "vkGetFenceStatus", "vkResetFences", "vkWaitForFences", "vkCreateQueryPool",
    "vkGetQueryPoolResults", "vkCreateSemaphore", "vkGetPhysicalDeviceSurfaceSupportKHR", "vkGetPhysicalDeviceSurfaceCapabilitiesKHR",
    "vkGetPhysicalDeviceSurfaceFormatsKHR", "vkGetPhysicalDeviceSurfacePresentModesKHR", "vkCreateSwapchainKHR", "vkGetSwapchainImagesKHR",
    "vkAcquireNextImageKHR", "vkQueuePresentKHR",
]
VULKAN_ENDS = [
    "vkDestroyInstance", "vkDestroyDevice", "vkFreeMemory", "vkDestroyBuffer", "vkDestroyImage", "vkDestroyImageView", "vkDestroySampler", "vkDestroyShaderModule",
    "vkDestroyDescriptorSetLayout", "vkDestroyPipelineLayout", "vkDestroyDescriptorPool", "vkDestroyPipeline", "vkDestroyCommandPool", "vkDestroyFence",
    "vkDestroyQueryPool", "vkDestroySemaphore", "vkDestroySwapchainKHR",
]
VULKAN_STAGE = """
/// A stage with a surface, which needs no window here.
class VulkanStage implements IStage {
	VulkanGpuBackend vulkan;
	GpuDevice dev;

	VulkanStage() {
		VulkanGpuBackend backend = VulkanGpuBackend.create();
		self.vulkan = backend;
		self.dev = GpuDevice.create(backend, GpuAdapterInfo(backend.deviceName, backend.vendorName, GpuBackendKind.Vulkan, true, true, GpuLimits()));
	}

	public GpuDevice device() {
		return self.dev;
	}

	public void withChain(Function<void(IGpuSwapchain)> use) {
		VkSurfaceKHR surface = createHeadlessSurface(self.vulkan); try {
		IGpuSwapchain chain = self.vulkan.createSurfaceSwapchain(SwapchainDesc(N, N, 60.0), surface); try {
			use(chain);
		} finally { chain.close(); } } finally { destroySurface(self.vulkan, surface); }
	}
}
"""


def vulkan_changes() -> Changed:
    lines = {}
    for number, name in enumerate(VULKAN_FAILURES):
        lines[f"raw_{name}"] = f"if (gpu_test_fails({number})) {{ return gpu_test_is_lost() ? -4 : -2; }}"
        if name.startswith("vkCreate") or name == "vkAllocateMemory":
            lines[f"raw_{name}"] += " gpu_test_live(1);"
    # Nothing runs on a device that's gone, so the real one gets its work done first.
    for name in ("vkDeviceWaitIdle", "vkWaitForFences", "vkGetFenceStatus"):
        lines[f"raw_{name}"] = f"if (gpu_test_fails({VULKAN_FAILURES.index(name)})) {{ if (gpu_test_is_lost()) {{ vkDeviceWaitIdle((VkDevice)device); return -4; }} return -2; }}"
    present = VULKAN_FAILURES.index("vkQueuePresentKHR")
    lines["raw_vkQueuePresentKHR"] = f"if (gpu_test_fails({present})) {{ vkQueuePresentKHR((VkQueue)queue, (const VkPresentInfoKHR *)pPresentInfo); return -1000000000; }}"
    for name in VULKAN_ENDS:
        lines[f"raw_{name}"] = "if (LAST_BUT_ONE != NULL) { gpu_test_live(-1); }"
    return Changed("Library.GPU.RawVulkan", lines)


@unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with lavapipe")
class VulkanFailureTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        loader, driver, glslang = find_vulkan_loader(), find_lavapipe(), find_glslang()
        if loader is None or driver is None or glslang is None:
            raise unittest.SkipTest("found no Vulkan loader, no lavapipe or no glslang")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            compile_hlsl(glslang, tmp)
            source = "import Library.GPU.VulkanBackend;\nimport Library.GPU.VulkanHeadless;\nimport Library.GPU.RawVulkan;\nimport Library.System.Env;\nimport Library.System.File;\n" + failing_source(VULKAN_MAIN, "VulkanStage()", "FAIL_ONE, LOSE", VULKAN_STAGE)
            with library_for_tests(tmp):
                app = make_gpu_app(tmp, "FailingVulkan", source)
            with cross_target_sdkroot("linux", tmp) as inc, mock.patch.dict(os.environ, {"C_INCLUDE_PATH": str(inc), "LIBRARY_PATH": str(loader)}):
                built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
                if built.diagnostics:
                    raise AssertionError("\n".join(map(str, built.diagnostics)))
                own = Changed("FailingVulkan.Main", {"driver": "return gpu_test_driver(what, number);"})
                cc = [build.executable_on_path("cc") or "cc", "-D_GNU_SOURCE"]
                program = rebuild(app, NO_BYTES_C, [vulkan_changes(), own], cc, ["-lm", "-lpthread", "-lvulkan"])
            env = {**os.environ, "RULES_SPIRV": str(tmp), "VK_DRIVER_FILES": driver, "LD_LIBRARY_PATH": str(loader), **vulkan_layer(tmp)}
            cls.output, _ = run_tool([str(program)], timeout=600, env=env)
            log = tmp / "layer.txt"
            cls.said = log.read_text() if log.exists() else ""
        cls.runs = runs_of(cls.output, VULKAN_FAILURES)

    def test_every_failing_call_is_an_error(self):
        # Memory can come from another heap, and closing can't fail, which waits for the work and asks if it's done.
        quiet = {run.function for run in self.runs if not run.error and not run.later and run.function != "none"}
        self.assertEqual(sorted(quiet - {"vkAllocateMemory", "vkDeviceWaitIdle", "vkGetFenceStatus"}), [])

    def test_the_next_frames_are_right_and_nothing_leaks(self):
        self.assertEqual([run for run in self.runs if run.wrong], [])

    # Today: InvalidArgumentError, "the device finished everything up to ticket 0, and not 1". The swapchain asks the driver
    # itself, and `FrameRing.requireCompleted` compares that with what the queue last knew.
    @unittest.expectedFailure
    def test_a_frame_is_free_when_the_device_is_done(self):
        self.assertIn("unasked: ok\n", self.output)

    def test_everything_ends_with_the_device(self):
        self.assertIn("\nleft\t0\n", self.output)

    def test_the_validation_layer_says_nothing(self):
        self.assertEqual(self.said, "")


def vulkan_layer(tmp: Path) -> dict[str, str]:
    """The settings for Khronos' validation layer, which writes to `layer.txt`, if this computer has it."""
    layers = Path("/run/opengl-driver/share/vulkan/explicit_layer.d")
    if not (layers / "VkLayer_khronos_validation.json").exists():
        return {}
    settings = tmp / "vk_layer_settings.txt"
    settings.write_text(f"khronos_validation.debug_action = VK_DBG_LAYER_ACTION_LOG_MSG\nkhronos_validation.log_filename = {tmp / 'layer.txt'}\nkhronos_validation.report_flags = error\n")
    return {"VK_LAYER_PATH": str(layers), "VK_INSTANCE_LAYERS": "VK_LAYER_KHRONOS_validation", "VK_LAYER_SETTINGS_PATH": str(settings)}


# Direct3D 12, whose functions are the methods of its objects. Closing a command list fails after it has closed.
D3D12_FAILURES = [
    "CreateDXGIFactory2", "D3D12CreateDevice", "D3D12SerializeRootSignature", "D3D12Device_createCommandQueue", "D3D12Device_createCommandAllocator",
    "D3D12Device_createGraphicsPso", "D3D12Device_createComputePso", "D3D12Device_createQueryHeap", "D3D12Device_createCommandList",
    "D3D12Device_createDescriptorHeap", "D3D12Device_createRootSignature", "D3D12Device_createCommittedResource", "D3D12Device_createFence",
    "D3D12CmdQueue_signal", "D3D12CmdQueue_getTimestampFrequency", "D3D12CmdAlloc_reset", "D3D12CmdList_close", "D3D12CmdList_reset", "D3D12Resource_map", "D3D12Fence_setEventOnCompletion",
]
D3D12_HANDLES = [
    "ID3D12CommandAllocator", "ID3D12CommandQueue", "ID3D12DescriptorHeap", "ID3D12Device", "ID3D12Fence", "ID3D12GraphicsCommandList", "ID3D12PipelineState",
    "ID3D12QueryHeap", "ID3D12Resource", "ID3D12RootSignature", "ID3DBlob", "IDXGIAdapter1", "IDXGIFactory4", "IDXGIFactory5", "WinHandle",
]


def d3d12_changes() -> Changed:
    lines = {f"raw_{name}": f"if (gpu_test_fails({number})) {{ return (int32_t)(gpu_test_is_lost() ? 0x887A0005u : 0x8007000Eu); }}" for number, name in enumerate(D3D12_FAILURES)}
    close = D3D12_FAILURES.index("D3D12CmdList_close")
    lines["raw_D3D12CmdList_close"] = (
        f"static int real; if (!real && gpu_test_fails({close})) {{ real = 1; Library__GPU__RawD3d12__raw_D3D12CmdList_close(target__1); real = 0; "
        "return (int32_t)(gpu_test_is_lost() ? 0x887A0005u : 0x80070057u); }"
    )
    lines["raw_D3D12Fence_getCompletedValue"] = "if (gpu_test_is_lost()) { return UINT64_MAX; }"
    lines["raw_D3D12Device_getRemovedReason"] = "if (gpu_test_is_lost()) { return (int32_t)0x887A0005u; }"
    for handle in D3D12_HANDLES:
        lines[f"{handle}__{handle}"] = "gpu_test_live(1);"
        lines[f"{handle}__destroy____body__"] = "gpu_test_live(-1);"
    return Changed("Library.GPU.RawD3d12", lines)


# The operations that open a device and close it.
D3D12_CLOSING = ("open a device", "close while busy")


def run_failing(program: Path, tmp: Path, kind: dict[str, str]) -> str:
    """What the program writes with the setting `kind`. All runs together can take longer than one program may."""
    with mock.patch.dict(os.environ, kind):
        done = run_windows_program(program, tmp)
    if "Direct3D 12 found no GPU" in done.stderr:
        raise unittest.SkipTest(done.stderr.strip())
    if done.returncode:
        raise AssertionError(f"ended with {done.returncode}:\n{done.stdout[-6000:]}{done.stderr[-6000:]}")
    return done.stdout


@unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
class D3d12FailureTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            raise unittest.SkipTest("found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            own = Changed("FailingD3d12.Main", {"driver": "return gpu_test_driver(what, number);"})
            source = failing_source(D3D12_MAIN, "OffscreenStage(GpuBackendKind.D3D12)", 'Env.get("GPU_TEST_LOSES") == null ? FAIL_ONE : LOSE').replace("\tenc.generateMipmaps(rig.mips.id);\n", "")
            with library_for_tests(tmp):
                app = make_gpu_app(tmp, "FailingD3d12", "import FailingD3d12.RawHlsl;\nimport Library.System.Env;\n" + source)
            (app / "btrc.toml").write_text(HLSL_TOML.replace("LiveD3d12", "FailingD3d12"))
            (app / "hlsl.btrd").write_text(HLSL_CONVENTION)
            with cross_target_sdkroot("windows", tmp) as inc:
                built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE, target="windows")
                if built.diagnostics:
                    raise AssertionError("\n".join(map(str, built.diagnostics)))
                generated = app / "build" / "windows"
                changed = changed_files(app, generated, NO_BYTES_C, [d3d12_changes(), own])
                files = [path for path in built.outputs if path.endswith(".c") and Path(path) not in {generated / f"{name}.c" for name in changed}]
                libraries = ["d3d12", "dxgi", "dxguid", "d3dcompiler_47", "dwmapi", "user32", "ole32", "ws2_32", "bcrypt"]
                zig = [str(find_zig_bin()), "cc", "-target", "x86_64-windows-gnu", "-municode", "-std=c11", "-w", "-isystem", str(inc)]
                run_tool([*zig, *files, *map(str, changed.values()), *(f"-l{name}" for name in libraries), "-o", str(tmp / "failing.exe")], env={**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(tmp / "zig")})
            cls.outputs = [run_failing(tmp / "failing.exe", tmp, kind) for kind in ({}, {"GPU_TEST_LOSES": "1"})]
        cls.runs = [run for output in cls.outputs for run in runs_of(output, D3D12_FAILURES)]

    def test_every_failing_call_is_an_error(self):
        # A signal that fails is tried again with the next one.
        quiet = [run for run in self.runs if not run.error and not run.later and run.function not in ("none", "D3D12CmdQueue_signal")]
        self.assertEqual([run for run in quiet if run.operation not in D3D12_CLOSING], [])
        for operation in D3D12_CLOSING:
            # Closing can't fail, and it's the last thing that these operations do.
            opening = [run.number for run in self.runs if run.operation == operation and run.error]
            self.assertEqual([run for run in quiet if run.operation == operation and run.number < max(opening)], [])

    def test_the_next_frames_are_right_and_nothing_leaks(self):
        self.assertEqual([run for run in self.runs if run.wrong], [])

    # Today: InvalidArgumentError, "the device finished everything up to ticket 0, and not 1". The swapchain asks the driver
    # itself, and `FrameRing.requireCompleted` compares that with what the queue last knew.
    @unittest.expectedFailure
    def test_a_frame_is_free_when_the_device_is_done(self):
        self.assertEqual([output.splitlines()[0] for output in self.outputs], ["unasked: ok"] * 2)

    def test_everything_ends_with_the_device(self):
        self.assertEqual([output.splitlines()[-1] for output in self.outputs], ["left\t0"] * 2)
