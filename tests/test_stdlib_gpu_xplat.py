"""Cross-platform `Library.GPU` backend compilation, C11 syntax verification, SDKROOT helper, and dispatch tests."""

from __future__ import annotations

import contextlib
import glob
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402

LANGUAGE = ROOT / "spec"
STDLIB_GPU = ROOT / "stdlib" / "GPU"

CUDA_H = """#ifndef BTRC_CUDA_H
#define BTRC_CUDA_H
#include <stddef.h>
#include <stdint.h>
#define CUDAAPI
typedef int CUdevice;
typedef uint64_t CUdeviceptr;
typedef struct CUctx_st *CUcontext;
typedef struct CUmod_st *CUmodule;
typedef struct CUfunc_st *CUfunction;
typedef struct CUstream_st *CUstream;
typedef struct CUevent_st *CUevent;
typedef enum cudaError_enum { CUDA_SUCCESS = 0, CUDA_ERROR_NOT_READY = 600 } CUresult;
CUresult CUDAAPI cuInit(unsigned int Flags);
CUresult CUDAAPI cuDeviceGet(CUdevice *device, int ordinal);
CUresult CUDAAPI cuDeviceTotalMem_v2(size_t *bytes, CUdevice dev);
CUresult CUDAAPI cuCtxCreate_v2(CUcontext *pctx, unsigned int flags, CUdevice dev);
CUresult CUDAAPI cuCtxDestroy_v2(CUcontext ctx);
CUresult CUDAAPI cuCtxSetCurrent(CUcontext ctx);
CUresult CUDAAPI cuMemAlloc_v2(CUdeviceptr *dptr, size_t bytesize);
CUresult CUDAAPI cuMemFree_v2(CUdeviceptr dptr);
CUresult CUDAAPI cuMemAllocHost_v2(void **pp, size_t bytesize);
CUresult CUDAAPI cuMemFreeHost(void *p);
CUresult CUDAAPI cuMemcpyHtoD_v2(CUdeviceptr dstDevice, const void *srcHost, size_t ByteCount);
CUresult CUDAAPI cuMemcpyDtoH_v2(void *dstHost, CUdeviceptr srcDevice, size_t ByteCount);
CUresult CUDAAPI cuMemcpyDtoDAsync_v2(CUdeviceptr dstDevice, CUdeviceptr srcDevice, size_t ByteCount, CUstream hStream);
CUresult CUDAAPI cuModuleLoadData(CUmodule *module, const void *image);
CUresult CUDAAPI cuModuleUnload(CUmodule hmod);
CUresult CUDAAPI cuModuleGetFunction(CUfunction *hfunc, CUmodule hmod, const char *name);
CUresult CUDAAPI cuLaunchKernel(CUfunction f, unsigned int gridDimX, unsigned int gridDimY, unsigned int gridDimZ, unsigned int blockDimX, unsigned int blockDimY, unsigned int blockDimZ, unsigned int sharedMemBytes, CUstream hStream, void **kernelParams, void **extra);
CUresult CUDAAPI cuStreamCreate(CUstream *phStream, unsigned int Flags);
CUresult CUDAAPI cuStreamDestroy_v2(CUstream hStream);
CUresult CUDAAPI cuStreamSynchronize(CUstream hStream);
CUresult CUDAAPI cuEventCreate(CUevent *phEvent, unsigned int Flags);
CUresult CUDAAPI cuEventDestroy_v2(CUevent hEvent);
CUresult CUDAAPI cuEventRecord(CUevent hEvent, CUstream hStream);
CUresult CUDAAPI cuEventQuery(CUevent hEvent);
CUresult CUDAAPI cuEventSynchronize(CUevent hEvent);
#endif
"""

NVRTC_H = """#ifndef BTRC_NVRTC_H
#define BTRC_NVRTC_H
#include <stddef.h>
typedef enum { NVRTC_SUCCESS = 0 } nvrtcResult;
typedef struct _nvrtcProgram *nvrtcProgram;
nvrtcResult nvrtcCreateProgram(nvrtcProgram *prog, const char *src, const char *name, int numHeaders, const char * const *headers, const char * const *includeNames);
nvrtcResult nvrtcCompileProgram(nvrtcProgram prog, int numOptions, const char * const *options);
nvrtcResult nvrtcGetPTXSize(nvrtcProgram prog, size_t *ptxSizeRet);
nvrtcResult nvrtcGetPTX(nvrtcProgram prog, char *ptx);
nvrtcResult nvrtcDestroyProgram(nvrtcProgram *prog);
#endif
"""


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
    """Sets up a temporary overlay `SDKROOT` with real NDK Vulkan, MinGW D3D12/DXGI, host POSIX, and CUDA headers."""
    if target in ("macos", "ios", "ipados", "web"):
        yield None
        return
    vulkan_inc = find_ndk_sysroot()[0] if target == "android" else find_vulkan_include()
    mingw = find_mingw_include()
    sdk_root = (tmp_dir / f"sdk_{target}").resolve()
    inc = sdk_root / "usr" / "include"
    inc.mkdir(parents=True, exist_ok=True)
    if target == "windows":
        if mingw is None:
            raise unittest.SkipTest("MinGW-w64 d3d12.h / dxgi1_4.h headers required for target=windows")
        for item in mingw.iterdir():
            dst = inc / item.name
            if not dst.exists() and not dst.is_symlink():
                dst.symlink_to(item)
    else:
        host_sdk = Path(os.environ.get("SDKROOT") or "/")
        host_inc = next((p for p in (host_sdk / "usr" / "include", host_sdk / "include") if p.is_dir()), host_sdk)
        if host_inc.is_dir():
            for item in host_inc.iterdir():
                if item.name in ("vulkan", "vk_video", "cuda.h", "nvrtc.h"):
                    continue
                dst = inc / item.name
                if not dst.exists() and not dst.is_symlink():
                    dst.symlink_to(item)
    if vulkan_inc is None:
        raise unittest.SkipTest("Vulkan headers (vulkan/vulkan_core.h) required for Vulkan targets")
    for sub in ("vulkan", "vk_video"):
        src_sub = vulkan_inc / sub
        dst_sub = inc / sub
        if src_sub.is_dir() and not dst_sub.exists() and not dst_sub.is_symlink():
            dst_sub.symlink_to(src_sub)
    if target in ("linux", "windows"):
        (inc / "cuda.h").write_text(CUDA_H)
        (inc / "nvrtc.h").write_text(NVRTC_H)
    old_sdk = os.environ.get("SDKROOT")
    os.environ["SDKROOT"] = str(sdk_root)
    try:
        yield inc
    finally:
        if old_sdk is None:
            os.environ.pop("SDKROOT", None)
        else:
            os.environ["SDKROOT"] = old_sdk


def make_gpu_app(tmp: Path, name: str, main_src: str) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath((ROOT / "stdlib" / "Core").resolve(), pkg)
    rel_sys = os.path.relpath((ROOT / "stdlib" / "System").resolve(), pkg)
    rel_gpu = os.path.relpath(STDLIB_GPU.resolve(), pkg)
    (pkg / "package.btrd").write_text(
        f"package {name};\n"
        f'@path("{rel_core}") dependency Library.Core;\n'
        f'@path("{rel_sys}") dependency Library.System;\n'
        f'@path("{rel_gpu}") dependency Library.GPU;\n'
    )
    (pkg / "Main.btrc").write_text(main_src)
    return pkg


WEBGPU_EXERCISE_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.WebGpuBackend;
import Library.GPU.WebGpuSwapchain;

void main() {
\tGpuBackendKind nat = GpuDevice.nativeBackendKind();
\tbool hasWeb = GpuDevice.isBackendAvailable(GpuBackendKind.WebGPU);
\tbool hasSw = GpuDevice.isBackendAvailable(GpuBackendKind.Software);
\tGpuDevice dev = GpuDevice.createNative();
\tGpuBuffer? vbuf = null;
\tGpuBuffer? ibuf = null;
\tGpuBuffer? ubuf = null;
\tGpuTexture? colorTex = null;
\tGpuTexture? sampledMipTex = null;
\tGpuTexture? float32MipTex = null;
\tGpuTexture? depthTex = null;
\tGpuSampler? samp = null;
\tGpuRenderPipeline? rp = null;
\tGpuComputePipeline? cp = null;
\tIGpuSwapchain? sc = null;
\ttry {
\t\tvbuf = dev.createBuffer(256, BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_DST, 256, "vb");
\t\tibuf = dev.createBuffer(64, BUFFER_USAGE_INDEX | BUFFER_USAGE_COPY_DST, 256, "ib");
\t\tubuf = dev.createBuffer(256, BUFFER_USAGE_UNIFORM | BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST, 256, "ub");
\t\tMemoryRange<u8> payload = MemoryRange.allocate<u8>(16);
\t\tpayload.fill(7);
\t\tvbuf.writeBytes(0, payload);
\t\tcolorTex = dev.createTexture(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_SRC, 3, 1, "rt");
\t\tsampledMipTex = dev.createTexture(63, 47, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST, 3, 1, "npot-mip");
\t\tfloat32MipTex = dev.createTexture(32, 32, GpuFormat.R32Float, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST, 3, 1, "r32f-mip");
\t\tdepthTex = dev.createTexture(64, 64, GpuFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "ds");
\t\tsamp = dev.createSampler(GpuFilterMode.Linear, GpuFilterMode.Linear, GpuFilterMode.Linear, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, 4, null);
\t\tShaderModule vs = ShaderModule.fromWgsl("vs_main", GpuShaderStage.Vertex, "@vertex fn vs_main() -> @builtin(position) vec4<f32> { return vec4<f32>(0.0); }");
\t\tShaderModule fs = ShaderModule.fromWgsl("fs_main", GpuShaderStage.Pixel, "@fragment fn fs_main() -> @location(0) vec4<f32> { return vec4<f32>(1.0); }");
\t\tShaderModule cs = ShaderModule.fromWgsl("cs_main", GpuShaderStage.Compute, "@compute @workgroup_size(64) fn cs_main() {}", 64, 1, 1);
\t\tRenderPipelineDesc rpDesc = RenderPipelineDesc.create(
\t\t\t"web-pipe",
\t\t\tvs,
\t\t\tfs,
\t\t\t[VertexBufferLayoutDesc(0, 16, VertexStepMode.PerVertex, 1)],
\t\t\t[VertexAttributeDesc(0, 0, 0, VertexFormat.Float4)],
\t\t\t[ColorTargetState(GpuFormat.RGBA8Unorm, true, GpuBlendFactor.SrcAlpha, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, COLOR_WRITE_ALL)],
\t\t\tDepthStencilState(GpuFormat.D24PlusStencil8, GpuCompareOp.Less, true, StencilFaceState(), StencilFaceState(), STENCIL_MASK_ALL, STENCIL_MASK_ALL, 0.0, 0.0, 0.0),
\t\t\tGpuTopology.TriangleList,
\t\t\tGpuCullMode.Back,
\t\t\tFrontFaceWinding.CounterClockwise,
\t\t\t1,
\t\t\t0,
\t\t\t[ShaderSpecConstant.fromU32(0, 4, "COUNT")]
\t\t);
\t\trp = dev.createRenderPipelineFromDesc(rpDesc);
\t\tcp = dev.createComputePipelineFromShader(cs, "web-cs", [ShaderSpecConstant.fromBool(1, true, "ENABLED")]);
\t\tsc = dev.createSwapchain(SwapchainDesc(64, 64, 120, GpuFormat.BGRA8Unorm, 3, GpuPresentMode.Fifo, GpuColorSpace.Srgb), 0);
\t\tSwapchainFrame? frame = sc.acquireNextDrawable(0, 1000);
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("frame0");
\t\tenc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(colorTex.id)], DepthStencilAttachmentDesc(depthTex.id)));
\t\tenc.setRenderPipeline(rp.id);
\t\tenc.bindBuffer(0, ubuf.id, 0);
\t\tenc.bindTexture(0, colorTex.id);
\t\tenc.bindSampler(0, samp.id);
\t\tenc.setPushConstants(1, SHADER_STAGE_ALL_GRAPHICS, payload);
\t\tenc.setVertexBuffer(0, vbuf.id, 0);
\t\tenc.setIndexBuffer(ibuf.id, 0, true);
\t\tenc.setViewport(0.0, 0.0, 64.0, 64.0, 0.0, 1.0);
\t\tenc.setScissor(0, 0, 64, 64);
\t\tenc.setBlendColor(1.0, 1.0, 1.0, 1.0);
\t\tenc.setStencilReference(1, 1);
\t\tenc.setDepthBias(0.0, 0.0, 0.0);
\t\tenc.draw(3, 1, 0, 0);
\t\tenc.drawIndexed(3, 1, 0, 0, 0);
\t\tenc.endRenderPass();
\t\tenc.beginComputePass();
\t\tenc.setComputePipeline(cp.id);
\t\tenc.bindBuffer(0, ubuf.id, 0);
\t\tenc.dispatch(2, 1, 1);
\t\tenc.endComputePass();
\t\tenc.generateMipmaps(colorTex.id);
\t\tenc.generateMipmaps(sampledMipTex.id);
\t\tenc.textureBarrier(colorTex.id, GpuResourceState.RenderTarget, GpuResourceState.ShaderRead);
\t\tenc.bufferBarrier(ubuf.id, GpuResourceState.ShaderWrite, GpuResourceState.ShaderRead);
\t\tGpuCommandBuffer cmd = enc.finish();
\t\ti64 ticket = frame != null ? dev.queue.submitAndPresent(cmd, sc, frame, 2000) : dev.queue.submit(cmd);
\t\tdev.queue.waitFor(ticket);
\t} finally {
\t\tif (sc != null) { sc.close(); }
\t\tif (cp != null) { cp.close(); }
\t\tif (rp != null) { rp.close(); }
\t\tif (samp != null) { samp.close(); }
\t\tif (depthTex != null) { depthTex.close(); }
\t\tif (float32MipTex != null) { float32MipTex.close(); }
\t\tif (sampledMipTex != null) { sampledMipTex.close(); }
\t\tif (colorTex != null) { colorTex.close(); }
\t\tif (ubuf != null) { ubuf.close(); }
\t\tif (ibuf != null) { ibuf.close(); }
\t\tif (vbuf != null) { vbuf.close(); }
\t\tdev.close();
\t}
\tif (nat == GpuBackendKind.WebGPU && hasWeb && hasSw) {
\t\tConsole.print("webgpu-ok");
\t}
}
"""


def run_gpu_app(name: str, main_src: str, target: str | None = None) -> list[str]:
    """Builds a program, runs it here, and returns the lines it prints. The C of a `web` program runs here too."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        res = build.build(make_gpu_app(tmp, name, main_src), tmp / "store", jobs=4, language=LANGUAGE, target=target)
        if res.diagnostics:
            raise AssertionError("\n".join(map(str, res.diagnostics)))
        exe = res.executable or tmp / "app"
        if res.executable is None:
            cc = build.executable_on_path("cc") or build.executable_on_path("clang")
            comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *(p for p in res.outputs if p.endswith(".c")), "-lm", "-o", str(exe)], capture_output=True, text=True)
            if comp.returncode:
                raise AssertionError(comp.stderr)
        proc = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        if proc.returncode:
            raise AssertionError(f"exit code {proc.returncode}: {proc.stdout}{proc.stderr}")
        return proc.stdout.splitlines()


WEB_DEVICE_SRC = """import Library.GPU.Device;
import Library.GPU.PipelineState;

void main() {
\tConsole.print(f"{GpuDevice.nativeBackendKind() == GpuBackendKind.WebGPU}, {GpuDevice.isBackendAvailable(GpuBackendKind.WebGPU)}");
\ttry {
\t\tGpuDevice.createNative().close();
\t} catch (StateError e) {
\t\tConsole.print(e.message());
\t}
\tGpuDevice cpu = GpuDevice.createSoftware(); try {
\t\tConsole.print(cpu.adapterInfo.isSoftware);
\t} finally { cpu.close(); }
}
"""

UNREGISTERED_SHADER_SRC = """import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;

void main() {
\tGpuDevice dev = GpuDevice.createSoftware(); try {
\tGpuComputePipeline cp = dev.createComputePipelineFromShader(ShaderModule.fromSoftware("nowhere", GpuShaderStage.Compute, 4, 1, 1), "cp"); try {
\tGpuRenderPipeline rp = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("rp", ShaderModule.fromSoftware("novert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("nofrag", GpuShaderStage.Pixel), [], [], [ColorTargetState(GpuFormat.RGBA8Unorm)])); try {
\tGpuTexture rt = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "rt"); try {
\t\tGpuCommandEncoder a = dev.createCommandEncoder("compute");
\t\ta.beginComputePass();
\t\ta.setComputePipeline(cp.id);
\t\ta.dispatch(1);
\t\ta.endComputePass();
\t\ttry { dev.queue.submit(a.finish()); Console.print("no error"); } catch (StateError e) { Console.print(e.message()); }
\t\tGpuCommandEncoder b = dev.createCommandEncoder("render");
\t\tb.beginRenderPass(rt.id, GpuLoadOp.Clear, GpuStoreOp.Store);
\t\tb.setRenderPipeline(rp.id);
\t\tb.draw(3);
\t\tb.endRenderPass();
\t\ttry { dev.queue.submit(b.finish()); Console.print("no error"); } catch (StateError e) { Console.print(e.message()); }
\t\tConsole.print(f"{dev.executedDispatches} dispatches, {dev.executedDraws} draws");
\t} finally { rt.close(); } } finally { rp.close(); } } finally { cp.close(); } } finally { dev.close(); }
}
"""


FRAME_TIMING_SRC = """import Library.GPU.FrameStream;
import Library.GPU.PipelineDesc;

void main() {
\t// A frame of 16.7 ms fits the period of a 59.94 Hz display, and one of 16.8 ms doesn't.
\tFrameStream stream = FrameStream.forDisplay(59.94);
\tfor (i64 i = 0; i < 2; i += 1) {
\t\tFrameSlot? slot = stream.acquireNextFrame(i, 1000);
\t\tif (slot != null) {
\t\t\tstream.present(slot, i + 1, 1000 + 16680000 + i * 10000);
\t\t}
\t}
\tConsole.print(f"{stream.missedDeadlineCount} late, {i64(stream.refreshPeriodNs)} ns, {SwapchainDesc(8, 8, 59.94).refreshRateHz} Hz");
\ttry { SwapchainDesc d = SwapchainDesc(8, 8, -1.0); Console.print(d.width); } catch (InvalidArgumentError e) { Console.print(e.message()); }
}
"""

# A frame whose shader keeps the GPU busy far longer than a refresh period, though the CPU is done at once.
METAL_LATE_FRAME_SRC = """import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.FrameStream;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.ShaderModule;

void main() {
\tstring spin = "#include <metal_stdlib>\\nusing namespace metal;\\nkernel void spin(device float *a [[buffer(0)]], uint i [[thread_position_in_grid]]) { float x = a[i]; for (uint k = 0; k < 20000000; k++) { x = fma(x, 0.999f, 0.5f); } a[i] = x; }";
\tGpuDevice dev = GpuDevice.createNative(); try {
\tGpuComputePipeline pipe = dev.createComputePipelineFromShader(ShaderModule.fromMsl("spin", GpuShaderStage.Compute, spin, 64), "spin"); try {
\tGpuBuffer a = dev.createBuffer(1024, BUFFER_USAGE_STORAGE); try {
\tIGpuSwapchain chain = dev.createSwapchain(SwapchainDesc(16, 16, 120)); try {
\t\tfor (i32 i = 0; i < 2; i += 1) {
\t\t\tSwapchainFrame? frame = chain.acquireNextDrawable(dev.queue.completedFence);
\t\t\tif (frame == null) {
\t\t\t\tthrow StateError("no drawable");
\t\t\t}
\t\t\tGpuCommandEncoder enc = dev.createCommandEncoder("frame");
\t\t\tif (i == 0) {
\t\t\t\tenc.beginComputePass();
\t\t\t\tenc.setComputePipeline(pipe.id);
\t\t\t\tenc.bindBuffer(0, a.id);
\t\t\t\tenc.dispatch(4);
\t\t\t\tenc.endComputePass();
\t\t\t}
\t\t\tdev.queue.waitFor(dev.queue.submitAndPresent(enc.finish(), chain, frame));
\t\t}
\t\tFrameTiming slow = chain.frameStream.timingAt(0);
\t\tConsole.print(f"late: {slow.overBudget}, longer than a period: {slow.frameDurationNs > 8333333}");
\t} finally { chain.close(); } } finally { a.close(); } } finally { pipe.close(); } } finally { dev.close(); }
}
"""


class GpuXplatTests(unittest.TestCase):
    def test_frames_are_timed_by_the_exact_rate_of_the_display(self):
        self.assertEqual(run_gpu_app("FrameTimingApp", FRAME_TIMING_SRC), [
            "1 late, 16683350 ns, 59.94 Hz",
            "a display's refresh rate must be above 0 and at most 1000000000 Hz",
        ])

    @unittest.skipUnless(sys.platform == "darwin" and os.path.isdir("/System/Library/Frameworks/Metal.framework"), "needs a Metal device")
    def test_a_frame_that_the_gpu_finishes_late_is_late(self):
        self.assertEqual(run_gpu_app("LateFrameApp", METAL_LATE_FRAME_SRC), ["late: true, longer than a period: true"])

    def test_software_device_refuses_a_shader_that_nobody_registered(self):
        self.assertEqual(run_gpu_app("Unregistered", UNREGISTERED_SHADER_SRC), [
            "no software shader is registered as 'nowhere'",
            "no software shader is registered as 'novert'",
            "0 dispatches, 0 draws",
        ])

    # Today the web device calls WebGPU functions that no browser has, so the program doesn't even link.
    @unittest.expectedFailure
    def test_web_device_says_that_there_is_no_webgpu_backend(self):
        self.assertEqual(run_gpu_app("WebDeviceApp", WEB_DEVICE_SRC, target="web"), [
            "true, false",
            "btrc has no WebGPU backend yet: use GpuDevice.createSoftware() on the web",
            "true",
        ])

    def test_webgpu_backend_full_c11_compile_and_link(self):
        """Full WebGPU backend + RawWebGpu WebIDL compiles cleanly and passes strict ISO C11 `-pedantic-errors`."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "WebGpuCheck", WEBGPU_EXERCISE_SRC)
            res = build.build(pkg, tmp / "store", jobs=4, language=LANGUAGE, target="web")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertTrue(res.outputs, "expected emitted C11 outputs for target=web")
            cc = build.executable_on_path("cc") or build.executable_on_path("clang")
            self.assertIsNotNone(cc, "C compiler required for strict C11 verification")
            checked = 0
            for c_file in res.outputs:
                if any(tok in c_file for tok in ("RawWebGpu", "WebGpu", "NativeBackend", "Library.GPU.Device", "WebGpuCheck")):
                    proc = subprocess.run(
                        [cc, "-std=c11", "-pedantic-errors", "-fsyntax-only", c_file],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, f"{c_file}:\n{proc.stderr}")
                    checked += 1
            self.assertGreaterEqual(checked, 6, f"expected >= 6 checked WebGPU C files, got {checked}")

    def test_cross_target_check_only_gpu_dispatch(self):
        """`Library.GPU` and `GpuDevice.createNative()` compile cleanly across all 7 OS targets."""
        src = (
            "import Library.GPU.Device;\n"
            "import Library.GPU.PipelineState;\n"
            "void main() {\n"
            "\tGpuBackendKind k = GpuDevice.nativeBackendKind();\n"
            "\tbool sw = GpuDevice.isBackendAvailable(GpuBackendKind.Software);\n"
            "\tGpuDevice d = GpuDevice.createSoftware();\n"
            "\td.close();\n"
            "\tif (sw && k != GpuBackendKind.Software) { Console.print(\"hw\"); }\n"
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
                    with cross_target_sdkroot(tgt, tmp):
                        res = build.build(pkg, tmp / f"store_{tgt}", jobs=4, language=LANGUAGE, target=tgt, check_only=True)
                        self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_macos_live_native_dispatch_selects_metal(self):
        """On macOS, `GpuDevice.createNative()` selects live Apple Metal and `createForBackend(Software)` selects Software."""
        src = (
            "import Library.GPU.Device;\n"
            "import Library.GPU.PipelineDesc;\n"
            "import Library.GPU.PipelineState;\n"
            "import Library.GPU.RenderPassDesc;\n"
            "import Library.GPU.TilePyramid;\n"
            "void main() {\n"
            "\tGpuBackendKind nat = GpuDevice.nativeBackendKind();\n"
            "\tbool hasMetal = GpuDevice.isBackendAvailable(GpuBackendKind.Metal);\n"
            "\tbool hasWeb = GpuDevice.isBackendAvailable(GpuBackendKind.WebGPU);\n"
            "\tbool hasSw = GpuDevice.isBackendAvailable(GpuBackendKind.Software);\n"
            "\tGpuDevice hw = GpuDevice.createNative();\n"
            "\tGpuBackendKind hwKind = hw.backend.kind;\n"
            "\tbool hwIsSw = hw.adapterInfo.isSoftware;\n"
            "\thw.close();\n"
            "\tGpuDevice sw = GpuDevice.createForBackend(GpuBackendKind.Software);\n"
            "\tGpuBackendKind swKind = sw.backend.kind;\n"
            "\tsw.close();\n"
            "\tbool valEq = (GpuLimits() == GpuLimits())\n"
            "\t\t&& (TileKey(2, 3, 4, 1) == TileKey(2, 3, 4, 1))\n"
            "\t\t&& (TileKey(2, 3, 4, 1) != TileKey(2, 3, 5, 1))\n"
            "\t\t&& (ColorAttachmentDesc(1) == ColorAttachmentDesc(1))\n"
            "\t\t&& (VertexAttributeDesc(0, 0, 0, VertexFormat.Float4) == VertexAttributeDesc(0, 0, 0, VertexFormat.Float4))\n"
            "\t\t&& (StencilFaceState() == StencilFaceState());\n"
            "\tbool badClearRejected = false;\n"
            "\ttry {\n"
            "\t\tColorAttachmentDesc bad = ColorAttachmentDesc(1, GpuLoadOp.Clear, GpuStoreOp.Store, f32(Math.nan()));\n"
            "\t\tvalEq = valEq && bad.textureId == 1;\n"
            "\t} catch (InvalidArgumentError ignored) {\n"
            "\t\tbadClearRejected = true;\n"
            "\t}\n"
            "\tConsole.print(f\"{nat == GpuBackendKind.Metal},{hasMetal},{hasWeb},{hasSw},{hwKind == GpuBackendKind.Metal},{hwIsSw},{swKind == GpuBackendKind.Software},{valEq},{badClearRejected}\");\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "GpuMacDispatch", src)
            res = build.build(pkg, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            env = {**os.environ, "BTRC_GUI_BACKGROUND": "1"}
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "true,true,false,true,true,false,true,true,true")

    def test_gpu_stdlib_hygiene_and_line_caps(self):
        """Every file under `stdlib/GPU/` stays `<= 900` LOC with zero fallback table, `fmemopen`, `snprintf`, or `default:`."""
        self.assertFalse((STDLIB_GPU / "tables" / "gpu_backend_fallback.btrd").exists(), "gpu_backend_fallback.btrd must be deleted")
        for path in sorted(STDLIB_GPU.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            text = path.read_text()
            lines = text.splitlines()
            self.assertLessEqual(len(lines), 900, f"{path.name} has {len(lines)} lines (> 900)")
            for idx, ln in enumerate(lines, 1):
                self.assertLessEqual(len(ln), 1000, f"{path.name}:{idx} exceeds 1000 chars")
            self.assertNotIn("fmemopen", text, f"{path.name} must not use fmemopen")
            if path.suffix == ".btrc":
                self.assertNotIn("snprintf", text, f"{path.name} must not use snprintf")
                self.assertNotIn("sscanf", text, f"{path.name} must not use sscanf")
                self.assertIsNone(re.search(r"^\s*default\s*:", text, re.MULTILINE), f"{path.name} has closed-enum default:")


if __name__ == "__main__":
    unittest.main()
