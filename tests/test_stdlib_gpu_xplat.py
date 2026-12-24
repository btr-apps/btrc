"""Cross-platform `Library.GPU` backend compilation, C11 syntax verification, SDKROOT helper, and dispatch tests."""

from __future__ import annotations

import contextlib
import glob
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from manifests import manifest  # noqa: E402

LANGUAGE = ROOT / "spec"
STDLIB_GPU = ROOT / "stdlib" / "GPU"

# The declarations that the CUDA backend uses, in the form of CUDA 13's `cuda.h`: a plain name is a macro for the newest
# version of its function, and the older versions only show to NVIDIA's own code.
CUDA_H = """#ifndef BTRC_CUDA_H
#define BTRC_CUDA_H
#include <stddef.h>
#include <stdint.h>
#if defined(__CUDA_API_VERSION_INTERNAL) || defined(CUDA_API_PER_THREAD_DEFAULT_STREAM)
#define __CUDA_API_PER_THREAD_DEFAULT_STREAM
#define __CUDA_API_PTSZ(api) api ## _ptsz
#else
#define __CUDA_API_PTSZ(api) api
#endif
#define cuDeviceTotalMem cuDeviceTotalMem_v2
#define cuCtxCreate cuCtxCreate_v4
#define cuCtxDestroy cuCtxDestroy_v2
#define cuMemAlloc cuMemAlloc_v2
#define cuMemFree cuMemFree_v2
#define cuMemAllocHost cuMemAllocHost_v2
#if defined(__CUDA_API_PER_THREAD_DEFAULT_STREAM)
#define cuMemcpyAsync __CUDA_API_PTSZ(cuMemcpyAsync)
#define cuStreamSynchronize __CUDA_API_PTSZ(cuStreamSynchronize)
#define cuEventRecord __CUDA_API_PTSZ(cuEventRecord)
#define cuLaunchKernel __CUDA_API_PTSZ(cuLaunchKernel)
#endif
#ifdef _WIN32
#define CUDAAPI __stdcall
#else
#define CUDAAPI
#endif
#if defined(_WIN64) || defined(__LP64__)
typedef unsigned long long CUdeviceptr_v2;
#else
typedef unsigned int CUdeviceptr_v2;
#endif
typedef CUdeviceptr_v2 CUdeviceptr;
typedef int CUdevice_v1;
typedef CUdevice_v1 CUdevice;
typedef struct CUctx_st *CUcontext;
typedef struct CUmod_st *CUmodule;
typedef struct CUfunc_st *CUfunction;
typedef struct CUstream_st *CUstream;
typedef struct CUevent_st *CUevent;
typedef enum CUdevice_attribute_enum { CU_DEVICE_ATTRIBUTE_MAX_THREADS_PER_BLOCK = 1, CU_DEVICE_ATTRIBUTE_MAX_BLOCK_DIM_X = 2, CU_DEVICE_ATTRIBUTE_MAX_GRID_DIM_Z = 7 } CUdevice_attribute;
typedef struct CUexecAffinityParam_st CUexecAffinityParam;
typedef struct CUctxCigParam_st CUctxCigParam;
typedef struct CUctxCreateParams_st {
    CUexecAffinityParam *execAffinityParams;
    int numExecAffinityParams;
    CUctxCigParam *cigParams;
} CUctxCreateParams;
typedef enum cudaError_enum { CUDA_SUCCESS = 0, CUDA_ERROR_INVALID_VALUE = 1, CUDA_ERROR_NOT_READY = 600 } CUresult;
CUresult CUDAAPI cuInit(unsigned int Flags);
CUresult CUDAAPI cuDeviceGet(CUdevice *device, int ordinal);
CUresult CUDAAPI cuDeviceGetName(char *name, int len, CUdevice dev);
CUresult CUDAAPI cuDeviceGetAttribute(int *pi, CUdevice_attribute attrib, CUdevice dev);
CUresult CUDAAPI cuDeviceTotalMem(size_t *bytes, CUdevice dev);
CUresult CUDAAPI cuCtxCreate(CUcontext *pctx, CUctxCreateParams *ctxCreateParams, unsigned int flags, CUdevice dev);
CUresult CUDAAPI cuCtxDestroy(CUcontext ctx);
CUresult CUDAAPI cuCtxSetCurrent(CUcontext ctx);
CUresult CUDAAPI cuMemAlloc(CUdeviceptr *dptr, size_t bytesize);
CUresult CUDAAPI cuMemFree(CUdeviceptr dptr);
CUresult CUDAAPI cuMemAllocHost(void **pp, size_t bytesize);
CUresult CUDAAPI cuMemFreeHost(void *p);
CUresult CUDAAPI cuMemcpyAsync(CUdeviceptr dst, CUdeviceptr src, size_t ByteCount, CUstream hStream);
CUresult CUDAAPI cuModuleLoadData(CUmodule *module, const void *image);
CUresult CUDAAPI cuModuleUnload(CUmodule hmod);
CUresult CUDAAPI cuModuleGetFunction(CUfunction *hfunc, CUmodule hmod, const char *name);
CUresult CUDAAPI cuFuncGetParamCount(CUfunction func, size_t *paramCount);
CUresult CUDAAPI cuFuncGetParamInfo(CUfunction func, size_t paramIndex, size_t *paramOffset, size_t *paramSize);
CUresult CUDAAPI cuLaunchKernel(CUfunction f, unsigned int gridDimX, unsigned int gridDimY, unsigned int gridDimZ, unsigned int blockDimX, unsigned int blockDimY, unsigned int blockDimZ, unsigned int sharedMemBytes, CUstream hStream, void **kernelParams, void **extra);
CUresult CUDAAPI cuStreamCreate(CUstream *phStream, unsigned int Flags);
CUresult CUDAAPI cuStreamSynchronize(CUstream hStream);
CUresult CUDAAPI cuEventCreate(CUevent *phEvent, unsigned int Flags);
CUresult CUDAAPI cuEventRecord(CUevent hEvent, CUstream hStream);
CUresult CUDAAPI cuEventQuery(CUevent hEvent);
CUresult CUDAAPI cuEventSynchronize(CUevent hEvent);
#if defined(__CUDA_API_VERSION_INTERNAL)
#undef cuCtxCreate
#undef cuDeviceTotalMem
CUresult CUDAAPI cuCtxCreate_v2(CUcontext *pctx, unsigned int flags, CUdevice dev);
CUresult CUDAAPI cuDeviceTotalMem_v2(size_t *bytes, CUdevice dev);
#endif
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
                if item.name in ("vulkan", "vk_video", "cuda.h"):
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
    """The folder of a 64-bit glibc Vulkan loader that programs on this computer can link."""
    for hit in ["/usr/lib/libvulkan.so", "/usr/lib/x86_64-linux-gnu/libvulkan.so", *sorted(glob.glob("/nix/store/*-vulkan-loader-*/lib/libvulkan.so"), reverse=True)]:
        lib = Path(hit)
        if lib.is_file():
            data = lib.read_bytes()
            if data[:5] == b"\x7fELF\x02" and b"libc.so.6\0" in data:
                return lib.parent
    return None


def musl_headers(tmp: Path) -> Path:
    """An `SDKROOT` with musl's and Linux's own headers, which Zig carries, and nobody else's."""
    zig = find_zig_bin()
    if zig is None:
        raise unittest.SkipTest("found no zig, which carries musl's headers")
    inc = tmp / "musl" / "usr" / "include"
    for part in ("any-linux-any", "x86-linux-any", "generic-musl", "x86_64-linux-musl"):
        folder = zig.parents[1] / "lib" / "zig" / "libc" / "include" / part
        for header in filter(Path.is_file, folder.rglob("*")):
            own = inc / header.relative_to(folder)
            own.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(header, own)
    return tmp / "musl"


def make_gpu_app(tmp: Path, name: str, main_src: str) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath((ROOT / "stdlib" / "Core").resolve(), pkg)
    rel_geometry = os.path.relpath((ROOT / "stdlib" / "Geometry").resolve(), pkg)
    rel_sys = os.path.relpath((ROOT / "stdlib" / "System").resolve(), pkg)
    rel_gpu = os.path.relpath(STDLIB_GPU.resolve(), pkg)
    (pkg / "btrc.toml").write_text(manifest(name, folders={"Library.Core": rel_core, "Library.Geometry": rel_geometry, "Library.System": rel_sys, "Library.GPU": rel_gpu}))
    (pkg / "Main.btrc").write_text(main_src)
    return pkg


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
import Library.GPU.NativeDevice;
import Library.GPU.PipelineState;

void main() {
\tConsole.print(f"{nativeBackendKind() == GpuBackendKind.WebGPU}, {isBackendAvailable(GpuBackendKind.WebGPU)}");
\ttry {
\t\topenNativeDevice().close();
\t} catch (StateError e) {
\t\tConsole.print(e.message());
\t}
\tGpuDevice cpu = GpuDevice.createSoftware(); try {
\t\tConsole.print(cpu.adapterInfo.isSoftware);
\t} finally { cpu.close(); }
}
"""

SOFTWARE_ONLY_SRC = """import Library.GPU.Device;

void main() {
\tGpuDevice cpu = GpuDevice.createSoftware(); try {
\t\tConsole.print(f"on {cpu.adapterInfo.name}");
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
\tGpuRenderPipeline rp = dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("novert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("nofrag", GpuShaderStage.Pixel), label = "rp")); try {
\tGpuTexture rt = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "rt"); try {
\t\tGpuCommandEncoder a = dev.createCommandEncoder("compute");
\t\ta.beginComputePass();
\t\ta.setComputePipeline(cp.id);
\t\ta.dispatch(1);
\t\ta.endComputePass();
\t\ttry { dev.queue.submit(a.finish()); Console.print("no error"); } catch (StateError e) { Console.print(e.message()); }
\t\tGpuCommandEncoder b = dev.createCommandEncoder("render");
\t\tb.beginRenderPass(ColorAttachmentDesc(rt.id));
\t\tb.setRenderPipeline(rp.id);
\t\tb.draw(3);
\t\tb.endRenderPass();
\t\ttry { dev.queue.submit(b.finish()); Console.print("no error"); } catch (StateError e) { Console.print(e.message()); }
\t\tConsole.print(f"{dev.executed.dispatches} dispatches, {dev.executed.draws} draws");
\t} finally { rt.close(); } } finally { rp.close(); } } finally { cp.close(); } } finally { dev.close(); }
}
"""


FRAME_TIMING_SRC = """import Library.GPU.Device;
import Library.GPU.FrameStream;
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
\tGpuDevice dev = GpuDevice.createSoftware(); try {
\t\ttry { dev.createSwapchain(SwapchainDesc(8, 8, -1.0)).close(); } catch (InvalidArgumentError e) { Console.print(e.message()); }
\t} finally { dev.close(); }
}
"""

# A frame whose shader keeps the GPU busy far longer than a refresh period, though the CPU is done at once.
METAL_LATE_FRAME_SRC = """import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.FrameStream;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.ShaderModule;

void main() {
\tstring spin = "#include <metal_stdlib>\\nusing namespace metal;\\nkernel void spin(device float *a [[buffer(0)]], uint i [[thread_position_in_grid]]) { float x = a[i]; for (uint k = 0; k < 20000000; k++) { x = fma(x, 0.999f, 0.5f); } a[i] = x; }";
\tGpuDevice dev = openNativeDevice(); try {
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


# Data goes to the GPU and back through rings of GPU memory: the lines are the same on every device.
GPU_MEMORY_SRC = """import Library.Core.Concurrency.JobQueue;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineState;
import Library.GPU.ReadbackRing;
import Library.GPU.TilePyramid;
import Library.GPU.TileStore;
import Library.GPU.UploadRing;

MemoryRange<u8> filled(i64 length, u8 first) {
\tMemoryRange<u8> out = MemoryRange.allocate<u8>(length);
\tfor (i64 i = 0; i < length; i += 1) { out[i] = u8((i64(first) + i) & 255); }
\treturn out;
}

void buffers(GpuDevice dev) {
\tUploadRing up = UploadRing.forDevice(dev, 4096, 1024, 2, 8);
\tReadbackRing back = ReadbackRing.forDevice(dev, 2, 64);
\tMemoryRange<u8> got = MemoryRange.allocate<u8>(64);
\tGpuBuffer dst = dev.createBuffer(64, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("buffers");
\t\tup.beginFrame();
\t\tbool sent = up.uploadToBuffer(enc, dst, 16, filled(32, 5));
\t\ti64 ticket = back.requestCopy(enc, dst, 20, 8, 7) || 0;
\t\tbool early = back.isReady(ticket, I64_MAX) || back.pollNextReady(I64_MAX, got) != null;
\t\ti64 fence = dev.queue.submit(enc.finish());
\t\tup.endFrame(fence);
\t\tback.submitted(fence);
\t\tbool tooSoon = back.isReady(ticket, fence - 1);
\t\tdev.queue.waitFor(fence);
\t\tvar (gotTicket, tag, len) = back.pollNextReady(dev.queue.completedFence, got) || (0, 0, 0);
\t\tConsole.print(f"{sent} {early} {tooSoon} {gotTicket == ticket} {tag} {len} {got[0]} {got[7]} {back.activeCount}");
\t\tup.retireFrame(dev.queue.completedFence);
\t\tConsole.print(f"{up.usedBytes} bytes in use, {up.buffer != null}");
\t} finally { dst.close(); }
}

void tiles(GpuDevice dev) {
\tJobGroup jobs = JobGroup(1, 4);
\t// Devices pad rows to different lengths. A frame has room for a small and a full tile, and a byte too little for one more.
\ti64 row = dev.limits.textureRowPitchAlignment;
\ti64 smallTile = (8 + row - 1) / row * row * 2;
\ti64 fullTile = (32 + row - 1) / row * row * 8;
\tTileStore store = TileStore(dev, 8, 8, GpuFormat.RGBA8Unorm, 4, smallTile + 2 * fullTile - 1, 2); try {
\tTilePyramidCache cache = TilePyramidCache.inStore(store, 65536, 65536, jobs); try {
\t\tTileKey a = TileKey(0, 1, 2, 3);
\t\tTileKey b = TileKey(0, 1, 2, 4);
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("tiles");
\t\tcache.beginFrame();
\t\tbool low = cache.refineTileSync(a, TileLodState.LowRes, filled(16, 1), enc);
\t\tbool full = cache.refineTileSync(b, TileLodState.FullRes, filled(256, 9), enc);
\t\tbool noRoom = cache.refineTileSync(a, TileLodState.FullRes, filled(256, 2), enc);
\t\ti64 fence = dev.queue.submit(enc.finish());
\t\tstore.endFrame(fence);
\t\tConsole.print(f"{low} {full} {noRoom}");
\t\tTileEntry? ta = cache.tile(a);
\t\tTileEntry? tb = cache.tile(b);
\t\tif (ta != null && tb != null) {
\t\t\tMemoryRange<u8> pa = store.texture.readMipBytes(ta.mipLevel, i32(ta.slotIndex));
\t\t\tMemoryRange<u8> pb = store.texture.readMipBytes(tb.mipLevel, i32(tb.slotIndex));
\t\t\ti64 pitch = pb.length / 8;
\t\t\tConsole.print(f"mip {ta.mipLevel} {pa[0]} {pa[7]}, mip {tb.mipLevel} {pb[0]} {pb[pitch * 7 + 31]}, {ta.pixels.length} and {tb.pixels.length} bytes on the CPU, {tb.byteSize} for the budget");
\t\t}
\t\t// A later frame has room again once the GPU has finished the first.
\t\tdev.queue.waitFor(fence);
\t\tGpuCommandEncoder next = dev.createCommandEncoder("next");
\t\tConsole.print(cache.refineTileSync(a, TileLodState.FullRes, filled(256, 2), next));
\t\tstore.endFrame(dev.queue.submit(next.finish()));
\t} finally { cache.close(); } } finally { store.close(); }
}

void main() {
\tGpuDevice cpu = GpuDevice.createSoftware(); try { buffers(cpu); tiles(cpu); } finally { cpu.close(); }
\tif (isBackendAvailable(nativeBackendKind())) {
\t\tGpuDevice gpu = openNativeDevice(); try { buffers(gpu); tiles(gpu); } finally { gpu.close(); }
\t}
}
"""
GPU_MEMORY_LINES = [
    "true false false true 7 8 9 16 0",
    "0 bytes in use, true",
    "true true false",
    "mip 2 1 8, mip 0 9 8, 0 and 0 bytes on the CPU, 256 for the budget",
    "true",
]

# Reads a buffer that the GPU has finished with while a much longer submission still runs.
METAL_READ_SRC = """import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineState;
import Library.GPU.ShaderModule;

void main() {
\tstring spin = "#include <metal_stdlib>\\nusing namespace metal;\\nkernel void spin(device float *a [[buffer(0)]], uint i [[thread_position_in_grid]]) { float x = a[i]; for (uint k = 0; k < 20000000; k++) { x = fma(x, 0.999f, 0.5f); } a[i] = x; }";
\tGpuDevice dev = openNativeDevice(); try {
\tGpuComputePipeline pipe = dev.createComputePipelineFromShader(ShaderModule.fromMsl("spin", GpuShaderStage.Compute, spin, 64), "spin"); try {
\tGpuBuffer busy = dev.createBuffer(1024, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC); try {
\tGpuBuffer done = dev.createBuffer(64, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ); try {
\t\tGpuCommandEncoder copy = dev.createCommandEncoder("copy");
\t\tcopy.copyBufferToBuffer(busy.id, 0, done.id, 0, 64);
\t\tdev.queue.waitFor(dev.queue.submit(copy.finish()));
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("spin");
\t\tenc.beginComputePass();
\t\tenc.setComputePipeline(pipe.id);
\t\tenc.bindBuffer(0, busy.id);
\t\tenc.dispatch(4);
\t\tenc.endComputePass();
\t\ti64 later = dev.queue.submit(enc.finish());
\t\ti64 read = done.readBytes(0, 64).length;
\t\tConsole.print(f"{read} bytes, still running: {dev.queue.poll() < later}");
\t\tbusy.readBytes(0, 4);
\t\tConsole.print(f"still running: {dev.queue.poll() < later}");
\t} finally { done.close(); } } finally { busy.close(); } } finally { pipe.close(); } } finally { dev.close(); }
}
"""


# What 20 frames allocate once every ring has been filled. `readings` counts how often a frame reads the clock.
FRAME_COUNT_SRC = """
void recordFrame(GpuCommandEncoder enc, GpuCommandBuffer cmd, GpuComputePipeline mix, GpuRenderPipeline? draw, GpuBuffer a, GpuBuffer b, GpuTexture? depth, Handle<GpuTexture> target, MemoryRange<u8> word, MemoryRange<u8> tint) {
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
i64 countFrames(GpuDevice dev, ShaderModule compute, GpuRenderPipeline? draw, GpuTexture? depth, IGpuSwapchain? chain, i64 readings) {
\tGpuComputePipeline mix = dev.createComputePipelineFromShader(compute, "count"); try {
\tGpuBuffer a = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {
\tGpuBuffer b = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
\t\tMemoryRange<u8> bytes = MemoryRange.allocate<u8>(96);
\t\tMemoryRange<u8> word = MemoryRange.allocate<u8>(4);
\t\tMemoryRange<u8> tint = MemoryRange.allocate<u8>(16);
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("frame");
\t\tGpuCommandBuffer cmd = GpuCommandBuffer.empty("frame");
\t\t// Reading the clock makes an object until the clock on the system branch, which returns a value, is merged.
\t\tClock.monotonicNanos();
\t\ti64 before = Runtime.allocationCount();
\t\tClock.monotonicNanos();
\t\ti64 clock = Runtime.allocationCount() - before;
\t\tfor (i32 f = 0; f < 40; f += 1) {
\t\t\tif (f == 20) {
\t\t\t\tbefore = Runtime.allocationCount();
\t\t\t}
\t\t\tSwapchainFrame? frame = chain == null ? null : chain.acquireNextDrawable(dev.queue.poll());
\t\t\ta.writeBytes(0, bytes);
\t\t\trecordFrame(enc, cmd, mix, draw, a, b, depth, frame == null ? Handle<GpuTexture>() : frame.textureId, word, tint);
\t\t\ti64 ticket = frame == null || chain == null ? dev.queue.submit(cmd) : dev.queue.submitAndPresent(cmd, chain, frame);
\t\t\t// The first frames overlap on the GPU and fill the rings. The counted ones each end before the next.
\t\t\tdev.queue.waitFor(f < 19 ? Math.max(ticket - 2, 0) : ticket);
\t\t}
\t\treturn Runtime.allocationCount() - before - 20 * readings * clock;
\t} finally { b.close(); } } finally { a.close(); } } finally { mix.close(); }
}

i64 countDrawnFrames(GpuDevice dev, ShaderModule compute, ShaderModule vert, ShaderModule frag, i64 readings) {
\tGpuRenderPipeline draw = dev.createRenderPipeline(RenderPipelineDesc(vert, frag, colorTargets = [ColorTargetState(GpuFormat.BGRA8Unorm)], depthStencil = DepthStencilState(GpuFormat.D32Float, depthWrite = true), label = "count")); try {
\tGpuTexture depth = dev.createTexture(64, 48, GpuFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET); try {
\tIGpuSwapchain chain = dev.createSwapchain(SwapchainDesc(64, 48, 60.0)); try {
\t\treturn countFrames(dev, compute, draw, depth, chain, readings);
\t} finally { chain.close(); } } finally { depth.close(); } } finally { draw.close(); }
}
"""

ALLOCATIONS_SRC = """import Library.Core.Memory.Runtime;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.Core.Collections.Handle;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;
import Library.Geometry.Rect;
import Library.Core.Time.Clock;
""" + FRAME_COUNT_SRC + """
i64 onSoftware() {
\tSoftwareGpuBackend sw = SoftwareGpuBackend();
\tsw.registerVertexShader("vert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => { out.position = inp.readBufferF32x4(0, i64(inp.vertexId) * 16); });
\tsw.registerPixelShader("frag", (SoftwareFragmentInput inp) => { inp.emit(inp.readBufferF32x4(0, 0)); });
\tsw.registerComputeShader("mix", (SoftwareComputeContext c) => { c.writeBufferU32(1, i64(c.globalIdX) * 4, c.readBufferU32(0, i64(c.globalIdX) * 4) * 3 + c.readBufferU32(2, 0)); });
\tGpuDevice dev = GpuDevice.create(sw, GpuAdapterInfo("software", "btrc", GpuBackendKind.Software, true, true, GpuLimits())); try {
\t\treturn countDrawnFrames(dev, ShaderModule.fromSoftware("mix", GpuShaderStage.Compute, 64), ShaderModule.fromSoftware("vert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("frag", GpuShaderStage.Pixel), 3);
\t} finally { dev.close(); }
}

i64 onMetal() {
\tstring msl = "#include <metal_stdlib>\\nusing namespace metal;\\nvertex float4 vert(uint id [[vertex_id]], device const float4 *v [[buffer(0)]]) { return v[id]; }\\nfragment float4 frag(constant float4 &t [[buffer(0)]]) { return t; }\\nkernel void mix_(device const uint *a [[buffer(0)]], device uint *b [[buffer(1)]], constant uint &n [[buffer(2)]], uint i [[thread_position_in_grid]]) { b[i] = a[i] * 3 + n; }\\n";
\tGpuDevice dev = openNativeDevice(); try {
\t\treturn countDrawnFrames(dev, ShaderModule.fromMsl("mix_", GpuShaderStage.Compute, msl, 64), ShaderModule.fromMsl("vert", GpuShaderStage.Vertex, msl), ShaderModule.fromMsl("frag", GpuShaderStage.Pixel, msl), 3);
\t} finally { dev.close(); }
}

void main() {
\tConsole.print(f"software {onSoftware()}");
\tif (isBackendAvailable(nativeBackendKind())) {
\t\tConsole.print(f"metal {onMetal()}");
\t}
}
"""

# What Metal returns new to a frame, each in an object of its own.
METAL_FRAME_OBJECTS = (
    "autorelease pool of the acquire", "autorelease pool of the submission", "drawable", "texture of the drawable",
    "command buffer", "compute encoder", "render encoder", "blit encoder",
)


class GpuXplatTests(unittest.TestCase):
    def test_frames_are_timed_by_the_exact_rate_of_the_display(self):
        self.assertEqual(run_gpu_app("FrameTimingApp", FRAME_TIMING_SRC), [
            "1 late, 16683350 ns, 59.94 Hz",
            "a display's refresh rate must be above 0 and at most 1000000000 Hz",
        ])

    @unittest.skipUnless(sys.platform == "darwin" and os.path.isdir("/System/Library/Frameworks/Metal.framework"), "needs a Metal device")
    def test_a_frame_that_the_gpu_finishes_late_is_late(self):
        self.assertEqual(run_gpu_app("LateFrameApp", METAL_LATE_FRAME_SRC), ["late: true, longer than a period: true"])

    def test_uploads_tiles_and_readbacks_go_through_gpu_memory(self):
        native = sys.platform == "darwin" and os.path.isdir("/System/Library/Frameworks/Metal.framework")
        target = None if native else "web"
        self.assertEqual(run_gpu_app("GpuMemoryApp", GPU_MEMORY_SRC, target), GPU_MEMORY_LINES * (2 if native else 1))

    @unittest.skipUnless(sys.platform == "darwin" and os.path.isdir("/System/Library/Frameworks/Metal.framework"), "needs a Metal device")
    def test_reading_a_finished_buffer_does_not_wait_for_later_work(self):
        self.assertEqual(run_gpu_app("MetalReadApp", METAL_READ_SRC), ["64 bytes, still running: true", "still running: false"])

    def test_software_device_refuses_a_shader_that_nobody_registered(self):
        self.assertEqual(run_gpu_app("Unregistered", UNREGISTERED_SHADER_SRC), [
            "no shader is registered as 'nowhere' (command 2, dispatch)",
            "no shader is registered as 'novert' (command 2, draw)",
            "0 dispatches, 0 draws",
        ])

    def test_web_device_says_that_there_is_no_webgpu_backend(self):
        self.assertEqual(run_gpu_app("WebDeviceApp", WEB_DEVICE_SRC, target="web"), [
            "true, false",
            "btrc has no WebGPU backend yet: use GpuDevice.createSoftware() on the web",
            "true",
        ])

    def test_a_program_with_only_the_software_device_needs_no_vulkan(self):
        """It builds with musl's headers and no `vulkan` folder, and links without `libvulkan`."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sdk = musl_headers(tmp)
            self.assertFalse((sdk / "usr" / "include" / "vulkan").exists())
            # A compiler that refuses every program makes a build on Linux write its C and link nothing, as on other systems.
            with mock.patch.dict(os.environ, {"SDKROOT": str(sdk), "BTRC_CC": build.executable_on_path("false")}):
                res = build.build(make_gpu_app(tmp, "SoftwareOnly", SOFTWARE_ONLY_SRC), tmp / "store", jobs=4, language=LANGUAGE, target="linux")
            self.assertEqual(res.diagnostics, [])
            exe = tmp / "app"
            link = [str(find_zig_bin()), "cc", "-target", "x86_64-linux-musl", "-std=c11", "-pedantic-errors", "-D_GNU_SOURCE", *(p for p in res.outputs if p.endswith(".c")), "-lm", "-o", str(exe)]
            made = subprocess.run(link, capture_output=True, text=True, timeout=300, env={**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(tmp / "zig")})
            self.assertEqual(made.returncode, 0, made.stderr)
            if sys.platform.startswith("linux") and platform.machine() == "x86_64":
                proc = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.stdout, "on btrc Software Reference GPU\n", proc.stderr)

    def test_cross_target_check_only_gpu_dispatch(self):
        """`Library.GPU` and its native device compile cleanly across all 7 OS targets."""
        src = (
            "import Library.GPU.Device;\n"
            "import Library.GPU.NativeDevice;\n"
            "import Library.GPU.PipelineState;\n"
            "void main() {\n"
            "\tGpuBackendKind k = nativeBackendKind();\n"
            "\tbool sw = isBackendAvailable(GpuBackendKind.Software);\n"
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
        """On macOS, `openNativeDevice()` selects live Apple Metal and `createForBackend(Software)` selects Software."""
        src = (
            "import Library.GPU.Device;\n"
            "import Library.GPU.Formats;\n"
            "import Library.Core.Collections.Handle;\n"
            "import Library.GPU.NativeDevice;\n"
            "import Library.GPU.PipelineDesc;\n"
            "import Library.GPU.PipelineState;\n"
            "import Library.GPU.RenderPassDesc;\n"
            "import Library.GPU.TilePyramid;\n"
            "Handle<GpuTexture> closedTexture() {\n"
            "\tGpuDevice dev = createForBackend(GpuBackendKind.Software); try {\n"
            "\tGpuTexture drawn = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET); try {\n"
            "\t\treturn drawn.id;\n"
            "\t} finally { drawn.close(); } } finally { dev.close(); }\n"
            "}\n"
            "void main() {\n"
            "\tGpuTextureId id = closedTexture();\n"
            "\tGpuBackendKind nat = nativeBackendKind();\n"
            "\tbool hasMetal = isBackendAvailable(GpuBackendKind.Metal);\n"
            "\tbool hasWeb = isBackendAvailable(GpuBackendKind.WebGPU);\n"
            "\tbool hasSw = isBackendAvailable(GpuBackendKind.Software);\n"
            "\tGpuDevice hw = openNativeDevice();\n"
            "\tGpuBackendKind hwKind = hw.backend.kind;\n"
            "\tbool hwIsSw = hw.adapterInfo.isSoftware;\n"
            "\thw.close();\n"
            "\tGpuDevice sw = createForBackend(GpuBackendKind.Software);\n"
            "\tGpuBackendKind swKind = sw.backend.kind;\n"
            "\tsw.close();\n"
            "\tbool valEq = (GpuLimits() == GpuLimits())\n"
            "\t\t&& (TileKey(2, 3, 4, 1) == TileKey(2, 3, 4, 1))\n"
            "\t\t&& (TileKey(2, 3, 4, 1) != TileKey(2, 3, 5, 1))\n"
            "\t\t&& (ColorAttachmentDesc(id) == ColorAttachmentDesc(id))\n"
            "\t\t&& (VertexAttributeDesc(0, 0, 0, VertexFormat.Float4) == VertexAttributeDesc(0, 0, 0, VertexFormat.Float4))\n"
            "\t\t&& (StencilFaceState() == StencilFaceState());\n"
            "\tbool badClearRejected = false;\n"
            "\ttry {\n"
            "\t\tColorAttachmentDesc bad = ColorAttachmentDesc(id, clearColor = f32x4(f32(Math.nan()), 0.0, 0.0, 1.0));\n"
            "\t\tvalEq = valEq && bad.textureId == id;\n"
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

    def test_d3d12_views_get_the_values_of_the_sdk_header(self):
        """The view of a texture has the value that `d3d12.h` gives D3D12_SRV_DIMENSION."""
        names = ["D1", "D2", "D2Array", "D3", "Cube"]
        shown = ", ".join(f"{{d3d12TextureDimension(GpuTextureDimension.{n})}}" for n in names)
        lines = run_gpu_app("D3d12Views", f'import Library.GPU.PipelineState;\n\nvoid main() {{\n\tConsole.print(f"{shown}");\n}}\n')
        self.assertEqual(lines, ["2, 4, 5, 8, 9"])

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


class GpuFrameAllocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        native = sys.platform == "darwin" and os.path.isdir("/System/Library/Frameworks/Metal.framework")
        lines = run_gpu_app("AllocationsApp", ALLOCATIONS_SRC, None if native else "web")
        cls.counts = {name: int(count) for name, count in map(str.split, lines)}

    def test_a_software_frame_allocates_nothing(self):
        self.assertEqual(self.counts["software"], 0)

    @unittest.skipUnless(sys.platform == "darwin", "needs a Metal device")
    def test_a_metal_frame_allocates_only_what_metal_returns(self):
        self.assertEqual(self.counts["metal"], 20 * len(METAL_FRAME_OBJECTS))

    @unittest.skipUnless(sys.platform == "darwin", "needs a Metal device")
    @unittest.expectedFailure  # A handle that C returns is an object, not a value: METAL_FRAME_OBJECTS names all 8.
    def test_a_metal_frame_allocates_nothing(self):
        self.assertEqual(self.counts["metal"], 0)


if __name__ == "__main__":
    unittest.main()
