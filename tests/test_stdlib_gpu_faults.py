"""What the GPU backends do when a call into the driver fails, and what they show on a real surface.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_faults.py
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_stdlib_gpu_xplat as gpu_apps
from gpu_expected import goes_without, no_gpu
from test_stdlib_gpu_xplat import LANGUAGE, STDLIB_GPU, build, find_vulkan_include, find_vulkan_loader, gpu_app_store, make_gpu_app
from manifests import tables

# A surface without a window. Only the test binds it: Android's library has no `vkCreateHeadlessSurfaceEXT`.
HEADLESS_SRC = """import Library.GPU.RawVulkan;
import Library.GPU.VulkanBackend;

/// Creates a surface that shows its frames nowhere.
public VkSurfaceKHR createHeadlessSurface(VulkanBackend gpu) {
\tVkHeadlessSurfaceCreateInfoEXT info = VkHeadlessSurfaceCreateInfoEXT();
\tVkSurfaceKHR? made = vkCreateHeadlessSurfaceEXT(gpu.instance, info);
\tif (made == null) {
\t\tthrow StateError("vkCreateHeadlessSurfaceEXT returned null");
\t}
\treturn made;
}

/// Destroys a surface of `createHeadlessSurface`.
public void destroySurface(VulkanBackend gpu, VkSurfaceKHR surface) {
\tvkDestroySurfaceKHR(gpu.instance, surface);
}
"""
HEADLESS_MANIFEST = [
    ('declarations = ["vulkan.toml"]', 'include-dirs = ["../../vulkan-headers"]'),
    ('"vkQueuePresentKHR",\n', '"vkQueuePresentKHR", "vkCreateHeadlessSurfaceEXT", "vkDestroySurfaceKHR",\n'),
    ("vkCreateInstance = {", 'vkCreateHeadlessSurfaceEXT = { parameters = { pSurface = "out" } }\nvkCreateInstance = {'),
    ('"VulkanBackend.btrc"]', '"VulkanBackend.btrc", "VulkanHeadless.btrc"]'),
]

PRESENT_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.RawVulkan;
import Library.GPU.RenderPassDesc;
import Library.GPU.VulkanBackend;
import Library.GPU.VulkanHeadless;

void main() {
\tVulkanBackend vulkan = VulkanBackend.open();
\tVkSurfaceKHR surface = createHeadlessSurface(vulkan);
\tGPUDevice gpu = GPUDevice.create(vulkan, GPULimits()); try {
\t\ttry {
\t\t\tgpu.createSwapchain(SwapchainDesc(16, 16), GPUWindow(GPUWindowKind.Wayland, surface.rawAddress())).close();
\t\t} catch (InvalidArgumentError e) { Console.print(e.message()); }
\t\ttry {
\t\t\tIGPUSwapchain chain = vulkan.createSurfaceSwapchain(SwapchainDesc(16, 16), surface); try {
\t\t\t\ti32 shown = 0;
\t\t\t\tfor (i32 n = 0; n < 1000 && shown < 8; n += 1) {
\t\t\t\t\tif (shown == 4 && chain.width == 16) { chain.resize(24, 8); }
\t\t\t\t\tSwapchainFrame? frame = chain.acquireNextDrawable(gpu.queue.poll());
\t\t\t\t\tif (frame == null) { gpu.queue.waitIdle(); continue; }
\t\t\t\t\tGPUCommandEncoder enc = gpu.createCommandEncoder();
\t\t\t\t\tenc.beginRenderPass(ColorAttachmentDesc(frame.textureId));
\t\t\t\t\tenc.endRenderPass();
\t\t\t\t\tgpu.queue.submitAndPresent(enc.finish(), chain, frame);
\t\t\t\t\tshown += 1;
\t\t\t\t}
\t\t\t\tConsole.print(f"shown {shown}, now {chain.width}x{chain.height}");
\t\t\t} finally { chain.close(); }
\t\t} finally { destroySurface(vulkan, surface); }
\t} finally { gpu.close(); }
}
"""


def find_lavapipe() -> str | None:
    """The manifest of Mesa's Vulkan driver for the CPU, the one driver here that can present without a display."""
    drivers = ["/run/opengl-driver/share/vulkan/icd.d/lvp_icd.x86_64.json", *glob.glob("/usr/share/vulkan/icd.d/lvp_icd*.json")]
    return next(filter(os.path.isfile, drivers), None)


def vulkan_drivers() -> list[str | None]:
    """The drivers that a Vulkan test runs with: None is this computer's own, and lavapipe comes after it."""
    lavapipe = find_lavapipe()
    if lavapipe is None:
        goes_without("lavapipe", "found no manifest of the driver")
        return [None]
    return [None, lavapipe]


def vulkan_layer(tmp: Path) -> dict[str, str]:
    """The settings for Khronos' validation layer, which writes to `layer.txt`, if this computer has it. It also looks for
    memory that two commands use without a barrier in between.
    """
    layers = Path("/run/opengl-driver/share/vulkan/explicit_layer.d")
    if not (layers / "VkLayer_khronos_validation.json").exists():
        return {}
    settings = {"debug_action": "VK_DBG_LAYER_ACTION_LOG_MSG", "log_filename": tmp / "layer.txt", "report_flags": "error", "validate_sync": "true"}
    file = tmp / "vk_layer_settings.txt"
    file.write_text("".join(f"khronos_validation.{name} = {value}\n" for name, value in settings.items()))
    return {"VK_LAYER_PATH": str(layers), "VK_INSTANCE_LAYERS": "VK_LAYER_KHRONOS_validation", "VK_LAYER_SETTINGS_PATH": str(file)}


def vulkan_headers(tmp: Path) -> Path:
    """The headless extension is absent from the shipped declarations. Read the SDK for this test binding.
    When the NDK supplies Vulkan, leave the other system headers to the host compiler.
    """
    source = find_vulkan_include()
    if source is None:
        no_gpu("lavapipe", "headless surfaces need the Vulkan headers")
    headers = tmp / "vulkan-headers"
    headers.mkdir()
    for folder in ("vulkan", "vk_video"):
        if (source / folder).is_dir():
            (headers / folder).symlink_to(source / folder)
    return headers


def library_with_headless_surfaces(tmp: Path) -> Path:
    """A copy of `Library.GPU` that also binds the functions for a surface without a window."""
    gpu = copy_gpu(tmp)
    manifest = (gpu / "btrc.toml").read_text()
    for found, instead in HEADLESS_MANIFEST:
        assert manifest.count(found) == 1, found
        manifest = manifest.replace(found, instead)
    tables(gpu, manifest)
    (gpu / "VulkanHeadless.btrc").write_text("//! VulkanHeadless: a surface without a window, for tests.\n\n" + HEADLESS_SRC)
    return gpu


def copy_gpu(tmp: Path) -> Path:
    """A private GPU package with the rest of the standard library beside it."""
    stdlib = tmp / "stdlib"
    stdlib.mkdir()
    for package in STDLIB_GPU.parent.iterdir():
        if package.name != "GPU":
            (stdlib / package.name).symlink_to(package)
    gpu = stdlib / "GPU"
    shutil.copytree(STDLIB_GPU, gpu, ignore=shutil.ignore_patterns("build"))
    return gpu


@unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with lavapipe")
class GpuFaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.loader, self.driver = find_vulkan_loader(), find_lavapipe()
        if self.loader is None or self.driver is None:
            no_gpu("lavapipe", "found no Vulkan loader or no lavapipe")

    def run_vulkan(self, name: str, source: str) -> list[str]:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            vulkan_headers(tmp)
            with mock.patch.object(gpu_apps, "STDLIB_GPU", library_with_headless_surfaces(tmp)):
                app = make_gpu_app(tmp, name, source)
            res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            env = {**os.environ, "VK_DRIVER_FILES": self.driver, "LD_LIBRARY_PATH": str(self.loader)}
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout.splitlines()

    def test_frames_are_presented_to_a_surface(self):
        self.assertEqual(self.run_vulkan("PresentVulkan", PRESENT_SRC), [
            "Vulkan shows a window through its VkSurfaceKHR: use VulkanBackend.createSurfaceSwapchain",
            "shown 8, now 24x8",
        ])


if __name__ == "__main__":
    unittest.main()
