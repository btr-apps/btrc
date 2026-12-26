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

import real_headers
from gpu_expected import needs_gpu, no_gpu
from gpu_failing_driver import NO_BYTES_C, Changed, changed_files, closed_late, failing_source, library_for_tests, not_told_of_the_loss, rebuild, run_tool, runs_of
from gpu_rule_scenes import SOFTWARE_MAIN
from test_stdlib_gpu_faults import find_lavapipe, vulkan_headers, vulkan_layer
from test_stdlib_gpu_rules import D3D12_MAIN, VULKAN_MAIN, compile_hlsl, find_glslang
from test_stdlib_gpu_vk_d3d12 import HLSL_CONVENTION, HLSL_TOML, find_wine, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, build, find_vulkan_loader, make_gpu_app
from manifests import tables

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
	VulkanBackend vulkan;
	GPUDevice dev;

	VulkanStage() {
		VulkanBackend backend = VulkanBackend.open();
		self.vulkan = backend;
		self.dev = GPUDevice.create(backend, GPULimits());
	}

	public GPUDevice device() {
		return self.dev;
	}

	public void withChain(Function<void(IGPUSwapchain)> use) {
		VkSurfaceKHR surface = createHeadlessSurface(self.vulkan); try {
		IGPUSwapchain chain = self.vulkan.createSurfaceSwapchain(SwapchainDesc(N, N), surface); try {
			use(chain);
		} finally { chain.close(); } } finally { destroySurface(self.vulkan, surface); }
	}
}
"""


# Whether the last wait for all work failed, so that the device can still be at it. What ends then stays on the count.
MAY_WORK = "static int may_work;"


def vulkan_changes() -> Changed:
    lines = {}
    for number, name in enumerate(VULKAN_FAILURES):
        lines[f"raw_{name}"] = f"if (gpu_test_fails({number})) {{ return gpu_test_is_lost() ? -4 : -2; }}"
        if name.startswith("vkCreate") or name == "vkAllocateMemory":
            lines[f"raw_{name}"] += " gpu_test_live(1);"
    # Nothing runs on a device that's gone, so the real one gets its work done first.
    for name in ("vkWaitForFences", "vkGetFenceStatus"):
        lines[f"raw_{name}"] = f"if (gpu_test_fails({VULKAN_FAILURES.index(name)})) {{ if (gpu_test_is_lost()) {{ vkDeviceWaitIdle((VkDevice)device); return -4; }} return -2; }}"
    wait = VULKAN_FAILURES.index("vkDeviceWaitIdle")
    lines["raw_vkDeviceWaitIdle"] = f"if (gpu_test_fails({wait})) {{ if (gpu_test_is_lost()) {{ vkDeviceWaitIdle((VkDevice)device); return -4; }} may_work = 1; return -2; }} may_work = 0;"
    present = VULKAN_FAILURES.index("vkQueuePresentKHR")
    lines["raw_vkQueuePresentKHR"] = f"if (gpu_test_fails({present})) {{ vkQueuePresentKHR((VkQueue)queue, (const VkPresentInfoKHR *)pPresentInfo); return -1000000000; }}"
    for name in VULKAN_ENDS:
        lines[f"raw_{name}"] = "if (LAST_BUT_ONE != NULL) { gpu_test_live(-1); }"
    for name in ("vkDestroyDevice", "vkDestroySwapchainKHR"):
        lines[f"raw_{name}"] = "if (LAST_BUT_ONE != NULL && !may_work) { gpu_test_live(-1); }"
    return Changed("Library.GPU.RawVulkan", lines, MAY_WORK)


@unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with lavapipe")
class VulkanFailureTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        loader, driver, glslang = find_vulkan_loader(), find_lavapipe(), find_glslang()
        if loader is None or driver is None or glslang is None:
            no_gpu("lavapipe", "found no Vulkan loader, no lavapipe or no glslang")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            include = vulkan_headers(tmp)
            compile_hlsl(glslang, tmp)
            source = "import Library.GPU.VulkanBackend;\nimport Library.GPU.VulkanHeadless;\nimport Library.GPU.RawVulkan;\nimport Library.System.Env;\nimport Library.System.File;\n" + failing_source(VULKAN_MAIN, "VulkanStage()", "FAIL_ONE, LOSE", VULKAN_STAGE)
            with library_for_tests(tmp):
                app = make_gpu_app(tmp, "FailingVulkan", source)
            built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            if built.diagnostics:
                raise AssertionError("\n".join(map(str, built.diagnostics)))
            own = Changed("FailingVulkan.Main", {"driver": "return gpu_test_driver(what, number);"})
            cc = [build.executable_on_path("cc") or "cc", "-D_GNU_SOURCE", "-isystem", str(include)]
            # lavapipe's memory can all be reached by the CPU. Without this, no buffer would lie apart, as large ones do on a card.
            apart = Changed("Library.GPU.VulkanMemory", {"VkMemoryTypes__reachesAll": "return false;"})
            program = rebuild(app, NO_BYTES_C, [vulkan_changes(), own, apart], cc, ["-lm", "-lpthread"])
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

    def test_a_lost_device_is_one_error(self):
        self.assertEqual(not_told_of_the_loss(self.runs), [])

    def test_a_frame_is_free_when_the_device_is_done(self):
        self.assertIn("unasked: ok\n", self.output)

    def test_a_closed_texture_is_gone_after_the_next_frame(self):
        self.assertEqual(closed_late(self.output), [])

    def test_everything_ends_with_the_device(self):
        self.assertIn("\nleft\t0\n", self.output)

    def test_the_validation_layer_says_nothing(self):
        self.assertEqual(self.said, "")


SOFTWARE_STAGE = """
/// A stage of the software device, with the shaders of the rules.
class SoftwareStage extends OffscreenStage {
	SoftwareStage() {
		super(openSoftware());
	}
}
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "links the program again as Linux does")
class SoftwareMemoryTests(unittest.TestCase):
    def test_a_closed_texture_is_gone_after_the_next_frame(self):
        """No driver call can fail here, so the test counts the textures that the device itself has."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with library_for_tests(tmp, headless=False):
                app = make_gpu_app(tmp, "ClosedSoftware", failing_source(SOFTWARE_MAIN, "SoftwareStage()", "", SOFTWARE_STAGE))
            built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual([*map(str, built.diagnostics)], [])
            lines = {"SoftwareTextureData__start__": "gpu_test_live(1);", "SoftwareTextureData__drop__": "gpu_test_live(-1);"}
            textures = Changed("Library.GPU.SoftwareTexOps", lines)
            own = Changed("ClosedSoftware.Main", {"driver": "return gpu_test_driver(what, number);"})
            program = rebuild(app, NO_BYTES_C, [textures, own], [build.executable_on_path("cc") or "cc", "-D_GNU_SOURCE"], ["-lm", "-lpthread"])
            output, _ = run_tool([str(program)], timeout=600)
        self.assertEqual(closed_late(output), [])
        self.assertIn("\nleft\t0\n", output)


# Direct3D 12, whose functions are the methods of its objects. Closing a command list fails after it has closed.
D3D12_FAILURES = [
    "CreateDXGIFactory2", "D3D12CreateDevice", "D3D12SerializeRootSignature", "ID3D12Device_CreateCommandQueue", "ID3D12Device_CreateCommandAllocator",
    "ID3D12Device_CreateGraphicsPipelineState", "ID3D12Device_CreateComputePipelineState", "ID3D12Device_CreateQueryHeap", "ID3D12Device_CreateCommandList",
    "ID3D12Device_CreateDescriptorHeap", "ID3D12Device_CreateRootSignature", "ID3D12Device_CreateCommittedResource", "ID3D12Device_CreateFence",
    "ID3D12CommandQueue_Signal", "ID3D12CommandQueue_GetTimestampFrequency", "ID3D12CommandAllocator_Reset", "ID3D12GraphicsCommandList_Close", "ID3D12GraphicsCommandList_Reset", "ID3D12Resource_Map", "ID3D12Fence_SetEventOnCompletion",
]


def d3d12_changes() -> Changed:
    lines = {f"raw_{name}": f"if (gpu_test_fails({number})) {{ return (int32_t)(gpu_test_is_lost() ? 0x887A0005u : 0x8007000Eu); }}" for number, name in enumerate(D3D12_FAILURES)}
    close = D3D12_FAILURES.index("ID3D12GraphicsCommandList_Close")
    lines["raw_ID3D12GraphicsCommandList_Close"] = (
        f"static int real; if (!real && gpu_test_fails({close})) {{ real = 1; Library__GPU__RawD3D12__raw_ID3D12GraphicsCommandList_Close(This); real = 0; "
        "return (int32_t)(gpu_test_is_lost() ? 0x887A0005u : 0x80070057u); }"
    )
    wait = D3D12_FAILURES.index("ID3D12Fence_SetEventOnCompletion")
    lines["raw_ID3D12Fence_SetEventOnCompletion"] = f"if (gpu_test_fails({wait})) {{ may_work = !gpu_test_is_lost(); return (int32_t)(gpu_test_is_lost() ? 0x887A0005u : 0x8007000Eu); }} may_work = 0;"
    lines["ID3D12CommandQueue__destroy__"] = "if (!may_work) { gpu_test_live(-1); }"
    lines["raw_ID3D12Fence_GetCompletedValue"] = "if (gpu_test_is_lost()) { return UINT64_MAX; }"
    lines["raw_ID3D12Device_GetDeviceRemovedReason"] = "if (gpu_test_is_lost()) { return (int32_t)0x887A0005u; }"
    return Changed("Library.GPU.RawD3D12", lines, MAY_WORK, counts_objects=True)


# The operations that open a device and close it.
D3D12_CLOSING = ("open a device", "close while busy")


def run_failing(program: Path, tmp: Path, kind: dict[str, str]) -> str:
    """What the program writes with the setting `kind`. All runs together can take longer than one program may."""
    with mock.patch.dict(os.environ, kind):
        done = run_windows_program(program, tmp)
    needs_gpu(done)
    if done.returncode:
        raise AssertionError(f"ended with {done.returncode}:\n{done.stdout[-6000:]}{done.stderr[-6000:]}")
    return done.stdout


@unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
class D3d12FailureTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        if real_headers.zig() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            own = Changed("FailingD3d12.Main", {"driver": "return gpu_test_driver(what, number);"})
            source = failing_source(D3D12_MAIN, "OffscreenStage(createForBackend(GPUBackendKind.D3D12))",
                                    "driver(WANTS_LOSE, 0) == 0 ? FAIL_ONE : LOSE")
            with library_for_tests(tmp):
                app = make_gpu_app(tmp, "FailingD3d12", "import FailingD3d12.RawHlsl;\n" + source)
            tables(app, HLSL_TOML.replace("LiveD3d12", "FailingD3d12"))
            (app / "hlsl.btrd").write_text(HLSL_CONVENTION)
            with real_headers.system("windows", cls()) as windows:
                built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE, target="windows")
                if built.diagnostics:
                    raise AssertionError("\n".join(map(str, built.diagnostics)))
                generated = app / "build" / "windows"
                changed = changed_files(app, generated, NO_BYTES_C, [d3d12_changes(), own])
                replaced = {generated / f"{name}.c" for name in changed}
                files = [path for path in built.outputs if path.endswith(".c") and Path(path) not in replaced]
                libraries = ("d3d12", "dxgi", "dxguid", "d3dcompiler_47", "dwmapi", "user32", "ole32", "ws2_32")
                windows.libraries += tuple(f"-l{name}" for name in libraries)
                program = windows.link([*files, *map(str, changed.values())], tmp, "failing.exe")
            cls.outputs = [run_failing(program, tmp, kind) for kind in ({}, {"GPU_TEST_LOSES": "1"})]
        cls.runs = [run for output in cls.outputs for run in runs_of(output, D3D12_FAILURES)]

    def test_every_failing_call_is_an_error(self):
        # A signal that fails is tried again with the next one.
        quiet = [run for run in self.runs if not run.error and not run.later and run.function not in ("none", "ID3D12CommandQueue_Signal")]
        self.assertEqual([run for run in quiet if run.operation not in D3D12_CLOSING], [])
        for operation in D3D12_CLOSING:
            # Closing can't fail, and it's the last thing that these operations do.
            opening = [run.number for run in self.runs if run.operation == operation and run.error]
            self.assertEqual([run for run in quiet if run.operation == operation and run.number < max(opening)], [])

    def test_the_next_frames_are_right_and_nothing_leaks(self):
        self.assertEqual([run for run in self.runs if run.wrong], [])

    def test_a_lost_device_is_one_error(self):
        self.assertEqual(not_told_of_the_loss(self.runs), [])

    def test_a_frame_is_free_when_the_device_is_done(self):
        self.assertEqual([output.splitlines()[0] for output in self.outputs], ["unasked: ok"] * 2)

    def test_a_closed_texture_is_gone_after_the_next_frame(self):
        self.assertEqual([late for output in self.outputs for late in closed_late(output)], [])

    def test_everything_ends_with_the_device(self):
        self.assertEqual([output.splitlines()[-1] for output in self.outputs], ["left\t0"] * 2)
