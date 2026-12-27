"""Cross-platform `Library.GPU` backend compilation, C11 syntax verification, SDKROOT helper, and dispatch tests."""

from __future__ import annotations

import atexit
import contextlib
import glob
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from functools import cache
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from gpu_expected import no_gpu  # noqa: E402
from manifests import manifest  # noqa: E402
from tests import native_sdks, real_headers  # noqa: E402

LANGUAGE = ROOT / "spec"
STDLIB_GPU = ROOT / "stdlib" / "GPU"

def find_mingw_include() -> Path | None:
    """Finds real MinGW-w64 Windows SDK headers (`d3d12.h`, `dxgi1_4.h`) from Zig or nix store."""
    for pat in ("/nix/store/*-zig-*/lib/zig/libc/include/any-windows-any",):
        for hit in sorted(glob.glob(pat), reverse=True):
            p = Path(hit)
            if (p / "d3d12.h").is_file() and (p / "dxgi1_4.h").is_file():
                return p
    return None


def find_zig_bin() -> Path | None:
    """Finds real `zig` binary for strict `zig cc -target x86_64-windows-gnu` verification."""
    for pat in ("/nix/store/*-zig-*/bin/zig",):
        for hit in sorted(glob.glob(pat), reverse=True):
            p = Path(hit)
            if p.is_file():
                return p
    return None


def find_ndk_sysroot() -> tuple[Path | None, Path | None]:
    """Finds real Android NDK sysroot include dir (`vulkan/vulkan_core.h`) and `aarch64-linux-android29-clang`."""
    for pat in ("/nix/store/*android-sdk-ndk*/libexec/android-sdk/ndk/*/toolchains/llvm/prebuilt/*",):
        for hit in sorted(glob.glob(pat), reverse=True):
            base = Path(hit)
            inc = base / "sysroot" / "usr" / "include"
            cc = base / "bin" / "aarch64-linux-android29-clang"
            if (inc / "vulkan" / "vulkan_core.h").is_file():
                return inc, (cc if cc.is_file() else None)
    return None, None


def find_vulkan_include() -> Path | None:
    """Finds Khronos' Vulkan headers on this computer, or else the copy in the Android NDK."""
    for hit in ["/usr/include", *sorted(glob.glob("/nix/store/*-vulkan-headers-*/include"), reverse=True)]:
        if (Path(hit) / "vulkan" / "vulkan_core.h").is_file():
            return Path(hit)
    return find_ndk_sysroot()[0]


@contextlib.contextmanager
def cross_target_sdkroot(target: str, tmp_dir: Path):
    """The SDK of Windows or Android for a cross build, and this computer's own for Linux."""
    if target == "linux":
        yield None
        return
    if target == "android":
        ndk, cc = find_ndk_sysroot()
        if ndk is None or cc is None:
            no_gpu("vulkan", "the Android NDK is needed for target=android")
        with mock.patch.dict(os.environ, {"SDKROOT": str(ndk.parents[1])}):
            yield ndk
        return
    mingw = find_mingw_include()
    if mingw is None:
        no_gpu("d3d12", "MinGW-w64 d3d12.h / dxgi1_4.h headers required for target=windows")
    sdk_root = (tmp_dir / f"sdk_{target}").resolve()
    inc = sdk_root / "usr" / "include"
    inc.mkdir(parents=True, exist_ok=True)
    for item in mingw.iterdir():
        dst = inc / item.name
        if not dst.exists() and not dst.is_symlink():
            dst.symlink_to(item)
    old_sdk = os.environ.get("SDKROOT")
    os.environ["SDKROOT"] = str(sdk_root)
    try:
        yield inc
    finally:
        if old_sdk is None:
            os.environ.pop("SDKROOT", None)
        else:
            os.environ["SDKROOT"] = old_sdk


def find_vulkan_loader() -> Path | None:
    """The folder of a 64-bit glibc Vulkan loader that programs on this computer can open."""
    for hit in ["/usr/lib/libvulkan.so", "/usr/lib/x86_64-linux-gnu/libvulkan.so", *sorted(glob.glob("/nix/store/*-vulkan-loader-*/lib/libvulkan.so"), reverse=True)]:
        lib = Path(hit)
        if lib.is_file():
            data = lib.read_bytes()
            if data[:5] == b"\x7fELF\x02" and b"libc.so.6\0" in data:
                return lib.parent
    return None


def make_gpu_app(tmp: Path, name: str, main_src: str) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath((ROOT / "stdlib" / "Core").resolve(), pkg)
    rel_geometry = os.path.relpath((ROOT / "stdlib" / "Geometry").resolve(), pkg)
    rel_sys = os.path.relpath((ROOT / "stdlib" / "System").resolve(), pkg)
    rel_image = os.path.relpath((ROOT / "stdlib" / "Image").resolve(), pkg)
    rel_gpu = os.path.relpath(STDLIB_GPU.resolve(), pkg)
    (pkg / "btrc.toml").write_text(manifest(name, folders={"Library.Core": rel_core, "Library.Geometry": rel_geometry, "Library.Image": rel_image,
                                                          "Library.System": rel_sys, "Library.GPU": rel_gpu}))
    (pkg / "Main.btrc").write_text(main_src)
    return pkg


def run_shader_app(executable: str | Path, native: bool) -> list[str]:
    """Run the same shader checks on the software device or the system's GPU."""
    env = {**os.environ, "BTRC_GUI_BACKGROUND": "1"}
    if native and sys.platform.startswith("linux") and (loader := find_vulkan_loader()) is not None:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (env.get("LD_LIBRARY_PATH"), str(loader))))
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=60, env=env)
    if ran.returncode or ran.stderr:
        raise AssertionError(f"exit={ran.returncode}\nstdout={ran.stdout}\nstderr={ran.stderr}")
    return ran.stdout.splitlines()


@cache
def gpu_app_store() -> Path:
    """One store for all programs that the tests of this process build, so that the library is compiled once."""
    folder = tempfile.TemporaryDirectory(prefix="btrc-gpu-store-")
    atexit.register(folder.cleanup)
    return Path(folder.name)


def run_gpu_app(name: str, main_src: str) -> list[str]:
    """Builds a program for this computer and returns the lines it prints."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        res = build.build(make_gpu_app(tmp, name, main_src), gpu_app_store(), jobs=4, language=LANGUAGE)
        if res.diagnostics:
            raise AssertionError("\n".join(map(str, res.diagnostics)))
        proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=60, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        if proc.returncode:
            raise AssertionError(f"exit code {proc.returncode}: {proc.stdout}{proc.stderr}")
        return proc.stdout.splitlines()


WEB_DEVICE_SRC = """import Library.GPU.Device;
import Library.GPU.NativeDevice;
import Library.GPU.Settings;

void main() {
\tConsole.print(f"{nativeBackendKind() == GPUBackendKind.WebGPU}, {isBackendAvailable(GPUBackendKind.WebGPU)}");
\ttry {
\t\topenNativeDevice().close();
\t} catch (StateError e) {
\t\tConsole.print(e.message());
\t}
\tGPUDevice cpu = GPUDevice.createSoftware(); try {
\t\tConsole.print(cpu.adapterInfo.isSoftware);
\t} finally { cpu.close(); }
}
"""

SOFTWARE_ONLY_SRC = """import Library.GPU.Device;

void main() {
\tGPUDevice cpu = GPUDevice.createSoftware(); try {
\t\tConsole.print(f"on {cpu.adapterInfo.name}");
\t} finally { cpu.close(); }
}
"""


# What 20 frames allocate once every ring has been filled.
FRAME_COUNT_SRC = """
void recordFrame(GPUCommandEncoder enc, GPUCommandBuffer cmd, GPUComputePipeline mix, GPURenderPipeline? draw, GPUBuffer a, GPUBuffer b, GPUTexture? depth, Handle<GPUTexture> target, MemoryRange<u8> word, MemoryRange<u8> tint) {
\tenc.reset();
\tenc.beginComputePass();
\tenc.setComputePipeline(mix.id);
\tenc.setPushConstants(2, SHADER_STAGE_COMPUTE, word);
\tfor (i32 round = 0; round < 3; round += 1) {
\t\tenc.bindBuffer(0, round == 1 ? b.id : a.id);
\t\tenc.bindBuffer(1, round == 1 ? a.id : b.id);
\t\tenc.dispatch(2);
\t}
\tenc.endComputePass();
\tif (draw != null && depth != null) {
\t\tenc.beginRenderPass(ColorAttachmentDesc(target), DepthStencilAttachmentDesc(depth.id));
\t\tenc.setRenderPipeline(draw.id);
\t\tenc.setViewport(Rect(0.0, 0.0, 64.0, 48.0));
\t\tenc.setScissor(Rect(0.0, 0.0, 64.0, 48.0));
\t\tfor (i32 t = 0; t < 2; t += 1) {
\t\t\tenc.bindBuffer(0, a.id, i64(t) * 48);
\t\t\tenc.setPushConstants(0, SHADER_STAGE_PIXEL, tint);
\t\t\tenc.draw(3);
\t\t}
\t\tenc.endRenderPass();
\t}
\tenc.copyBufferToBuffer(b.id, 0, a.id, 2048, 64);
\tenc.finishInto(cmd);
}

/// Uploads, computes, draws if there are shaders for it, copies, and presents if there is a `chain`.
i64 countFrames(GPUDevice dev, ShaderModule compute, GPURenderPipeline? draw, GPUTexture? depth, IGPUSwapchain? chain) {
\tGPUComputePipeline mix = dev.createComputePipeline(compute, "count"); try {
\tGPUBuffer a = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {
\tGPUBuffer b = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
\t\tMemoryRange<u8> bytes = MemoryRange.allocate<u8>(96);
\t\tMemoryRange<u8> word = MemoryRange.allocate<u8>(4);
\t\tMemoryRange<u8> tint = MemoryRange.allocate<u8>(16);
\t\tGPUCommandEncoder enc = dev.createCommandEncoder("frame");
\t\tGPUCommandBuffer cmd = GPUCommandBuffer.empty("frame");
\t\ti64 before = 0;
\t\tfor (i32 f = 0; f < 40; f += 1) {
\t\t\tif (f == 20) {
\t\t\t\tbefore = Runtime.allocationCount();
\t\t\t}
\t\t\tSwapchainFrame? frame = chain == null ? null : chain.acquireNextDrawable(dev.queue.poll());
\t\t\ta.writeBytes(0, bytes);
\t\t\trecordFrame(enc, cmd, mix, draw, a, b, depth, frame == null ? Handle<GPUTexture>() : frame.textureId, word, tint);
\t\t\ti64 ticket = frame == null || chain == null ? dev.queue.submit(cmd) : dev.queue.submitAndPresent(cmd, chain, frame);
\t\t\t// The first frames overlap on the GPU and fill the rings. The counted ones each end before the next.
\t\t\tdev.queue.waitFor(f < 19 ? Math.max(ticket - 2, 0) : ticket);
\t\t}
\t\treturn Runtime.allocationCount() - before;
\t} finally { b.close(); } } finally { a.close(); } } finally { mix.close(); }
}

i64 countDrawnFrames(GPUDevice dev, ShaderModule compute, ShaderModule vert, ShaderModule frag) {
\tGPURenderPipeline draw = dev.createRenderPipeline(RenderPipelineDesc(vert, frag, colorTargets = [ColorTargetState(GPUFormat.BGRA8Unorm)], depthStencil = DepthStencilState(GPUFormat.D32Float, depthWrite = true), label = "count")); try {
\tGPUTexture depth = dev.createTexture(64, 48, GPUFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET); try {
\tIGPUSwapchain chain = dev.createSwapchain(SwapchainDesc(64, 48)); try {
\t\treturn countFrames(dev, compute, draw, depth, chain);
\t} finally { chain.close(); } } finally { depth.close(); } } finally { draw.close(); }
}
"""


class GpuXplatTests(unittest.TestCase):
    def test_web_device_says_that_there_is_no_webgpu_backend(self):
        with tempfile.TemporaryDirectory() as td, real_headers.system("web", self) as web:
            tmp = Path(td)
            app = make_gpu_app(tmp, "WebDeviceApp", WEB_DEVICE_SRC)
            res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE, target="web")
            self.assertEqual(res.diagnostics, [])
            program = web.link(res.outputs, tmp, "device.wasm")
            with self.subTest(run="WASI"):
                proc = real_headers.run_wasi(program)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.splitlines(), [
                    "true, false",
                    "btrc has no WebGPU backend yet: use GPUDevice.createSoftware() on the web",
                    "true",
                ])

    def test_a_program_with_only_the_software_device_needs_no_vulkan(self):
        """It builds with musl's headers and no `vulkan` folder, and links without `libvulkan`."""
        with tempfile.TemporaryDirectory() as td, real_headers.system("linux", self) as sdk:
            tmp = Path(td)
            self.assertFalse((sdk.root / "include" / "vulkan").exists())
            app = make_gpu_app(tmp, "SoftwareOnly", SOFTWARE_ONLY_SRC)
            cc = native_sdks._script(tmp / "cc-musl", sdk.compiler)
            with mock.patch.dict(os.environ, {"BTRC_CC": cc}):
                res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE, target="linux", processor=sdk.processor)
            self.assertEqual(res.diagnostics, [])
            sources = sorted(map(str, (app / "build" / f"linux-{sdk.processor}").rglob("*.c")))
            exe = sdk.link(sources, tmp, "app")
            if sys.platform.startswith("linux") and platform.machine() == "x86_64":
                proc = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.stdout, "on btrc Software Reference GPU\n", proc.stderr)

    def test_cross_target_check_only_gpu_dispatch(self):
        """`Library.GPU` and its native device compile cleanly across all 7 OS targets."""
        src = (
            "import Library.GPU.Device;\n"
            "import Library.GPU.NativeDevice;\n"
            "import Library.GPU.Settings;\n"
            "void main() {\n"
            "\tGPUBackendKind k = nativeBackendKind();\n"
            "\tbool sw = isBackendAvailable(GPUBackendKind.Software);\n"
            "\tGPUDevice d = GPUDevice.createSoftware();\n"
            "\td.close();\n"
            "\tif (sw && k != GPUBackendKind.Software) { Console.print(\"hw\"); }\n"
            "}\n"
        )
        targets = ["linux", "android", "windows", "web"]
        if sys.platform == "darwin" and os.environ.get("SDKROOT"):
            targets.extend(["macos", "ios", "ipados"])
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "GpuAllTargets", src)
            for tgt in targets:
                with self.subTest(target=tgt):
                    with real_headers.for_target(tgt, self):
                        res = build.build(pkg, gpu_app_store(), jobs=4, language=LANGUAGE, target=tgt, check_only=True)
                        self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")

    def test_the_gpu_sources_stay_within_their_limits(self):
        # A build leaves the bindings that it made in `build`.
        made = STDLIB_GPU / "build"
        for path in sorted(each for each in STDLIB_GPU.rglob("*.btrc") if made not in each.parents):
            text = path.read_text()
            lines = text.splitlines()
            self.assertLessEqual(len(lines), 900, path)
            for number, line in enumerate(lines, 1):
                self.assertLessEqual(len(line), 1000, f"{path.name}:{number}")
            for name in ("fmemopen", "snprintf", "sscanf"):
                self.assertNotIn(name, text, path)


if __name__ == "__main__":
    unittest.main()
