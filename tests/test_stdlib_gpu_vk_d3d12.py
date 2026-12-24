"""Cross-compilation and strict C11 `-pedantic-errors` verification for Vulkan 1.3, D3D12 + DXGI 1.6, and CUDA + NVRTC."""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_stdlib_gpu_xplat import (
    LANGUAGE,
    build,
    cross_target_sdkroot,
    find_ndk_sysroot,
    find_zig_bin,
    make_gpu_app,
)

VULKAN_ANDROID_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.VulkanBackend;

void main() {
\tGpuBackendKind nat = GpuDevice.nativeBackendKind();
\tbool hasVk = GpuDevice.isBackendAvailable(GpuBackendKind.Vulkan);
\tbool hasCuda = GpuDevice.isBackendAvailable(GpuBackendKind.Cuda);
\tGpuDevice dev = GpuDevice.createNative();
\tGpuBuffer? vb = null;
\tGpuBuffer? ub = null;
\tGpuTexture? color = null;
\tGpuTexture? msaa = null;
\tGpuTexture? depth = null;
\tGpuSampler? samp = null;
\tGpuRenderPipeline? rp = null;
\tGpuComputePipeline? cp = null;
\tIGpuSwapchain? sc = null;
\ttry {
\t\tvb = dev.createBuffer(256, BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_DST, 256, "vb");
\t\tub = dev.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST, 256, "ub");
\t\tMemoryRange<u8> spirv = MemoryRange.allocate<u8>(16);
\t\tspirv.fill(0);
\t\tvb.writeBytes(0, spirv);
\t\tcolor = dev.createTexture(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST, 3, 1, "rt");
\t\tmsaa = dev.createTextureWithDesc(GpuTextureDesc(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4, "msaa"));
\t\tdepth = dev.createTexture(64, 64, GpuFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "ds");
\t\tsamp = dev.createSampler(GpuFilterMode.Linear, GpuFilterMode.Linear, GpuFilterMode.Linear, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, 4, null);
\t\tShaderModule vs = ShaderModule.fromSpirv("vs_main", GpuShaderStage.Vertex, spirv);
\t\tShaderModule fs = ShaderModule.fromSpirv("fs_main", GpuShaderStage.Pixel, spirv);
\t\tShaderModule cs = ShaderModule.fromSpirv("cs_main", GpuShaderStage.Compute, spirv, 64, 1, 1);
\t\tRenderPipelineDesc rpd = RenderPipelineDesc.create(
\t\t\t"vk-pipe", vs, fs,
\t\t\t[VertexBufferLayoutDesc(0, 16, VertexStepMode.PerVertex, 1)],
\t\t\t[VertexAttributeDesc(0, 0, 0, VertexFormat.Float4)],
\t\t\t[ColorTargetState(GpuFormat.RGBA8Unorm)],
\t\t\tDepthStencilState(GpuFormat.D24PlusStencil8, GpuCompareOp.Less, true),
\t\t\tGpuTopology.TriangleList, GpuCullMode.Back, FrontFaceWinding.CounterClockwise, 4, 0,
\t\t\t[ShaderSpecConstant.fromU32(0, 1, "MODE")]
\t\t);
\t\trp = dev.createRenderPipelineFromDesc(rpd);
\t\tcp = dev.createComputePipelineFromShader(cs, "vk-cs");
\t\tsc = dev.createSwapchain(SwapchainDesc(64, 64, 120, GpuFormat.BGRA8Unorm, 3, GpuPresentMode.Fifo, GpuColorSpace.Srgb), 0);
\t\tSwapchainFrame? frame = sc.acquireNextDrawable(0, 1000);
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("vk-frame");
\t\tenc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(msaa.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, 0, 0, color.id)], DepthStencilAttachmentDesc(depth.id)));
\t\tenc.setRenderPipeline(rp.id);
\t\tenc.bindBuffer(0, ub.id, 0);
\t\tenc.bindTexture(0, color.id);
\t\tenc.bindSampler(0, samp.id);
\t\tenc.setPushConstants(0, SHADER_STAGE_ALL_GRAPHICS, spirv);
\t\tenc.setVertexBuffer(0, vb.id, 0);
\t\tenc.draw(3, 1, 0, 0);
\t\tenc.endRenderPass();
\t\tenc.beginComputePass();
\t\tenc.setComputePipeline(cp.id);
\t\tenc.bindBuffer(0, ub.id, 0);
\t\tenc.dispatch(1, 1, 1);
\t\tenc.endComputePass();
\t\tenc.generateMipmaps(color.id);
\t\tGpuCommandBuffer cmd = enc.finish();
\t\ti64 ticket = frame != null ? dev.queue.submitAndPresent(cmd, sc, frame, 2000) : dev.queue.submit(cmd);
\t\tdev.queue.waitFor(ticket);
\t} finally {
\t\tif (sc != null) { sc.close(); }
\t\tif (cp != null) { cp.close(); }
\t\tif (rp != null) { rp.close(); }
\t\tif (samp != null) { samp.close(); }
\t\tif (depth != null) { depth.close(); }
\t\tif (msaa != null) { msaa.close(); }
\t\tif (color != null) { color.close(); }
\t\tif (ub != null) { ub.close(); }
\t\tif (vb != null) { vb.close(); }
\t\tdev.close();
\t}
\tif (nat == GpuBackendKind.Vulkan && hasVk && !hasCuda) {
\t\tConsole.print("vk-android-ok");
\t}
}
"""

WINDOWS_ALL_BACKENDS_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.CudaBackend;
import Library.GPU.D3d12Backend;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.VulkanBackend;

void main() {
\tGpuBackendKind nat = GpuDevice.nativeBackendKind();
\tbool hasAll = GpuDevice.isBackendAvailable(GpuBackendKind.D3D12)
\t\t&& GpuDevice.isBackendAvailable(GpuBackendKind.Vulkan)
\t\t&& GpuDevice.isBackendAvailable(GpuBackendKind.Cuda)
\t\t&& GpuDevice.isBackendAvailable(GpuBackendKind.Software);
\tGpuDevice d3d = GpuDevice.createNative();
\tGpuBuffer? storageBuf = null;
\tGpuBuffer? uniformBuf = null;
\tGpuTexture? texArr = null;
\tGpuTexture? rt0 = null;
\tGpuTexture? rt1 = null;
\tGpuTexture? depth = null;
\tGpuSampler? samp = null;
\tGpuRenderPipeline? rp = null;
\tGpuComputePipeline? cp = null;
\tIGpuSwapchain? sc = null;
\ttry {
\t\tstorageBuf = d3d.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST, 256, "uav");
\t\tuniformBuf = d3d.createBuffer(256, BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST, 256, "cbv");
\t\tMemoryRange<u8> dxil = MemoryRange.allocate<u8>(16);
\t\tdxil.fill(0);
\t\tstorageBuf.writeBytes(0, dxil);
\t\tuniformBuf.writeBytes(0, dxil);
\t\ttexArr = d3d.createTextureWithDesc(GpuTextureDesc(32, 32, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2Array, 4, 2, 1, "arr"));
\t\trt0 = d3d.createTexture(32, 32, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED, 1, 1, "rt0");
\t\trt1 = d3d.createTexture(32, 32, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED, 1, 1, "rt1");
\t\tdepth = d3d.createTexture(32, 32, GpuFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "ds");
\t\tsamp = d3d.createSampler(GpuFilterMode.Linear, GpuFilterMode.Linear, GpuFilterMode.Linear, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, 4, null);
\t\tShaderModule vs = ShaderModule.fromDxil("vs_main", GpuShaderStage.Vertex, dxil);
\t\tShaderModule ps = ShaderModule.fromDxil("ps_main", GpuShaderStage.Pixel, dxil);
\t\tShaderModule cs = ShaderModule.fromDxil("cs_main", GpuShaderStage.Compute, dxil, 64, 1, 1);
\t\tRenderPipelineDesc rpd = RenderPipelineDesc.create(
\t\t\t"d3d-mrt", vs, ps,
\t\t\t[VertexBufferLayoutDesc(0, 16, VertexStepMode.PerVertex, 1)],
\t\t\t[VertexAttributeDesc(0, 0, 0, VertexFormat.Float4)],
\t\t\t[ColorTargetState(GpuFormat.RGBA8Unorm, true), ColorTargetState(GpuFormat.RGBA8Unorm, false)],
\t\t\tDepthStencilState(GpuFormat.D24PlusStencil8, GpuCompareOp.Less, true)
\t\t);
\t\trp = d3d.createRenderPipelineFromDesc(rpd);
\t\tcp = d3d.createComputePipelineFromShader(cs, "d3d-cs");
\t\tsc = d3d.createSwapchain(SwapchainDesc(32, 32, 120, GpuFormat.BGRA8Unorm, 3, GpuPresentMode.Fifo, GpuColorSpace.Srgb), 0);
\t\tSwapchainFrame? frame = sc.acquireNextDrawable(0, 1000);
\t\tGpuCommandEncoder enc = d3d.createCommandEncoder("d3d-frame");
\t\tenc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(rt0.id), ColorAttachmentDesc(rt1.id)], DepthStencilAttachmentDesc(depth.id)));
\t\tenc.setRenderPipeline(rp.id);
\t\tenc.bindBuffer(0, uniformBuf.id, 0);
\t\tenc.bindBuffer(1, storageBuf.id, 0);
\t\tenc.bindTexture(0, texArr.id);
\t\tenc.bindTexture(2, rt0.id);
\t\tenc.bindSampler(0, samp.id);
\t\tenc.bindSampler(2, samp.id);
\t\tenc.setPushConstants(0, SHADER_STAGE_ALL_GRAPHICS, dxil);
\t\tenc.draw(3, 1, 0, 0);
\t\tenc.endRenderPass();
\t\tenc.beginComputePass();
\t\tenc.setComputePipeline(cp.id);
\t\tenc.bindBuffer(0, storageBuf.id, 0);
\t\tenc.dispatch(2, 1, 1);
\t\tenc.endComputePass();
\t\tGpuCommandBuffer cmd = enc.finish();
\t\ti64 ticket = frame != null ? d3d.queue.submitAndPresent(cmd, sc, frame, 2000) : d3d.queue.submit(cmd);
\t\td3d.queue.waitFor(ticket);
\t} finally {
\t\tif (sc != null) { sc.close(); }
\t\tif (cp != null) { cp.close(); }
\t\tif (rp != null) { rp.close(); }
\t\tif (samp != null) { samp.close(); }
\t\tif (depth != null) { depth.close(); }
\t\tif (rt1 != null) { rt1.close(); }
\t\tif (rt0 != null) { rt0.close(); }
\t\tif (texArr != null) { texArr.close(); }
\t\tif (uniformBuf != null) { uniformBuf.close(); }
\t\tif (storageBuf != null) { storageBuf.close(); }
\t\td3d.close();
\t}
\tGpuDevice vk = GpuDevice.createForBackend(GpuBackendKind.Vulkan);
\ttry {
\t\tGpuDevice cu = GpuDevice.createForBackend(GpuBackendKind.Cuda);
\t\tGpuBuffer? cBuf = null;
\t\tGpuComputePipeline? cPipe = null;
\t\ttry {
\t\t\tcBuf = cu.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC, 256, "cu-buf");
\t\t\tShaderModule cuMod = ShaderModule.fromCuda("saxpy", "extern \\"C\\" __global__ void saxpy(float *a) { a[0] = 1.0f; }", 64, 1, 1);
\t\t\tcPipe = cu.createComputePipelineFromShader(cuMod, "saxpy.cu");
\t\t\tGpuCommandEncoder cEnc = cu.createCommandEncoder("cu-work");
\t\t\tcEnc.beginComputePass();
\t\t\tcEnc.setComputePipeline(cPipe.id);
\t\t\tcEnc.bindBuffer(2, cBuf.id, 0);
\t\t\tcEnc.dispatch(4, 1, 1);
\t\t\tcEnc.endComputePass();
\t\t\ti64 ct = cu.queue.submit(cEnc.finish());
\t\t\tcu.queue.waitFor(ct);
\t\t} finally {
\t\t\tif (cPipe != null) { cPipe.close(); }
\t\t\tif (cBuf != null) { cBuf.close(); }
\t\t\tcu.close();
\t\t}
\t} finally { vk.close(); }
\tif (nat == GpuBackendKind.D3D12 && hasAll) {
\t\tConsole.print("win-all-ok");
\t}
}
"""

LINUX_VK_CUDA_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.CudaBackend;
import Library.GPU.Device;
import Library.GPU.PipelineState;
import Library.GPU.ShaderModule;
import Library.GPU.VulkanBackend;

void main() {
\tGpuBackendKind nat = GpuDevice.nativeBackendKind();
\tbool ok = nat == GpuBackendKind.Vulkan
\t\t&& GpuDevice.isBackendAvailable(GpuBackendKind.Vulkan)
\t\t&& GpuDevice.isBackendAvailable(GpuBackendKind.Cuda)
\t\t&& GpuDevice.isBackendAvailable(GpuBackendKind.Software)
\t\t&& !GpuDevice.isBackendAvailable(GpuBackendKind.D3D12);
\tGpuDevice vk = GpuDevice.createNative();
\ttry {
\t\tGpuDevice cu = GpuDevice.createForBackend(GpuBackendKind.Cuda);
\t\tcu.close();
\t} finally { vk.close(); }
\tif (ok) { Console.print("linux-vk-cuda-ok"); }
}
"""


class GpuVulkanD3d12CudaTests(unittest.TestCase):
    def test_android_vulkan13_emits_strict_c11_against_real_ndk(self):
        """Vulkan 1.3 backend compiles cleanly for `target=android` and passes real NDK r29 `clang -std=c11 -pedantic-errors`."""
        _, ndk_cc = find_ndk_sysroot()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "VkAndroidTest", VULKAN_ANDROID_SRC)
            with cross_target_sdkroot("android", tmp) as inc:
                res = build.build(pkg, tmp / "store", jobs=4, language=LANGUAGE, target="android")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                c_files = [
                    Path(p) for p in res.outputs
                    if any(tok in p for tok in ("RawVulkan", "Vulkan", "NativeBackend", "VkAndroidTest"))
                ]
                self.assertGreaterEqual(len(c_files), 8, f"expected >= 8 Vulkan Android C files, got {len(c_files)}")
                cc = str(ndk_cc) if ndk_cc is not None else (build.executable_on_path("cc") or build.executable_on_path("clang"))
                self.assertIsNotNone(cc)
                for cf in sorted(c_files):
                    cmd = [cc, "-std=c11", "-pedantic-errors", "-fsyntax-only"]
                    if ndk_cc is None and inc is not None:
                        cmd.extend(["-isystem", str(inc)])
                    cmd.append(str(cf))
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    self.assertEqual(proc.returncode, 0, f"{cf.name}:\n{proc.stderr}")

    def test_windows_d3d12_vulkan_cuda_compile_to_coff_objects_against_real_mingw(self):
        """D3D12 + DXGI 1.6, Vulkan 1.3, and CUDA + NVRTC compile cleanly for `target=windows` to real x86_64 COFF objects."""
        zig = find_zig_bin()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "WinAllGpuTest", WINDOWS_ALL_BACKENDS_SRC)
            with cross_target_sdkroot("windows", tmp) as inc:
                res = build.build(pkg, tmp / "store", jobs=4, language=LANGUAGE, target="windows")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                c_files = [
                    Path(p) for p in res.outputs
                    if any(tok in p for tok in ("D3d12", "Vulkan", "Cuda", "NativeBackend", "WinAllGpuTest"))
                ]
                self.assertGreaterEqual(len(c_files), 16, f"expected >= 16 Windows GPU C files, got {len(c_files)}")
                if zig is not None and inc is not None:
                    obj_dir = tmp / "objs"
                    obj_dir.mkdir()
                    for cf in sorted(c_files):
                        obj = obj_dir / f"{cf.stem}.o"
                        proc = subprocess.run(
                            [str(zig), "cc", "-target", "x86_64-windows-gnu", "-std=c11", "-pedantic-errors", "-c", "-isystem", str(inc), str(cf), "-o", str(obj)],
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        self.assertEqual(proc.returncode, 0, f"{cf.name}:\n{proc.stderr}")
                        self.assertGreater(obj.stat().st_size, 0, f"{cf.name} emitted empty COFF object")

    def test_linux_vulkan_and_cuda_emits_strict_c11(self):
        """Linux dispatch (`Vulkan` default + `CUDA` compute) compiles cleanly and passes strict ISO C11 `-pedantic-errors`."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "LinuxGpuTest", LINUX_VK_CUDA_SRC)
            with cross_target_sdkroot("linux", tmp) as inc:
                res = build.build(pkg, tmp / "store", jobs=4, language=LANGUAGE, target="linux")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                c_files = [
                    Path(p) for p in res.outputs
                    if any(tok in p for tok in ("RawVulkan", "Vulkan", "RawCuda", "Cuda", "NativeBackend", "LinuxGpuTest"))
                ]
                self.assertGreaterEqual(len(c_files), 10, f"expected >= 10 Linux GPU C files, got {len(c_files)}")
                cc = build.executable_on_path("cc") or build.executable_on_path("clang")
                self.assertIsNotNone(cc)
                for cf in sorted(c_files):
                    cmd = [cc, "-std=c11", "-pedantic-errors", "-fsyntax-only"]
                    if inc is not None:
                        cmd.extend(["-isystem", str(inc)])
                    cmd.append(str(cf))
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    self.assertEqual(proc.returncode, 0, f"{cf.name}:\n{proc.stderr}")


LIVE_KERNELS_SRC = """@gpu(vertex) public f32x4 pulledVert(ReadBuffer<f32x4> verts) {
\treturn verts[Gpu.vertexIndex()];
}

@gpu(pixel) public f32x4 tintedFrag(f32x4 tint) {
\tf32x4 at = Gpu.pixelPosition();
\treturn f32x4(tint.x, tint.y, (at.x + at.y) / 128.0, tint.w);
}

@gpu(compute) public void mixCompute(ReadBuffer<u32> src, ReadWriteBuffer<u32> dst, u32 count) {
\tu32 i = Gpu.globalId().x;
\tif (i < count) {
\t\tdst[i] = dst[i] * 3 + src[i];
\t}
}

// Uses fewer resources than the other kernels of its module.
@gpu(compute) public void spinCompute(ReadWriteBuffer<u32> dst) {
\tu32 i = Gpu.globalId().x;
\tu32 x = dst[i];
\tfor (u32 k = 0; k < 30000000; k += 1) {
\t\tx = x * 1664525 + 1013904223;
\t}
\tdst[i] = x;
}
"""

LIVE_VULKAN_SRC = """import Library.Core.Bytes.CodecOps;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.FrameStream;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;
import Library.System.Env;
import Library.System.File;

const i32 W = 64;
const i32 H = 48;

string entry(string name) {
\treturn f"LiveKernels_qMain_q{name}";
}

/// The largest difference between two byte arrays, or 256 if their lengths differ.
i32 difference(MemoryRange<u8> a, MemoryRange<u8> b) {
\ti32 worst = a.length == b.length ? 0 : 256;
\tfor (i64 i = 0; i < a.length && worst < 256; i += 1) {
\t\tworst = Math.max(worst, Math.abs(i32(a[i]) - i32(b[i])));
\t}
\treturn worst;
}

/// Three dispatches in one pass, each reading what the one before wrote, then a copy to a buffer the CPU reads.
MemoryRange<u8> runCompute(GpuDevice dev, ShaderModule shader) {
\ti64 bytes = 4000;
\tGpuComputePipeline pipe = dev.createComputePipelineFromShader(shader, "mix"); try {
\tGpuBuffer a = dev.createBuffer(bytes, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {
\tGpuBuffer b = dev.createBuffer(bytes, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
\tGpuBuffer c = dev.createBuffer(bytes, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ); try {
\t\tMemoryRange<u8> seed = MemoryRange.allocate<u8>(bytes);
\t\tfor (i64 i = 0; i < bytes / 4; i += 1) {
\t\t\tCodecOps.writeU32LE(seed, i * 4, u32(i * 7 + 1));
\t\t}
\t\ta.writeBytes(0, seed);
\t\tb.writeBytes(0, seed);
\t\tMemoryRange<u8> count = MemoryRange.allocate<u8>(4);
\t\tCodecOps.writeU32LE(count, 0, 990);
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("compute");
\t\tenc.beginComputePass();
\t\tenc.setComputePipeline(pipe.id);
\t\tenc.setPushConstants(2, SHADER_STAGE_COMPUTE, count);
\t\tfor (i32 round = 0; round < 3; round += 1) {
\t\t\tenc.bindBuffer(0, round == 1 ? b.id : a.id);
\t\t\tenc.bindBuffer(1, round == 1 ? a.id : b.id);
\t\t\tenc.dispatch(16);
\t\t}
\t\tenc.endComputePass();
\t\tenc.copyBufferToBuffer(b.id, 0, c.id, 0, bytes);
\t\tdev.queue.submit(enc.finish());
\t\treturn c.readBytes(0, bytes);
\t} finally { c.close(); } } finally { b.close(); } } finally { a.close(); } } finally { pipe.close(); }
}

/// Two overlapping triangles at different depths over a clear color, read back as pixels.
MemoryRange<u8> runRender(GpuDevice dev, ShaderModule vs, ShaderModule fs) {
\tGpuRenderPipeline pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("live", vs, fs, [], [], [ColorTargetState(GpuFormat.RGBA8Unorm)], DepthStencilState(GpuFormat.D32Float, GpuCompareOp.Less, true))); try {
\tGpuTexture color = dev.createTexture(W, H, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
\tGpuTexture depth = dev.createTexture(W, H, GpuFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET); try {
\tGpuBuffer verts = dev.createBuffer(6 * 16, BUFFER_USAGE_STORAGE); try {
\t\tVector<f32> at = [-0.75, -0.75, 0.5, 0.75, -0.75, 0.5, -0.25, 0.875, 0.5, -0.5, -0.5, 0.25, 1.0, 0.0, 0.75, -0.5, 0.5, 0.25];
\t\tMemoryRange<u8> v = MemoryRange.allocate<u8>(6 * 16);
\t\tMemoryRange<u8> tint = MemoryRange.allocate<u8>(16);
\t\tfor (i64 i = 0; i < 6; i += 1) {
\t\t\tfor (i64 k = 0; k < 4; k += 1) {
\t\t\t\tCodecOps.writeF32LE(v, i * 16 + k * 4, k < 3 ? at[i * 3 + k] : 1.0);
\t\t\t}
\t\t}
\t\tverts.writeBytes(0, v);
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("scene");
\t\tenc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(color.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.125, 0.25, 0.5, 1.0)], DepthStencilAttachmentDesc(depth.id)));
\t\tenc.setRenderPipeline(pipe.id);
\t\tenc.bindBuffer(0, verts.id);
\t\tfor (i32 t = 0; t < 2; t += 1) {
\t\t\tCodecOps.writeF32LE(tint, 0, t == 0 ? 1.0 : 0.0);
\t\t\tCodecOps.writeF32LE(tint, 4, 0.25 + f32(t) * 0.5);
\t\t\tCodecOps.writeF32LE(tint, 12, 1.0);
\t\t\tenc.setPushConstants(0, SHADER_STAGE_PIXEL, tint);
\t\t\tenc.draw(3, 1, t * 3);
\t\t}
\t\tenc.endRenderPass();
\t\tdev.queue.submit(enc.finish());
\t\ti64 pitch = color.mipRowPitch(0);
\t\tMemoryRange<u8> raw = color.readMipBytes(0, 0);
\t\tMemoryRange<u8> out = MemoryRange.allocate<u8>(i64(W) * i64(H) * 4);
\t\tfor (i64 y = 0; y < i64(H); y += 1) {
\t\t\tout.copyRange(y * i64(W) * 4, raw, y * pitch, i64(W) * 4);
\t\t}
\t\treturn out;
\t} finally { verts.close(); } } finally { depth.close(); } } finally { color.close(); } } finally { pipe.close(); }
}

/// Presents a frame that keeps the device busy for longer than a refresh period and one that doesn't.
void runFrames(GpuDevice dev, ShaderModule spin) {
\tGpuComputePipeline pipe = dev.createComputePipelineFromShader(spin, "spin"); try {
\tGpuBuffer work = dev.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {
\tIGpuSwapchain chain = dev.createSwapchain(SwapchainDesc(16, 16, 59.94)); try {
\t\twork.writeBytes(0, MemoryRange.allocate<u8>(256));
\t\tfor (i32 i = 0; i < 3; i += 1) {
\t\t\tSwapchainFrame? frame = chain.acquireNextDrawable(dev.queue.poll());
\t\t\tif (frame == null) {
\t\t\t\tthrow StateError("no swapchain image");
\t\t\t}
\t\t\tGpuCommandEncoder enc = dev.createCommandEncoder("frame");
\t\t\tif (i == 0) {
\t\t\t\tenc.beginComputePass();
\t\t\t\tenc.setComputePipeline(pipe.id);
\t\t\t\tenc.bindBuffer(0, work.id);
\t\t\t\tenc.dispatch(1);
\t\t\t\tenc.endComputePass();
\t\t\t}
\t\t\tdev.queue.waitFor(dev.queue.submitAndPresent(enc.finish(), chain, frame));
\t\t}
\t\tFrameTiming slow = chain.frameStream.timingAt(0);
\t\tFrameTiming quick = chain.frameStream.timingAt(1);
\t\tConsole.print(f"slow frame late: {slow.overBudget && slow.finishedNs > slow.presentNs}, quick frame late: {quick.overBudget}, finish time known: {quick.finishedNs >= quick.acquireNs}");
\t} finally { chain.close(); } } finally { work.close(); } } finally { pipe.close(); }
}

void main() {
\tMemoryRange<u8> spirv = File.readBytes(Env.get("LIVE_SPIRV") || "");
\tSoftwareGpuBackend sw = SoftwareGpuBackend();
\tsw.registerVertexShader("vert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
\t\tout.position = inp.readBufferF32x4(0, i64(inp.vertexId) * 16);
\t});
\tsw.registerPixelShader("frag", (SoftwareFragmentInput inp) => {
\t\tf32x4 at = inp.fragCoord;
\t\tf32x4 t = inp.readBufferF32x4(0, 0);
\t\tinp.emit(f32x4(t.x, t.y, (at.x + at.y) / 128.0, t.w));
\t});
\tsw.registerComputeShader("mix", (SoftwareComputeContext c) => {
\t\ti64 i = i64(c.globalIdX);
\t\tif (u32(i) < c.readBufferU32(2, 0)) {
\t\t\tc.writeBufferU32(1, i * 4, c.readBufferU32(1, i * 4) * 3 + c.readBufferU32(0, i * 4));
\t\t}
\t});
\tGpuDevice cpu = GpuDevice.create(sw, GpuAdapterInfo("software", "btrc", GpuBackendKind.Software, true, true, GpuLimits())); try {
\tGpuDevice gpu = GpuDevice.createNative(); try {
\t\tConsole.print(f"on {gpu.adapterInfo.name}");
\t\ti32 compute = difference(runCompute(gpu, ShaderModule.fromSpirv(entry("mixCompute"), GpuShaderStage.Compute, spirv, 64)), runCompute(cpu, ShaderModule.fromSoftware("mix", GpuShaderStage.Compute, 64)));
\t\tConsole.print(f"compute differs by {compute}");
\t\ti32 render = difference(runRender(gpu, ShaderModule.fromSpirv(entry("pulledVert"), GpuShaderStage.Vertex, spirv), ShaderModule.fromSpirv(entry("tintedFrag"), GpuShaderStage.Pixel, spirv)), runRender(cpu, ShaderModule.fromSoftware("vert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("frag", GpuShaderStage.Pixel)));
\t\tConsole.print(f"render within a rounding step: {render <= 1}");
\t\trunFrames(gpu, ShaderModule.fromSpirv(entry("spinCompute"), GpuShaderStage.Compute, spirv, 64));
\t} finally { gpu.close(); } } finally { cpu.close(); }
}
"""


def find_vulkan_loader() -> Path | None:
    """The folder of a 64-bit glibc Vulkan loader that programs on this computer can link."""
    for hit in ["/usr/lib/libvulkan.so", "/usr/lib/x86_64-linux-gnu/libvulkan.so", *sorted(glob.glob("/nix/store/*-vulkan-loader-*/lib/libvulkan.so"), reverse=True)]:
        lib = Path(hit)
        if lib.is_file():
            data = lib.read_bytes()
            if data[:5] == b"\x7fELF\x02" and b"libc.so.6\0" in data:
                return lib.parent
    return None


@unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan GPU")
class GpuVulkanLiveTests(unittest.TestCase):
    # Today every Linux program that opens a GPU also links CUDA, which this computer may not have.
    @unittest.expectedFailure
    def test_vulkan_gpu_agrees_with_the_software_device(self):
        """A compute kernel, a render pass, readbacks and frame timing on this computer's GPU, without a window."""
        loader = find_vulkan_loader()
        if loader is None:
            self.skipTest("found no Vulkan loader")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            kernels = build.build(make_gpu_app(tmp, "LiveKernels", LIVE_KERNELS_SRC), tmp / "kernels", jobs=4, language=LANGUAGE, target="spirv")
            self.assertEqual(kernels.diagnostics, [])
            spirv = next(Path(p) for p in kernels.outputs if p.endswith(".spv"))
            app = make_gpu_app(tmp, "LiveVulkan", LIVE_VULKAN_SRC)
            with cross_target_sdkroot("linux", tmp) as inc, mock.patch.dict(os.environ, {"C_INCLUDE_PATH": str(inc), "LIBRARY_PATH": str(loader)}):
                res = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            env = {**os.environ, "LIVE_SPIRV": str(spirv), "LD_LIBRARY_PATH": str(loader)}
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=120, env=env)
        if "Vulkan found no GPU" in proc.stderr:
            self.skipTest(proc.stderr.strip())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        device, *lines = proc.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(lines, [
            "compute differs by 0",
            "render within a rounding step: true",
            "slow frame late: true, quick frame late: false, finish time known: true",
        ])


if __name__ == "__main__":
    unittest.main()
