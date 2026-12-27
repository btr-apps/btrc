"""Cross-compilation and strict C11 `-pedantic-errors` verification for Vulkan 1.3, D3D12 + DXGI 1.6, and CUDA."""

from __future__ import annotations

import ctypes
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import native_sdks
import real_headers
from gpu_debug_layer import add_debug_layer, with_layer, without_layer
from gpu_expected import needs_gpu, no_gpu
from test_stdlib_gpu_xplat import (
    FRAME_COUNT_SRC,
    LANGUAGE,
    STDLIB_GPU,
    build,
    cross_target_sdkroot,
    find_ndk_sysroot,
    find_vulkan_loader,
    find_zig_bin,
    gpu_app_store,
    make_gpu_app,
)
from manifests import tables

VULKAN_ANDROID_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.VulkanBackend;

void main() {
\tGPUBackendKind nat = nativeBackendKind();
\tbool hasVk = isBackendAvailable(GPUBackendKind.Vulkan);
\tbool hasCUDA = isBackendAvailable(GPUBackendKind.CUDA);
\tGPUDevice dev = openNativeDevice();
\tGPUBuffer? vb = null;
\tGPUBuffer? ub = null;
\tGPUTexture? color = null;
\tGPUTexture? msaa = null;
\tGPUTexture? depth = null;
\tGPUSampler? samp = null;
\tGPURenderPipeline? rp = null;
\tGPUComputePipeline? cp = null;
\tIGPUSwapchain? sc = null;
\ttry {
\t\tvb = dev.createBuffer(256, BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_DST, 256, "vb");
\t\tub = dev.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST, 256, "ub");
\t\tMemoryRange<u8> spirv = MemoryRange.allocate<u8>(16);
\t\tspirv.fill(0);
\t\tvb.writeBytes(0, spirv);
\t\tcolor = dev.createTexture(64, 64, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST, 3, 1, "rt");
\t\tmsaa = dev.createTextureWithDesc(GPUTextureDesc(64, 64, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4, label = "msaa"));
\t\tdepth = dev.createTexture(64, 64, GPUFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "ds");
\t\tsamp = dev.createSampler(SamplerDesc(maxAnisotropy = 4));
\t\tShaderModule vs = ShaderModule.fromSPIRV("vs_main", GPUShaderStage.Vertex, spirv);
\t\tShaderModule fs = ShaderModule.fromSPIRV("fs_main", GPUShaderStage.Pixel, spirv);
\t\tShaderModule cs = ShaderModule.fromSPIRV("cs_main", GPUShaderStage.Compute, spirv, 64, 1, 1);
\t\tRenderPipelineDesc rpd = RenderPipelineDesc(
\t\t\tvs, fs, depthStencil = DepthStencilState(GPUFormat.D24PlusStencil8, depthWrite = true),
\t\t\tvertexLayouts = [VertexBufferLayoutDesc(0, 16)], vertexAttributes = [VertexAttributeDesc(0, 0, 0, VertexFormat.Float4)],
\t\t\tcullMode = GPUCullMode.Back, sampleCount = 4, specializationConstants = [ShaderSpecConstant.fromU32(0, 1, "MODE")], label = "vk-pipe"
\t\t);
\t\trp = dev.createRenderPipeline(rpd);
\t\tcp = dev.createComputePipeline(cs, "vk-cs");
\t\tsc = dev.createSwapchain(SwapchainDesc(64, 64));
\t\tSwapchainFrame? frame = sc.acquireNextDrawable(0, 1000);
\t\tGPUCommandEncoder enc = dev.createCommandEncoder("vk-frame");
\t\tenc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(msaa.id, resolveTargetId = color.id)], DepthStencilAttachmentDesc(depth.id)));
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
\t\tGPUCommandBuffer cmd = enc.finish();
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
\tif (nat == GPUBackendKind.Vulkan && hasVk && !hasCUDA) {
\t\tConsole.print("vk-android-ok");
\t}
}
"""

WINDOWS_ALL_BACKENDS_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.CUDABackend;
import Library.GPU.D3D12Backend;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.VulkanBackend;

void main() {
\tGPUBackendKind nat = nativeBackendKind();
\tbool ownBackend = isBackendAvailable(GPUBackendKind.D3D12)
\t\t&& !isBackendAvailable(GPUBackendKind.Vulkan)
\t\t&& !isBackendAvailable(GPUBackendKind.CUDA)
\t\t&& isBackendAvailable(GPUBackendKind.Software);
\tGPUDevice d3d = openNativeDevice();
\tGPUBuffer? storageBuf = null;
\tGPUBuffer? uniformBuf = null;
\tGPUTexture? texArr = null;
\tGPUTexture? rt0 = null;
\tGPUTexture? rt1 = null;
\tGPUTexture? depth = null;
\tGPUSampler? samp = null;
\tGPURenderPipeline? rp = null;
\tGPUComputePipeline? cp = null;
\tIGPUSwapchain? sc = null;
\ttry {
\t\tstorageBuf = d3d.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST, 256, "uav");
\t\tuniformBuf = d3d.createBuffer(256, BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST, 256, "cbv");
\t\tMemoryRange<u8> dxil = MemoryRange.allocate<u8>(16);
\t\tdxil.fill(0);
\t\tstorageBuf.writeBytes(0, dxil);
\t\tuniformBuf.writeBytes(0, dxil);
\t\ttexArr = d3d.createTextureWithDesc(GPUTextureDesc(32, 32, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, GPUTextureDimension.D2Array, mipLevels = 2, depthOrArrayLayers = 4, label = "arr"));
\t\trt0 = d3d.createTexture(32, 32, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED, 1, 1, "rt0");
\t\trt1 = d3d.createTexture(32, 32, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED, 1, 1, "rt1");
\t\tdepth = d3d.createTexture(32, 32, GPUFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "ds");
\t\tsamp = d3d.createSampler(SamplerDesc(maxAnisotropy = 4));
\t\tShaderModule vs = ShaderModule.fromDXIL("vs_main", GPUShaderStage.Vertex, dxil);
\t\tShaderModule ps = ShaderModule.fromDXIL("ps_main", GPUShaderStage.Pixel, dxil);
\t\tShaderModule cs = ShaderModule.fromDXIL("cs_main", GPUShaderStage.Compute, dxil, 64, 1, 1);
\t\tRenderPipelineDesc rpd = RenderPipelineDesc(
\t\t\tvs, ps, colorTargets = [ColorTargetState(blendEnabled = true), ColorTargetState()],
\t\t\tdepthStencil = DepthStencilState(GPUFormat.D24PlusStencil8, depthWrite = true),
\t\t\tvertexLayouts = [VertexBufferLayoutDesc(0, 16)], vertexAttributes = [VertexAttributeDesc(0, 0, 0, VertexFormat.Float4)], label = "d3d-mrt"
\t\t);
\t\trp = d3d.createRenderPipeline(rpd);
\t\tcp = d3d.createComputePipeline(cs, "d3d-cs");
\t\tsc = d3d.createSwapchain(SwapchainDesc(32, 32));
\t\tSwapchainFrame? frame = sc.acquireNextDrawable(0, 1000);
\t\tGPUCommandEncoder enc = d3d.createCommandEncoder("d3d-frame");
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
\t\tGPUCommandBuffer cmd = enc.finish();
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
\tGPUDevice vk = GPUDevice.create(VulkanBackend.open());
\ttry {
\t\tGPUDevice cu = GPUDevice.create(CUDABackend.open());
\t\tGPUBuffer? cBuf = null;
\t\tGPUComputePipeline? cPipe = null;
\t\ttry {
\t\t\tcBuf = cu.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC, 256, "cu-buf");
\t\t\tstring ptx = ".version 6.0\\n.target sm_70\\n.address_size 64\\n.visible .entry fill(.param .u64 at) { ret; }";
\t\t\tShaderModule cuMod = ShaderModule(ShaderFormat.CUDA, ShaderReflection("fill", GPUShaderStage.Compute, 64), ptx);
\t\t\tcPipe = cu.createComputePipeline(cuMod, "saxpy.cu");
\t\t\tGPUCommandEncoder cEnc = cu.createCommandEncoder("cu-work");
\t\t\tcEnc.beginComputePass();
\t\t\tcEnc.setComputePipeline(cPipe.id);
\t\t\tcEnc.bindBuffer(0, cBuf.id, 0);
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
\tif (nat == GPUBackendKind.D3D12 && ownBackend) {
\t\tConsole.print("win-all-ok");
\t}
}
"""

LINUX_VK_CUDA_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.CUDABackend;
import Library.GPU.Device;
import Library.GPU.NativeDevice;
import Library.GPU.Settings;
import Library.GPU.ShaderModule;
import Library.GPU.VulkanBackend;

void main() {
\tGPUBackendKind nat = nativeBackendKind();
\tbool ok = nat == GPUBackendKind.Vulkan
\t\t&& isBackendAvailable(GPUBackendKind.Vulkan)
\t\t&& !isBackendAvailable(GPUBackendKind.CUDA)
\t\t&& isBackendAvailable(GPUBackendKind.Software)
\t\t&& !isBackendAvailable(GPUBackendKind.D3D12);
\tGPUDevice vk = openNativeDevice();
\ttry {
\t\tGPUDevice cu = GPUDevice.create(CUDABackend.open());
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
                res = build.build(pkg, gpu_app_store(), jobs=4, language=LANGUAGE, target="android")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                c_files = [
                    Path(p) for p in res.outputs
                    if any(tok in p for tok in ("RawVulkan", "Vulkan", "Library.GPU.Native", "VkAndroidTest"))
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
        """D3D12 + DXGI 1.6, Vulkan 1.3, and CUDA compile cleanly for `target=windows` to real x86_64 COFF objects."""
        zig = find_zig_bin()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "WinAllGpuTest", WINDOWS_ALL_BACKENDS_SRC)
            with cross_target_sdkroot("windows", tmp) as inc:
                res = build.build(pkg, gpu_app_store(), jobs=4, language=LANGUAGE, target="windows")
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                c_files = [
                    Path(p) for p in res.outputs
                    if any(tok in p for tok in ("D3D12", "Vulkan", "CUDA", "Library.GPU.Native", "WinAllGpuTest"))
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
        """Linux dispatch (`Vulkan` default + `CUDA` compute) passes strict ISO C11 `-pedantic-errors` with musl's headers."""
        with tempfile.TemporaryDirectory() as td, real_headers.system("linux", self) as sdk:
            tmp = Path(td)
            pkg = make_gpu_app(tmp, "LinuxGpuTest", LINUX_VK_CUDA_SRC)
            with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(tmp / "cc-musl", sdk.compiler)}):
                res = build.build(pkg, gpu_app_store(), jobs=4, language=LANGUAGE, target="linux", processor=sdk.processor)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            c_files = sorted((pkg / "build" / f"linux-{sdk.processor}").glob("Library.GPU.*.c"))
            self.assertGreaterEqual(len(c_files), 10, f"expected >= 10 Linux GPU C files, got {len(c_files)}")
            sdk.compile(list(map(str, c_files)), tmp)


LIVE_KERNELS_SRC = """@gpu(vertex) public f32x4 pulledVert(ReadBuffer<f32x4> verts) {
\treturn verts[GPU.vertexIndex()];
}

@gpu(pixel) public f32x4 tintedFrag(f32x4 tint) {
\tf32x4 at = GPU.pixelPosition();
\treturn f32x4(tint.x, tint.y, (at.x + at.y) / 128.0, tint.w);
}

@gpu(compute) public void mixCompute(ReadBuffer<u32> src, ReadWriteBuffer<u32> dst, u32 count) {
\tu32 i = GPU.globalId().x;
\tif (i < count) {
\t\tdst[i] = src[i] * 3 + i;
\t}
}

// Uses fewer resources than the other kernels of its module.
@gpu(compute) public void spinCompute(ReadWriteBuffer<u32> dst) {
\tu32 i = GPU.globalId().x;
\tu32 x = dst[i];
\tfor (u32 k = 0; k < 30000000; k += 1) {
\t\tx = x * 1664525 + 1013904223;
\t}
\tdst[i] = x;
}
"""

LIVE_SCENES_SRC = """import Library.Core.Bytes.Bytes;
import Library.Core.Memory.Runtime;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.GPU.FrameStream;
import Library.Core.Collections.Handle;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;
import Library.Geometry.Rect;

const i32 W = 64;
const i32 H = 48;

/// The largest difference between two byte arrays, or 256 if their lengths differ.
i32 difference(MemoryRange<u8> a, MemoryRange<u8> b) {
\ti32 worst = a.length == b.length ? 0 : 256;
\tfor (i64 i = 0; i < a.length && worst < 256; i += 1) {
\t\tworst = Math.max(worst, Math.abs(i32(a[i]) - i32(b[i])));
\t}
\treturn worst;
}

/// Three dispatches in one pass, each reading what the one before wrote, then a copy to a buffer the CPU reads.
MemoryRange<u8> runCompute(GPUDevice dev, ShaderModule shader) {
\ti64 bytes = 4000;
\tGPUComputePipeline pipe = dev.createComputePipeline(shader, "mix"); try {
\tGPUBuffer a = dev.createBuffer(bytes, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {
\tGPUBuffer b = dev.createBuffer(bytes, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
\tGPUBuffer c = dev.createBuffer(bytes, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ); try {
\t\tMemoryRange<u8> seed = MemoryRange.allocate<u8>(bytes);
\t\tfor (i64 i = 0; i < bytes / 4; i += 1) {
\t\t\tBytes.writeU32LE(seed, i * 4, u32(i * 7 + 1));
\t\t}
\t\ta.writeBytes(0, seed);
\t\tb.writeBytes(0, seed);
\t\tMemoryRange<u8> count = MemoryRange.allocate<u8>(4);
\t\tBytes.writeU32LE(count, 0, 990);
\t\tGPUCommandEncoder enc = dev.createCommandEncoder("compute");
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
MemoryRange<u8> runRender(GPUDevice dev, ShaderModule vs, ShaderModule fs) {
\tGPURenderPipeline pipe = dev.createRenderPipeline(RenderPipelineDesc(vs, fs, depthStencil = DepthStencilState(GPUFormat.D32Float, depthWrite = true), label = "live")); try {
\tGPUTexture color = dev.createTexture(W, H, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
\tGPUTexture depth = dev.createTexture(W, H, GPUFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET); try {
\tGPUBuffer verts = dev.createBuffer(6 * 16, BUFFER_USAGE_STORAGE); try {
\t\tVector<f32> at = [-0.75, -0.75, 0.5, 0.75, -0.75, 0.5, -0.25, 0.875, 0.5, -0.5, -0.5, 0.25, 1.0, 0.0, 0.75, -0.5, 0.5, 0.25];
\t\tMemoryRange<u8> v = MemoryRange.allocate<u8>(6 * 16);
\t\tMemoryRange<u8> tint = MemoryRange.allocate<u8>(16);
\t\tfor (i64 i = 0; i < 6; i += 1) {
\t\t\tfor (i64 k = 0; k < 4; k += 1) {
\t\t\t\tBytes.writeF32LE(v, i * 16 + k * 4, k < 3 ? at[i * 3 + k] : 1.0);
\t\t\t}
\t\t}
\t\tverts.writeBytes(0, v);
\t\tGPUCommandEncoder enc = dev.createCommandEncoder("scene");
\t\tenc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(color.id, clearColor = f64x4(0.125, 0.25, 0.5, 1.0))], DepthStencilAttachmentDesc(depth.id)));
\t\tenc.setRenderPipeline(pipe.id);
\t\tfor (i32 t = 0; t < 2; t += 1) {
\t\t\tenc.bindBuffer(0, verts.id, i64(t) * 48);
\t\t\tBytes.writeF32LE(tint, 0, t == 0 ? 1.0 : 0.0);
\t\t\tBytes.writeF32LE(tint, 4, 0.25 + f32(t) * 0.5);
\t\t\tBytes.writeF32LE(tint, 12, 1.0);
\t\t\tenc.setPushConstants(0, SHADER_STAGE_PIXEL, tint);
\t\t\tenc.draw(3);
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

/// Whether submitting returns before the work is done, whether a read waits for it, and whether a write after
/// that arrives.
void runQueue(GPUDevice dev, ShaderModule spin) {
\tGPUComputePipeline pipe = dev.createComputePipeline(spin, "spin"); try {
\tGPUBuffer work = dev.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
\t\tMemoryRange<u8> word = MemoryRange.allocate<u8>(4);
\t\twork.writeBytes(0, MemoryRange.allocate<u8>(256));
\t\tbool early = false;
\t\tfor (i32 i = 0; i < 3; i += 1) {
\t\t\tGPUCommandEncoder enc = dev.createCommandEncoder("spin");
\t\t\tenc.beginComputePass();
\t\t\tenc.setComputePipeline(pipe.id);
\t\t\tenc.bindBuffer(0, work.id);
\t\t\tenc.dispatch(1);
\t\t\tenc.endComputePass();
\t\t\ti64 ticket = dev.queue.submit(enc.finish());
\t\t\tearly = early || dev.queue.poll() < ticket;
\t\t}
\t\tbool ran = Bytes.readU32LE(work.readBytes(0, 4), 0) != 0;
\t\tBytes.writeU32LE(word, 0, 77);
\t\twork.writeBytes(4, word);
\t\tConsole.print(f"submit returns early: {early}, kernel ran: {ran}, later write: {Bytes.readU32LE(work.readBytes(4, 4), 0)}");
\t} finally { work.close(); } } finally { pipe.close(); }
}

/// Presents a frame that keeps the device busy for longer than a refresh period and one that doesn't.
void runFrames(GPUDevice dev, ShaderModule spin) {
\tGPUComputePipeline pipe = dev.createComputePipeline(spin, "spin"); try {
\tGPUBuffer work = dev.createBuffer(256, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {
\tIGPUSwapchain chain = dev.createSwapchain(SwapchainDesc(16, 16)); try {
\t\tchain.frameStream.displayRateHz = 59.94;
\t\twork.writeBytes(0, MemoryRange.allocate<u8>(256));
\t\tfor (i32 i = 0; i < 3; i += 1) {
\t\t\tSwapchainFrame? frame = chain.acquireNextDrawable(dev.queue.poll());
\t\t\tif (frame == null) {
\t\t\t\tthrow StateError("no swapchain image");
\t\t\t}
\t\t\tGPUCommandEncoder enc = dev.createCommandEncoder("frame");
\t\t\tif (i == 0) {
\t\t\t\tenc.beginComputePass();
\t\t\t\tenc.setComputePipeline(pipe.id);
\t\t\t\tenc.bindBuffer(0, work.id);
\t\t\t\tenc.dispatch(1);
\t\t\t\tenc.endComputePass();
\t\t\t}
\t\t\tdev.queue.waitFor(dev.queue.submitAndPresent(enc.finish(), chain, frame));
\t\t}
\t\tFrameTiming slow = chain.frameStream[0];
\t\tFrameTiming quick = chain.frameStream[1];
\t\tConsole.print(f"slow frame late: {slow.overBudget && (slow.finishedNs || 0) > slow.presentNs}, quick frame late: {quick.overBudget}, finish time known: {quick.acquireNs > 0 && (quick.finishedNs || 0) >= quick.acquireNs}");
\t} finally { chain.close(); } } finally { work.close(); } } finally { pipe.close(); }
}

/// The software device with the same shaders written for the CPU.
GPUDevice openSoftware() {
\tSoftwareBackend sw = SoftwareBackend();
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
\t\t\tc.writeBufferU32(1, i * 4, c.readBufferU32(0, i * 4) * 3 + u32(i));
\t\t}
\t});
\treturn GPUDevice.create(sw, GPULimits());
}

/// Runs every scene on `gpu` and on the software device and prints how they compare.
void runLive(GPUDevice gpu, ShaderModule mix, ShaderModule vert, ShaderModule frag, ShaderModule spin, bool frames) {
\tGPUDevice cpu = openSoftware(); try {
\t\tConsole.print(f"on {gpu.adapterInfo.name}");
\t\tConsole.print(f"compute differs by {difference(runCompute(gpu, mix), runCompute(cpu, ShaderModule.fromSoftware("mix", GPUShaderStage.Compute, 64)))}");
\t\ti32 render = difference(runRender(gpu, vert, frag), runRender(cpu, ShaderModule.fromSoftware("vert", GPUShaderStage.Vertex), ShaderModule.fromSoftware("frag", GPUShaderStage.Pixel)));
\t\tConsole.print(f"render within a rounding step: {render <= 1}");
\t\trunQueue(gpu, spin);
\t\tif (frames) {
\t\t\trunFrames(gpu, spin);
\t\t}
\t\tConsole.print(f"allocations in 20 frames: {countDrawnFrames(gpu, mix, vert, frag)}");
\t} finally { cpu.close(); }
}
""" + FRAME_COUNT_SRC

LIVE_VULKAN_SRC = """import Library.GPU.NativeDevice;
import Library.System.Env;
import Library.System.File;
""" + LIVE_SCENES_SRC + """
ShaderModule kernel(string name, GPUShaderStage stage, i32 group = 1) {
\treturn ShaderModule.fromSPIRV(f"LiveKernels_qMain_q{name}", stage, File.readBytes(Env.get("LIVE_SPIRV") || ""), group);
}

void main() {
\tGPUDevice gpu = createForBackend(GPUBackendKind.Vulkan); try {
\t\trunLive(gpu, kernel("mixCompute", GPUShaderStage.Compute, 64), kernel("pulledVert", GPUShaderStage.Vertex), kernel("tintedFrag", GPUShaderStage.Pixel), kernel("spinCompute", GPUShaderStage.Compute, 64), true);
\t} finally { gpu.close(); }
}
"""

# Compiles HLSL with the compiler that comes with Windows.
HLSL_KERNEL_SRC = """
MemoryRange<u8> compileHlsl(string name, string profile, string source) {
\tvar (status, code, errors) = D3DCompile(source.toBytes(), null, null, null, "main", profile, 0, 0);
\tID3DBlob? blob = code || errors;
\tif (blob == null) {
\t\tthrow StateError(f"D3DCompile {name}: {status}");
\t}
\tMemoryRange<u8> made = MemoryRange.allocate<u8>(i64(ID3DBlob_GetBufferSize(blob)));
\tID3DBlob_GetBufferPointer(blob).copyBytesAt(0, made);
\tif (code == null) {
\t\tthrow StateError(f"D3DCompile {name}: {string.fromBytes(made)}");
\t}
\treturn made;
}
"""

LIVE_D3D12_SRC = """import Library.GPU.NativeDevice;
import LiveD3d12.RawHlsl;
""" + LIVE_SCENES_SRC + HLSL_KERNEL_SRC + """
ShaderModule kernel(string name, GPUShaderStage stage, string profile, string source, i32 group = 1) {
\treturn ShaderModule.fromDXIL(name, stage, compileHlsl(name, profile, source), group);
}

void main() {
\tGPUDevice gpu = createForBackend(GPUBackendKind.D3D12); try {
\t\trunLive(
\t\t\tgpu,
\t\t\tkernel("mix", GPUShaderStage.Compute, "cs_5_0", "ByteAddressBuffer a : register(t0); RWByteAddressBuffer b : register(u1); cbuffer N : register(b2) { uint n; }; [numthreads(64,1,1)] void main(uint3 id : SV_DispatchThreadID) { if (id.x < n) { b.Store(id.x * 4, a.Load(id.x * 4) * 3 + id.x); } }", 64),
\t\t\tkernel("vert", GPUShaderStage.Vertex, "vs_5_0", "ByteAddressBuffer verts : register(t0); float4 main(uint id : SV_VertexID) : SV_Position { return asfloat(verts.Load4(id * 16)); }"),
\t\t\tkernel("frag", GPUShaderStage.Pixel, "ps_5_0", "cbuffer Tint : register(b0) { float4 tint; }; float4 main(float4 at : SV_Position) : SV_Target { return float4(tint.x, tint.y, (at.x + at.y) / 128.0, tint.w); }"),
\t\t\tkernel("spin", GPUShaderStage.Compute, "cs_5_0", "RWByteAddressBuffer b : register(u0); [numthreads(64,1,1)] void main(uint3 id : SV_DispatchThreadID) { uint x = id.x; for (uint k = 0; k < 30000000; k += 1) { x = x * 1664525 + 1013904223; } b.Store(id.x * 4, x); }", 64),
\t\t\tfalse
\t\t);
\t} finally { gpu.close(); }
}
"""

LIVE_ADAPTER_SRC = """import Library.GPU.Device;
import Library.GPU.NativeDevice;

void main() {
\tGPUDevice gpu = openNativeDevice(); try {
\t\tConsole.print(f"{gpu.adapterInfo.name} runs on the CPU: {gpu.adapterInfo.isSoftware}, in its memory: {gpu.adapterInfo.unifiedMemory}");
\t} finally { gpu.close(); }
}
"""

HLSL_TOML = """[[native.bindings]]
module = "LiveD3d12.RawHlsl"
conventions = "hlsl"
conventions-file = "hlsl.btrd"
sdk-header = ["unknwnbase.h", "d3dcommon.h", "d3dcompiler.h"]
symbols = ["D3DCompile", "ID3DBlob_GetBufferPointer", "ID3DBlob_GetBufferSize"]

[native.bindings.overrides]
D3DCompile = { status = "none", parameters = { data = "buffer:data_size", defines = "nullable", include = "nullable", filename = "nullable_text", target = "text", entrypoint = "text", shader = "out", error_messages = "out" } }
ID3DBlob_GetBufferPointer = { result = "view:ForeignReadView" }
"""

HLSL_CONVENTION = r"""@extends(windows) @reader(c)
convention hlsl;

@syntax("__WIDL__")
syntax pp_false;
@syntax("__C89_NAMELESS", "__C89_NAMELESSUNIONNAME", "EXTERN_C")
syntax bare_ignored;
@map(pattern = "^(?:const\\s+)?D3D_SHADER_MACRO\\s*\\*$", name = "HlslMacros", ownership = "borrowed", nullable = "true", rawType = "Address<u8>", cType = "const D3D_SHADER_MACRO *", recTag = "*")
handle macros;
@map(pattern = "^ID3DInclude\\s*\\*$", name = "HlslInclude", ownership = "borrowed", nullable = "true", rawType = "Address<u8>", cType = "ID3DInclude *", recTag = "*")
handle include;
"""

# `mixCompute` and `spinCompute` above for a toolkit's compiler.
LIVE_CUDA_C = """extern "C" __global__ void mix(const unsigned int *src, unsigned int *dst, unsigned int count) {
\tunsigned int i = blockIdx.x * blockDim.x + threadIdx.x;
\tif (i < count) { dst[i] = src[i] * 3 + i; }
}
extern "C" __global__ void spin(unsigned int *dst) {
\tunsigned int i = blockIdx.x * blockDim.x + threadIdx.x;
\tunsigned int x = i;
\tfor (unsigned int k = 0; k < 30000000; k += 1) { x = x * 1664525 + 1013904223; }
\tdst[i] = x;
}
"""

LIVE_CUDA_SRC = """import LiveCuda.Kernels;
import Library.GPU.CUDABackend;
import Library.GPU.ShaderCalls;
import Library.System.Env;
import Library.System.File;
""" + LIVE_SCENES_SRC + """
/// The kernel that the program has for the device, or the one in the file that LIVE_PTX names.
ShaderModule kernel(GPUDevice gpu, string name) {
\tstring? file = Env.get("LIVE_PTX");
\tif (file != null) {
\t\treturn ShaderModule.fromEmbedded(ShaderFormat.CUDA, ShaderReflection(name, GPUShaderStage.Compute, workgroupX = 64), File.readBytes(file));
\t}
\tGPUBuffer any = gpu.createBuffer(256, BUFFER_USAGE_STORAGE); try {
\t\tShaderCalls shaders = ShaderCalls(gpu);
\t\treturn name == "mix" ? shaders.module(GPU.call(mixCompute, any.argument(), any.argument(), 1)) : shaders.module(GPU.call(spinCompute, any.argument()));
\t} finally { any.close(); }
}

/// Leaves argument 0 of a kernel out.
void runWithoutArgument(GPUDevice dev, ShaderModule mix) {
\tGPUComputePipeline pipe = dev.createComputePipeline(mix, "mix"); try {
\tGPUBuffer b = dev.createBuffer(256, BUFFER_USAGE_STORAGE); try {
\t\tGPUCommandEncoder enc = dev.createCommandEncoder("missing");
\t\tenc.beginComputePass();
\t\tenc.setComputePipeline(pipe.id);
\t\tenc.setPushConstants(2, SHADER_STAGE_COMPUTE, MemoryRange.allocate<u8>(4));
\t\tenc.bindBuffer(1, b.id);
\t\tenc.dispatch(1);
\t\tenc.endComputePass();
\t\tdev.queue.submit(enc.finish());
\t\tConsole.print("missing argument: no error");
\t} catch (StateError e) {
\t\tConsole.print(e.message());
\t} finally { b.close(); } } finally { pipe.close(); }
}

void main() {
\tGPUDevice cpu = openSoftware(); try {
\tGPUDevice gpu = GPUDevice.create(CUDABackend.open()); try {
\t\tConsole.print(f"on {gpu.adapterInfo.name}");
\t\tConsole.print(f"compute differs by {difference(runCompute(gpu, kernel(gpu, "mix")), runCompute(cpu, ShaderModule.fromSoftware("mix", GPUShaderStage.Compute, 64)))}");
\t\trunQueue(gpu, kernel(gpu, "spin"));
\t\trunWithoutArgument(gpu, kernel(gpu, "mix"));
\t\tConsole.print(f"allocations in 20 frames: {countFrames(gpu, kernel(gpu, "mix"), null, null, null)}");
\t} finally { gpu.close(); } } finally { cpu.close(); }
}
"""

LIVE_RESULT = [
    "compute differs by 0",
    "render within a rounding step: true",
    "submit returns early: true, kernel ran: true, later write: 77",
    "slow frame late: true, quick frame late: false, finish time known: true",
    "allocations in 20 frames: 0",
]


def compile_cuda(source: str) -> str | None:
    """The PTX that NVIDIA's CUDA Toolkit makes from CUDA C, or None without a toolkit. Apps can't rely on one."""
    toolkit = Path(os.environ.get("CUDA_PATH") or "/usr/local/cuda")
    library = next((p for sub in ("lib64", "lib") for p in sorted((toolkit / sub).glob("libnvrtc.so*"))), None)
    if library is None:
        return None
    nvrtc = ctypes.CDLL(str(library))
    program, size = ctypes.c_void_p(), ctypes.c_size_t()

    def call(name: str, *args: object) -> None:
        status = getattr(nvrtc, name)(*args)
        if status != 0:
            raise RuntimeError(f"{name} returned {status}")

    call("nvrtcCreateProgram", ctypes.byref(program), source.encode(), b"live.cu", 0, None, None)
    call("nvrtcCompileProgram", program, 0, None)
    call("nvrtcGetPTXSize", program, ctypes.byref(size))
    ptx = ctypes.create_string_buffer(size.value)
    call("nvrtcGetPTX", program, ptx)
    call("nvrtcDestroyProgram", ctypes.byref(program))
    return ptx.value.decode()


@unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a GPU")
class GpuLinuxLiveTests(unittest.TestCase):
    def test_cuda_gpu_agrees_with_the_software_device(self):
        """The compute scenes of the Vulkan test on CUDA: the driver compiles the PTX that btrc put in the program."""
        self.check_cuda()

    def test_ptx_of_the_cuda_toolkit_computes_the_same(self):
        ptx = compile_cuda(LIVE_CUDA_C)
        if ptx is None:
            self.skipTest("found no CUDA Toolkit, and this test has never run with one")
        self.check_cuda(ptx)

    def check_cuda(self, kernels: str = "") -> None:
        driver = find_cuda_driver()
        if driver is None:
            no_gpu("cuda", "found no NVIDIA driver with CUDA")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app = make_gpu_app(tmp, "LiveCuda", LIVE_CUDA_SRC)
            (app / "Kernels.btrc").write_text(LIVE_KERNELS_SRC)
            ptx = tmp / "live.ptx"
            ptx.write_text(kernels)
            with cross_target_sdkroot("linux", tmp):
                res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE)
            if res.diagnostics:
                raise RuntimeError("\n".join(map(str, res.diagnostics)))
            env = {**os.environ, **({"LIVE_PTX": str(ptx)} if kernels else {}), "LD_LIBRARY_PATH": str(driver)}
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=120, env=env)
        needs_gpu(proc)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        device, *lines = proc.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(lines, [
            "compute differs by 0",
            "submit returns early: true, kernel ran: true, later write: 77",
            "the shader's buffer 0 isn't bound (command 4, dispatch)",
            "allocations in 20 frames: 0",
        ])

    def test_vulkan_gpu_agrees_with_the_software_device(self):
        """A compute kernel, a render pass, readbacks and frame timing on this computer's GPU, without a window."""
        loader = find_vulkan_loader()
        if loader is None:
            no_gpu("vulkan", "found no Vulkan loader")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            kernels = build.build(make_gpu_app(tmp, "LiveKernels", LIVE_KERNELS_SRC), tmp / "kernels", jobs=4, language=LANGUAGE, target="spirv")
            self.assertEqual(kernels.diagnostics, [])
            spirv = next(Path(p) for p in kernels.outputs if p.endswith(".spv"))
            app = make_gpu_app(tmp, "LiveVulkan", LIVE_VULKAN_SRC)
            with cross_target_sdkroot("linux", tmp):
                res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            env = {**os.environ, "LIVE_SPIRV": str(spirv), "LD_LIBRARY_PATH": str(loader)}
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=120, env=env)
        needs_gpu(proc)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        device, *lines = proc.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(lines, LIVE_RESULT)

    def test_vulkan_tells_a_driver_for_the_cpu_from_a_gpu(self):
        """Mesa's lavapipe is a Vulkan driver that computes on the CPU."""
        loader = find_vulkan_loader()
        drivers = ["/run/opengl-driver/share/vulkan/icd.d/lvp_icd.x86_64.json", *glob.glob("/usr/share/vulkan/icd.d/lvp_icd*.json")]
        driver = next(filter(os.path.isfile, drivers), None)
        if loader is None or driver is None:
            no_gpu("lavapipe", "found no Vulkan loader or no lavapipe")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app = make_gpu_app(tmp, "LiveAdapter", LIVE_ADAPTER_SRC)
            with cross_target_sdkroot("linux", tmp):
                res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE)
            if res.diagnostics:
                raise RuntimeError("\n".join(map(str, res.diagnostics)))
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=60, env={**os.environ, "VK_DRIVER_FILES": driver, "LD_LIBRARY_PATH": str(loader)})
        if proc.returncode:
            raise RuntimeError(proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"^llvmpipe .* runs on the CPU: true, in its memory: true\n$")


def find_wine() -> Path | None:
    """Wine with its own Direct3D 12, which runs Windows programs on Linux."""
    for hit in [shutil.which("wine") or "/usr/bin/wine", *sorted(glob.glob("/nix/store/*-wine-wow64-*/bin/wine"), reverse=True)]:
        if Path(hit).is_file():
            return Path(hit)
    return None


def build_d3d12_program(tmp: Path, name: str, source: str) -> Path:
    """A Windows program of `source`, which can import `<name>.RawHlsl` to compile HLSL. Direct3D's debug layer looks on, where there is one."""
    app = make_gpu_app(tmp, name, with_layer(source, name))
    tables(app, HLSL_TOML.replace("LiveD3d12", name))
    (app / "hlsl.btrd").write_text(HLSL_CONVENTION)
    add_debug_layer(app, name)
    exe = tmp / f"{name}.exe"
    with cross_target_sdkroot("windows", tmp) as inc:
        res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE, target="windows")
        if res.diagnostics:
            raise RuntimeError("\n".join(map(str, res.diagnostics)))
        libraries = ["d3d12", "dxgi", "dxguid", "d3dcompiler_47", "dwmapi", "user32", "ole32", "ws2_32", "bcrypt"]
        # Use wmain at startup, but read the same MinGW method names as the Windows target did.
        link = [str(find_zig_bin()), "cc", "-target", "x86_64-windows-gnu", "-municode", "-UUNICODE", "-std=c11", "-w", "-isystem", str(inc), *(p for p in res.outputs if p.endswith(".c")), *map(str, app.glob("agility.c")), *(f"-l{n}" for n in libraries), "-o", str(exe)]
        made = subprocess.run(link, capture_output=True, text=True, timeout=300, env={**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(tmp / "zig")})
        if made.returncode:
            raise RuntimeError(made.stderr)
    return exe


def find_cuda_driver() -> Path | None:
    """The folder of NVIDIA's libcuda.so."""
    folders = ("/run/opengl-driver/lib", "/usr/lib/x86_64-linux-gnu", "/usr/lib64", "/usr/lib")
    return next((Path(each) for each in folders if (Path(each) / "libcuda.so").is_file()), None)


# What Wine and vkd3d, its Direct3D 12, write about a GPU that doesn't start. Everything else that they say stays off.
WINE_TELLS = {"WINEDEBUG": "fixme-all,err+all,warn+d3d,warn+d3d12,warn+dxgi,warn+vulkan", "VKD3D_DEBUG": "warn"}


def run_windows_program(exe: Path, tmp: Path, other_clears: int = 0) -> subprocess.CompletedProcess[str]:
    """Runs `exe` on Windows, or with Wine and no display. `driver_log` of the result has what Wine and vkd3d wrote.
    What Direct3D's debug layer found fails the test. `without_layer` says what `other_clears` is."""
    wine = find_wine()
    env = {k: x for k, x in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    env |= {"WINEPREFIX": str(tmp / "wine"), "WINE_D3D_CONFIG": "renderer=vulkan", **WINE_TELLS, "WINEDLLOVERRIDES": "mscoree,mshtml,winemenubuilder.exe="}
    if wine is None:
        ran = subprocess.run([exe], capture_output=True, text=True, timeout=300, env=env)
        ran.stdout = without_layer(ran.stdout, other_clears)
        return ran
    # Wine writes its own setup and font warnings to the host's stderr. Redirect inside Windows
    # so the test still sees every byte the program writes, including when it succeeds.
    errors = exe.with_suffix(".stderr")
    errors.unlink(missing_ok=True)
    ran = subprocess.run([wine, "cmd", "/d", "/c", exe.name, "2>", errors.name], cwd=exe.parent,
                         capture_output=True, text=True, errors="replace", timeout=300, env=env)
    if not errors.exists():
        raise RuntimeError(f"Wine did not launch {exe.name}: {ran.stderr}")
    ran.driver_log = "\n".join(line for line in ran.stderr.splitlines() if "Unsupported format" not in line)
    ran.stderr = errors.read_text()
    ran.stdout = without_layer(ran.stdout, other_clears)
    return ran


@unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
class GpuD3d12LiveTests(unittest.TestCase):
    def test_d3d12_gpu_agrees_with_the_software_device(self):
        """The scenes of the Vulkan test on Direct3D 12, without a window."""
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # One scene has a background of its own.
            proc = run_windows_program(build_d3d12_program(tmp, "LiveD3d12", LIVE_D3D12_SRC), tmp, other_clears=1)
        needs_gpu(proc)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        device, *lines = proc.stdout.splitlines()
        print(device, file=sys.stderr)
        # Without the frame times: `Clock` returns 0 on Windows.
        self.assertEqual(lines, LIVE_RESULT[:3] + LIVE_RESULT[4:])


if __name__ == "__main__":
    unittest.main()
