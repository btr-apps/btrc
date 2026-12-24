"""The numbers that `Library.GPU` has for formats and pipeline state are the ones in the headers of Metal, Vulkan and D3D12.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_codes.py
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_stdlib_gpu import GPU_STDLIB, _run_gpu_prog
from test_stdlib_gpu_xplat import find_mingw_include, find_vulkan_include, find_zig_bin

COMPARE = "Never Less Equal LessEqual Greater NotEqual GreaterEqual Always"
COMPARE_C = "NEVER LESS EQUAL LESS_OR_EQUAL GREATER NOT_EQUAL GREATER_OR_EQUAL ALWAYS"
VERTEX_C = ("R32_{f} R32G32_{f} R32G32B32_{f} R32G32B32A32_{f} R32_SINT R32G32_SINT R32G32B32_SINT R32G32B32A32_SINT "
            "R32_UINT R32G32_UINT R32G32B32_UINT R32G32B32A32_UINT R8G8B8A8_UNORM R16G16_{f} R16G16B16A16_{f} "
            "R16G16_UNORM R16G16B16A16_UNORM R8G8B8A8_SNORM ")

# For each function: the enum, what its names in the header start with, and the rest of each name in the order of the enum.
METAL = {
    "metalPixelFormat": ("GpuFormat", "MTLPixelFormat", "R8Unorm RG8Unorm RGBA8Unorm RGBA8Unorm_sRGB BGRA8Unorm BGRA8Unorm_sRGB R16Float "
                         "RG16Float RGBA16Float R32Float RG32Float RGBA32Float R32Uint RG32Uint RGBA32Uint RGB10A2Unorm Depth32Float "
                         "Depth32Float_Stencil8 Depth32Float_Stencil8 R16Unorm RGBA16Unorm R16Uint R32Sint"),
    "metalBlendFactor": ("GpuBlendFactor", "MTLBlendFactor", "Zero One SourceColor OneMinusSourceColor SourceAlpha OneMinusSourceAlpha "
                         "DestinationColor OneMinusDestinationColor DestinationAlpha OneMinusDestinationAlpha SourceAlphaSaturated "
                         "BlendColor OneMinusBlendColor"),
    "metalBlendOp": ("GpuBlendOp", "MTLBlendOperation", "Add Subtract ReverseSubtract Min Max"),
    "metalCompareOp": ("GpuCompareOp", "MTLCompareFunction", COMPARE),
    "metalCullMode": ("GpuCullMode", "MTLCullMode", "None Front Back"),
    "metalTopology": ("GpuTopology", "MTLPrimitiveType", "Point Line LineStrip Triangle TriangleStrip"),
    "metalLoadOp": ("GpuLoadOp", "MTLLoadAction", "DontCare Load Clear"),
    "metalStoreOp": ("GpuStoreOp", "MTLStoreAction", "DontCare Store"),
    "metalFilterMode": ("GpuFilterMode", "MTLSamplerMinMagFilter", "Nearest Linear"),
    "metalAddressMode": ("GpuAddressMode", "MTLSamplerAddressMode", "ClampToEdge Repeat MirrorRepeat ClampToBorderColor"),
    "metalVertexFormat": ("VertexFormat", "MTLVertexFormat", "Float Float2 Float3 Float4 Int Int2 Int3 Int4 UInt UInt2 UInt3 UInt4 "
                          "UChar4Normalized Half2 Half4 UShort2Normalized UShort4Normalized Char4Normalized UInt1010102Normalized"),
    "metalVertexStepFunction": ("VertexStepMode", "MTLVertexStepFunction", "PerVertex PerInstance"),
    "metalFrontFaceWinding": ("FrontFaceWinding", "MTLWinding", "CounterClockwise Clockwise"),
    "metalStencilOp": ("GpuStencilOp", "MTLStencilOperation",
                       "Keep Zero Replace IncrementClamp DecrementClamp Invert IncrementWrap DecrementWrap"),
    "metalBorderColor": ("GpuBorderColor", "MTLSamplerBorderColor", "TransparentBlack OpaqueBlack OpaqueWhite"),
    "metalTextureDimension": ("GpuTextureDimension", "MTLTextureType", "1D 2D 2DArray 3D Cube"),
}
VULKAN = {
    "vulkanFormat": ("GpuFormat", "VK_FORMAT_", "R8_UNORM R8G8_UNORM R8G8B8A8_UNORM R8G8B8A8_SRGB B8G8R8A8_UNORM B8G8R8A8_SRGB R16_SFLOAT "
                     "R16G16_SFLOAT R16G16B16A16_SFLOAT R32_SFLOAT R32G32_SFLOAT R32G32B32A32_SFLOAT R32_UINT R32G32_UINT R32G32B32A32_UINT "
                     "A2B10G10R10_UNORM_PACK32 D32_SFLOAT D24_UNORM_S8_UINT D32_SFLOAT_S8_UINT R16_UNORM R16G16B16A16_UNORM R16_UINT R32_SINT"),
    "vulkanBlendFactor": ("GpuBlendFactor", "VK_BLEND_FACTOR_", "ZERO ONE SRC_COLOR ONE_MINUS_SRC_COLOR SRC_ALPHA ONE_MINUS_SRC_ALPHA DST_COLOR "
                          "ONE_MINUS_DST_COLOR DST_ALPHA ONE_MINUS_DST_ALPHA SRC_ALPHA_SATURATE CONSTANT_COLOR ONE_MINUS_CONSTANT_COLOR"),
    "vulkanBlendOp": ("GpuBlendOp", "VK_BLEND_OP_", "ADD SUBTRACT REVERSE_SUBTRACT MIN MAX"),
    "vulkanCompareOp": ("GpuCompareOp", "VK_COMPARE_OP_", COMPARE_C),
    "vulkanCullMode": ("GpuCullMode", "VK_CULL_MODE_", "NONE FRONT_BIT BACK_BIT"),
    "vulkanTopology": ("GpuTopology", "VK_PRIMITIVE_TOPOLOGY_", "POINT_LIST LINE_LIST LINE_STRIP TRIANGLE_LIST TRIANGLE_STRIP"),
    "vulkanLoadOp": ("GpuLoadOp", "VK_ATTACHMENT_LOAD_OP_", "DONT_CARE LOAD CLEAR"),
    "vulkanStoreOp": ("GpuStoreOp", "VK_ATTACHMENT_STORE_OP_", "DONT_CARE STORE"),
    "vulkanFilterMode": ("GpuFilterMode", "VK_FILTER_", "NEAREST LINEAR"),
    "vulkanAddressMode": ("GpuAddressMode", "VK_SAMPLER_ADDRESS_MODE_", "CLAMP_TO_EDGE REPEAT MIRRORED_REPEAT CLAMP_TO_BORDER"),
    "vulkanShaderStage": ("GpuShaderStage", "VK_SHADER_STAGE_", "VERTEX_BIT FRAGMENT_BIT COMPUTE_BIT"),
    "vulkanResourceState": ("GpuResourceState", "VK_IMAGE_LAYOUT_", "UNDEFINED TRANSFER_SRC_OPTIMAL TRANSFER_DST_OPTIMAL "
                            "SHADER_READ_ONLY_OPTIMAL GENERAL COLOR_ATTACHMENT_OPTIMAL PRESENT_SRC_KHR"),
    "vulkanVertexFormat": ("VertexFormat", "VK_FORMAT_", VERTEX_C.format(f="SFLOAT") + "A2B10G10R10_UNORM_PACK32"),
    "vulkanVertexStepFunction": ("VertexStepMode", "VK_VERTEX_INPUT_RATE_", "VERTEX INSTANCE"),
    "vulkanFrontFaceWinding": ("FrontFaceWinding", "VK_FRONT_FACE_", "COUNTER_CLOCKWISE CLOCKWISE"),
    "vulkanStencilOp": ("GpuStencilOp", "VK_STENCIL_OP_", "KEEP ZERO REPLACE INCREMENT_AND_CLAMP DECREMENT_AND_CLAMP INVERT "
                        "INCREMENT_AND_WRAP DECREMENT_AND_WRAP"),
    "vulkanBorderColor": ("GpuBorderColor", "VK_BORDER_COLOR_FLOAT_", "TRANSPARENT_BLACK OPAQUE_BLACK OPAQUE_WHITE"),
    "vulkanTextureDimension": ("GpuTextureDimension", "VK_IMAGE_VIEW_TYPE_", "1D 2D 2D_ARRAY 3D CUBE"),
    "vulkanPresentMode": ("GpuPresentMode", "VK_PRESENT_MODE_", "FIFO_KHR IMMEDIATE_KHR MAILBOX_KHR"),
    "vulkanColorSpace": ("GpuColorSpace", "VK_COLOR_SPACE_", "SRGB_NONLINEAR_KHR DISPLAY_P3_NONLINEAR_EXT HDR10_ST2084_EXT "
                         "EXTENDED_SRGB_LINEAR_EXT"),
}
D3D12 = {
    "dxgiFormat": ("GpuFormat", "DXGI_FORMAT_", "R8_UNORM R8G8_UNORM R8G8B8A8_UNORM R8G8B8A8_UNORM_SRGB B8G8R8A8_UNORM B8G8R8A8_UNORM_SRGB "
                   "R16_FLOAT R16G16_FLOAT R16G16B16A16_FLOAT R32_FLOAT R32G32_FLOAT R32G32B32A32_FLOAT R32_UINT R32G32_UINT R32G32B32A32_UINT "
                   "R10G10B10A2_UNORM D32_FLOAT D24_UNORM_S8_UINT D32_FLOAT_S8X24_UINT R16_UNORM R16G16B16A16_UNORM R16_UINT R32_SINT"),
    "d3d12BlendFactor": ("GpuBlendFactor", "D3D12_BLEND_", "ZERO ONE SRC_COLOR INV_SRC_COLOR SRC_ALPHA INV_SRC_ALPHA DEST_COLOR INV_DEST_COLOR "
                         "DEST_ALPHA INV_DEST_ALPHA SRC_ALPHA_SAT BLEND_FACTOR INV_BLEND_FACTOR"),
    "d3d12BlendOp": ("GpuBlendOp", "D3D12_BLEND_OP_", "ADD SUBTRACT REV_SUBTRACT MIN MAX"),
    "d3d12CompareOp": ("GpuCompareOp", "D3D12_COMPARISON_FUNC_", COMPARE_C.replace("_OR_", "_")),
    "d3d12CullMode": ("GpuCullMode", "D3D12_CULL_MODE_", "NONE FRONT BACK"),
    "d3d12Topology": ("GpuTopology", "D3D_PRIMITIVE_TOPOLOGY_", "POINTLIST LINELIST LINESTRIP TRIANGLELIST TRIANGLESTRIP"),
    "d3d12FilterMode": ("GpuFilterMode", "D3D12_FILTER_TYPE_", "POINT LINEAR"),
    "d3d12AddressMode": ("GpuAddressMode", "D3D12_TEXTURE_ADDRESS_MODE_", "CLAMP WRAP MIRROR BORDER"),
    "d3d12ResourceState": ("GpuResourceState", "D3D12_RESOURCE_STATE_", "COMMON COPY_SOURCE COPY_DEST ALL_SHADER_RESOURCE UNORDERED_ACCESS "
                           "RENDER_TARGET PRESENT"),
    "d3d12VertexFormat": ("VertexFormat", "DXGI_FORMAT_", VERTEX_C.format(f="FLOAT") + "R10G10B10A2_UNORM"),
    "d3d12StencilOp": ("GpuStencilOp", "D3D12_STENCIL_OP_", "KEEP ZERO REPLACE INCR_SAT DECR_SAT INVERT INCR DECR"),
    "d3d12TextureDimension": ("GpuTextureDimension", "D3D12_SRV_DIMENSION_", "TEXTURE1D TEXTURE2D TEXTURE2DARRAY TEXTURE3D TEXTURECUBE"),
    "d3d12ColorSpace": ("GpuColorSpace", "DXGI_COLOR_SPACE_", "RGB_FULL_G22_NONE_P709 CUSTOM RGB_FULL_G2084_NONE_P2020 RGB_FULL_G10_NONE_P709"),
}


def find_webgpu_header() -> str | None:
    """The text of webgpu.h, which has the names of WebGPU's enums: OneMinusSrcAlpha for "one-minus-src-alpha"."""
    found = sorted(glob.glob("/nix/store/*-wgpu-native-*/include/webgpu/webgpu.h"))
    return Path(found[-1]).read_text() if found else None


class GpuCodeTests(unittest.TestCase):
    def _assert_numbers(self, functions: dict[str, tuple[str, str, str]], includes: str, compiler: list[str]) -> None:
        """Compiles a file that says that each name in the header has the number that btrc prints for it."""
        source = (GPU_STDLIB / "Formats.btrc").read_text() + (GPU_STDLIB / "PipelineState.btrc").read_text()
        calls, names = [], []
        for function, (enum, start, rest) in functions.items():
            values = re.findall(r"(\w+) = \d+", re.search(rf"public enum {enum} : u8 \{{(.*?)\}}", source)[1])
            calls += [f"\tConsole.print({function}({enum}.{value}));\n" for value in values]
            names += [start + name for name in rest.split()]
            self.assertEqual(len(calls), len(names), function)
        printed = _run_gpu_prog("import Library.GPU.{Formats, PipelineState};\n\nvoid main() {\n" + "".join(calls) + "}\n")
        with tempfile.TemporaryDirectory() as raw:
            check = Path(raw) / ("check.m" if "objective-c" in compiler else "check.c")
            check.write_text(includes + "".join(
                f'_Static_assert((long long)({name}) == {number}LL, "{name} is not {number}");\n'
                for name, number in zip(names, printed, strict=True)))
            done = subprocess.run([*compiler, "-c", str(check), "-o", str(Path(raw) / "check.o")], capture_output=True, text=True, timeout=300,
                                  env={**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(Path(raw) / "zig")})
            self.assertEqual(done.returncode, 0, done.stderr)

    @unittest.skipUnless(sys.platform == "darwin", "Metal's headers come with Xcode")
    def test_metal(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("SDKROOT", "DEVELOPER_DIR")}
        sdk = subprocess.run(["/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"], capture_output=True, text=True, env=clean)
        if sdk.returncode:
            self.skipTest("this Mac has no macOS SDK")
        self._assert_numbers(METAL, "#import <Metal/Metal.h>\n", [
            "/usr/bin/env", "-u", "SDKROOT", "-u", "DEVELOPER_DIR", "/usr/bin/clang", "-isysroot", sdk.stdout.strip(), "-x", "objective-c"])

    def test_vulkan(self):
        include = find_vulkan_include()
        if include is None:
            self.skipTest("found no Vulkan headers")
        self._assert_numbers(VULKAN, "#include <vulkan/vulkan_core.h>\n", ["cc", "-idirafter", str(include)])

    def test_d3d12(self):
        zig, include = find_zig_bin(), find_mingw_include()
        if zig is None or include is None:
            self.skipTest("found no zig with the headers of Windows")
        self._assert_numbers(D3D12, "#define COBJMACROS\n#include <windows.h>\n#include <d3d12.h>\n#include <dxgi1_4.h>\n",
                             [str(zig), "cc", "-target", "x86_64-windows-gnu"])

    def test_webgpu_format_names(self):
        header = find_webgpu_header()
        if header is None:
            self.skipTest("found no webgpu.h in the Nix store")
        source = (GPU_STDLIB / "Formats.btrc").read_text()
        rows = re.findall(r'case GpuFormat\.\w+:\s+return FormatFacts\("([^"]+)"', source)
        there = {name.lower() for name in re.findall(r"\bWGPUTextureFormat_(\w+) =", header)}
        # The feature "texture-formats-tier1" brought these two, and the header is older.
        self.assertEqual([name for name in rows if name.replace("-", "") not in there], ["r16unorm", "rgba16unorm"])
        self.assertEqual(len(rows), 23)


if __name__ == "__main__":
    unittest.main()
