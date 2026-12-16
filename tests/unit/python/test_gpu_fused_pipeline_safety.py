"""ASan/UBSan safety tests for GPU fused pipelines and 64-bit pixel/byte overflow guards."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.native import ProviderSources
from tests.harness.runner import BTRC_TRANSPILE_TIMEOUT
from tests.harness.toolchains import HOST_C_COMPILERS
from tests.unit.python.native_import_fixtures import apple_environment

ROOT = Path(__file__).resolve().parents[3]


def _host_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    base = apple_environment() if sys.platform == "darwin" else dict(os.environ)
    if extra:
        base.update(extra)
    return base


def _asan_cc() -> str:
    """Return a host C compiler that ships ASan/UBSan runtimes."""
    if sys.platform == "darwin":
        return "/usr/bin/clang"
    for cc in HOST_C_COMPILERS:
        if "clang" in Path(cc).name:
            return cc
    return HOST_C_COMPILERS[0]


def _run_cc(args: list[str], cwd: Path = ROOT, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    env = _host_env() if args and args[0] == "/usr/bin/clang" else None
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


@pytest.mark.skipif(sys.platform != "darwin", reason="Metal driver runs on macOS")
@pytest.mark.parametrize("arc_flag", [[], ["-fobjc-arc"]])
def test_metal_fused_pipeline_cache_survives_stack_clobber_under_asan(tmp_path: Path, arc_flag: list[str]) -> None:
    """Fused Metal pipelines must deep-copy their synthesized shader descriptor off the stack.

    Before this fix, btrcMetalFusedPipelineCreate stored &synth (a stack local) into
    pipeline->shaders[0] and cached the pipeline on the device; the next dispatch from
    another stack frame triggered stack-use-after-return under ASan.
    """
    driver_c = tmp_path / "metal_fused_asan.c"
    driver_c.write_text(
        """
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "btrc_gpu_driver.h"

static const char STAGE_ADD_MSL[] =
    "#include <metal_stdlib>\\n"
    "using namespace metal;\\n"
    "static inline float stage_add(uint3 gid, float val, constant uint8_t* u) {\\n"
    "  (void)gid; (void)u;\\n"
    "  return val + 1.0f;\\n"
    "}\\n";

static const char STAGE_MUL_MSL[] =
    "#include <metal_stdlib>\\n"
    "using namespace metal;\\n"
    "static inline float stage_mul(uint3 gid, float val, constant uint8_t* u) {\\n"
    "  (void)gid; (void)u;\\n"
    "  return val * 2.0f;\\n"
    "}\\n";

__attribute__((noinline)) static void clobber_stack_frame(void) {
    volatile uint8_t poison[16384];
    for (size_t i = 0; i < sizeof poison; i++) {
        poison[i] = (uint8_t)(0xA5u ^ (i & 0xFFu));
    }
    (void)poison[0];
}

__attribute__((noinline)) static bool run_fused_pass(
    BtrcGpuDevice* dev,
    const BtrcGpuShaderDescriptor** stages,
    BtrcGpuBuffer* srcBuf,
    BtrcGpuBuffer* dstBuf,
    uint32_t count) {
    BtrcGpuError err;
    memset(&err, 0, sizeof err);
    BtrcGpuBatch* batch = btrc_gpu_batch_begin(dev, &err);
    if (batch == NULL) {
        fprintf(stderr, "batch_begin failed: %s\\n", err.message);
        return false;
    }
    BtrcGpuArguments args[2];
    memset(args, 0, sizeof args);
    args[0].shaders[0] = stages[0];
    args[1].shaders[0] = stages[1];
    bool ok = btrc_gpu_batch_dispatch_fused(
        batch, 2u, stages, args, NULL, NULL, srcBuf, dstBuf, count, 1u, (uint32_t)sizeof(float), &err);
    if (!ok) {
        fprintf(stderr, "dispatch_fused failed: %s\\n", err.message);
        btrc_gpu_batch_discard(batch);
        return false;
    }
    BtrcGpuFence* fence = btrc_gpu_batch_submit(batch, &err);
    if (fence == NULL) {
        fprintf(stderr, "batch_submit failed: %s\\n", err.message);
        return false;
    }
    BtrcGpuFenceState st = btrc_gpu_fence_wait(fence, UINT64_MAX, &err);
    btrc_gpu_fence_destroy(fence);
    if (st != BTRC_GPU_FENCE_SIGNALED) {
        fprintf(stderr, "fence_wait failed: %s\\n", err.message);
        return false;
    }
    return true;
}

int main(void) {
    if (!btrc_gpu_available(BTRC_GPU_BACKEND_METAL)) {
        printf("NO_METAL_DEVICE\\n");
        return 0;
    }
    BtrcGpuDeviceDescriptor ddesc;
    memset(&ddesc, 0, sizeof ddesc);
    ddesc.backend = BTRC_GPU_BACKEND_METAL;
    BtrcGpuError err;
    memset(&err, 0, sizeof err);
    BtrcGpuDevice* dev = btrc_gpu_device_open(&ddesc, &err);
    assert(dev != NULL);

    const uint32_t count = 64u;
    BtrcGpuBufferDescriptor bdesc;
    memset(&bdesc, 0, sizeof bdesc);
    bdesc.size = (uint64_t)count * sizeof(float);
    bdesc.usage = BTRC_GPU_BUFFER_STORAGE | BTRC_GPU_BUFFER_COPY_SOURCE | BTRC_GPU_BUFFER_COPY_DESTINATION;
    bdesc.storage = BTRC_GPU_STORAGE_SHARED;
    BtrcGpuBuffer* src = btrc_gpu_buffer_create(dev, &bdesc, &err);
    BtrcGpuBuffer* dst = btrc_gpu_buffer_create(dev, &bdesc, &err);
    assert(src != NULL && dst != NULL);

    float* inData = (float*)btrc_gpu_buffer_contents(src);
    float* outData = (float*)btrc_gpu_buffer_contents(dst);
    for (uint32_t i = 0; i < count; i++) {
        inData[i] = (float)i;
        outData[i] = -999.0f;
    }

    BtrcGpuShaderPayload pAdd = {
        .format = BTRC_GPU_PAYLOAD_MSL_SOURCE,
        .reserved = 0u,
        .data = STAGE_ADD_MSL,
        .size = sizeof(STAGE_ADD_MSL) - 1u,
        .entry = "stage_add",
    };
    BtrcGpuShaderPayload pMul = {
        .format = BTRC_GPU_PAYLOAD_MSL_SOURCE,
        .reserved = 0u,
        .data = STAGE_MUL_MSL,
        .size = sizeof(STAGE_MUL_MSL) - 1u,
        .entry = "stage_mul",
    };

    BtrcGpuShaderDescriptor sAdd;
    memset(&sAdd, 0, sizeof sAdd);
    sAdd.abi = BTRC_GPU_DRIVER_ABI;
    sAdd.stage = BTRC_GPU_STAGE_COMPUTE;
    sAdd.name = "stage_add";
    sAdd.payloads = &pAdd;
    sAdd.payloadCount = 1u;
    sAdd.dispatchShape = BTRC_GPU_DISPATCH_ELEMENTS;
    sAdd.workgroupSize[0] = 64u;
    sAdd.workgroupSize[1] = 1u;
    sAdd.workgroupSize[2] = 1u;

    BtrcGpuShaderDescriptor sMul;
    memset(&sMul, 0, sizeof sMul);
    sMul.abi = BTRC_GPU_DRIVER_ABI;
    sMul.stage = BTRC_GPU_STAGE_COMPUTE;
    sMul.name = "stage_mul";
    sMul.payloads = &pMul;
    sMul.payloadCount = 1u;
    sMul.dispatchShape = BTRC_GPU_DISPATCH_ELEMENTS;
    sMul.workgroupSize[0] = 64u;
    sMul.workgroupSize[1] = 1u;
    sMul.workgroupSize[2] = 1u;

    const BtrcGpuShaderDescriptor* stages[2] = {&sAdd, &sMul};

    /* Pass 1: synthesizes and caches the fused pipeline. */
    assert(run_fused_pass(dev, stages, src, dst, count));
    for (uint32_t i = 0; i < count; i++) {
        float expected = ((float)i + 1.0f) * 2.0f;
        assert(fabsf(outData[i] - expected) < 1e-4f);
    }

    /* Clobber the stack where synth lived, then reuse cached fused pipeline. */
    clobber_stack_frame();
    for (uint32_t i = 0; i < count; i++) {
        inData[i] = (float)(i + 10u);
        outData[i] = -777.0f;
    }
    assert(run_fused_pass(dev, stages, src, dst, count));
    for (uint32_t i = 0; i < count; i++) {
        float expected = ((float)(i + 10u) + 1.0f) * 2.0f;
        assert(fabsf(outData[i] - expected) < 1e-4f);
    }

    /* Third pass after another clobber to confirm repeated reuse. */
    clobber_stack_frame();
    assert(run_fused_pass(dev, stages, src, dst, count));

    btrc_gpu_buffer_destroy(dst);
    btrc_gpu_buffer_destroy(src);
    btrc_gpu_device_close(dev);
    printf("PASS_METAL_FUSED_ASAN\\n");
    return 0;
}
""",
        encoding="utf-8",
    )

    plan = ProviderSources.of(None, "GPU/Driver.btrc")
    exe = tmp_path / "metal_fused_asan"
    asan_flags = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-g", "-O1"]
    objects = []
    for src_path in plan.sources:
        obj_path = tmp_path / f"{src_path.stem}.o"
        objects.append(str(obj_path))
        built = _run_cc(
            [
                "/usr/bin/clang",
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                *asan_flags,
                *(["-pedantic", *arc_flag] if src_path.suffix == ".m" else []),
                "-I",
                str(ROOT / "src/runtime/gpu"),
                "-I",
                str(ROOT / "src/runtime/core"),
                "-c",
                str(src_path),
                "-o",
                str(obj_path),
            ]
        )
        assert built.returncode == 0, built.stderr

    linked = _run_cc(
        [
            "/usr/bin/clang",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            *asan_flags,
            "-I",
            str(ROOT / "src/runtime/gpu"),
            str(driver_c),
            *objects,
            *plan.framework_flags(),
            "-lm",
            "-pthread",
            "-o",
            str(exe),
        ]
    )
    assert linked.returncode == 0, linked.stderr

    env = _host_env({"ASAN_OPTIONS": "detect_stack_use_after_return=1:halt_on_error=1"})
    run = subprocess.run([str(exe)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert "PASS_METAL_FUSED_ASAN" in run.stdout


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
def test_vulkan_and_cuda_drivers_compile_strict_c11_and_fix_fused_descriptors(tmp_path: Path) -> None:
    """Verify VulkanDriver.c and CudaDriver.c compile under strict C11 and contain heap-owned descriptors."""
    cc = HOST_C_COMPILERS[0]
    sources = ProviderSources.of("linux-x86_64", "GPU/Driver.btrc").sources
    assert {"VulkanDriver.c", "CudaDriver.c"} <= {source.name for source in sources}
    for source in sources:
        res = _run_cc(
            [
                cc,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-pedantic",
                "-pthread",
                "-O2",
                "-I",
                str(ROOT / "src/runtime/gpu"),
                "-c",
                str(source),
                "-o",
                str(tmp_path / source.with_suffix(".o").name),
            ]
        )
        assert res.returncode == 0, f"{source}: {res.stderr}"

    gpu = ROOT / "src/stdlib/GPU"
    vk_driver = (gpu / "Vulkan/VulkanDriver.c").read_text(encoding="utf-8")
    vk_policy = (gpu / "Vulkan/VulkanPolicy.btrc").read_text(encoding="utf-8")
    vk_device = (gpu / "Vulkan/VulkanDevicePolicy.btrc").read_text(encoding="utf-8")
    vk_batch = (gpu / "Vulkan/VulkanBatch.h").read_text(encoding="utf-8")
    cuda_driver = (gpu / "Cuda/CudaDriver.c").read_text(encoding="utf-8")
    cuda_policy = (gpu / "Cuda/CudaPolicy.btrc").read_text(encoding="utf-8")

    # The drivers borrow a payload only during compilation. Keep these
    # connections covered even on hosts running just the strict C11 gate.
    assert '#include "VulkanPolicy.generated.h"' in vk_driver
    assert '#include "VulkanDevicePolicy.generated.h"' in vk_driver
    assert "bvk_fused_shader(descriptor, &shader)" in vk_device
    assert "payload.entry = shader->name" in vk_device
    assert 'shader->name = "btrc_fused_main"' in vk_policy
    assert "bindings[0].kind = BTRC_GPU_BINDING_UNIFORM_BLOCK" in vk_policy
    assert "shader->payloads = null" in vk_device
    assert "pipeline->ownedShader = shader" in vk_device
    assert "free(pipeline->ownedShader)" in vk_device
    assert "BVK_MAX_SURFACES" not in vk_batch
    vk_policy = (gpu / "Vulkan/VulkanBatchPolicy.btrc").read_text(encoding="utf-8")
    assert "bvk_grow((void*)encoder->waits" in vk_policy
    assert "bvk_grow(encoder->presents" in vk_policy

    assert '#include "CudaPolicy.generated.h"' in cuda_driver
    assert ".fused_pipeline_create = cudaFusedPipelineCreate" in cuda_driver
    assert 'payload.entry = "btrc_fused_main"' in cuda_policy
    assert 'cudaFusedBinding(owned, 0u, "uniforms", BTRC_GPU_BINDING_UNIFORM_BLOCK' in cuda_policy
    assert "shader->payloads = null" in cuda_policy
    assert "pipeline->ownedShader = owned" in cuda_policy
    assert "free(pipeline->ownedShader)" in cuda_policy


_FUSED_PROBE = r"""
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "btrc_gpu_driver.h"

__attribute__((noinline)) static void clobber_stack(void) {
    volatile uint8_t trash[8192];
    for (size_t i = 0; i < sizeof trash; i++) { trash[i] = 0x5Au; }
    (void)trash[0];
}

static void check_shader(const BtrcGpuShaderDescriptor* shader, uint32_t count) {
    assert(shader != NULL && shader->abi == BTRC_GPU_DRIVER_ABI);
    assert(shader->stage == BTRC_GPU_STAGE_COMPUTE && shader->dispatchShape == BTRC_GPU_DISPATCH_ELEMENTS);
    assert(strcmp(shader->name, "btrc_fused_main") == 0);
    assert(shader->payloads == NULL && shader->payloadCount == 0u);
    assert(shader->bindingCount == count && shader->uniformSize == 64u);
    const BtrcGpuBindingDescriptor* b = shader->bindings;
    for (uint32_t i = 0; i < count; i++) { assert(b[i].slot == i); }
    assert(strcmp(b[0].name, "uniforms") == 0 && b[0].kind == BTRC_GPU_BINDING_UNIFORM_BLOCK);
    assert(b[0].elementSize == shader->uniformSize && b[0].access == BTRC_GPU_ACCESS_READ);
    assert(strcmp(b[1].name, "_src") == 0 && b[1].kind == BTRC_GPU_BINDING_BUFFER);
    assert(strcmp(b[2].name, "_dst") == 0 && b[2].kind == BTRC_GPU_BINDING_BUFFER);
    assert(b[1].access == BTRC_GPU_ACCESS_READ && b[2].access == BTRC_GPU_ACCESS_READ_WRITE);
}
"""

_VULKAN_FUSED = r"""
#include "VulkanDriver.c"

/* Only the device API is synthetic. Exercise the driver's real SPIR-V
 * fusion, descriptor allocation, pipeline creation and batch retirement. */
static int live_objects;
static bool reject_pipeline;

static VkResult VKAPI_CALL make_set(VkDevice device, const VkDescriptorSetLayoutCreateInfo* info,
        const VkAllocationCallbacks* allocator, VkDescriptorSetLayout* layout) {
    (void)device; (void)allocator;
    assert(info->bindingCount == 5u);
    for (uint32_t i = 0; i < info->bindingCount; i++) { assert(info->pBindings[i].binding == i); }
    *layout = (VkDescriptorSetLayout)(uintptr_t)1;
    live_objects++;
    return VK_SUCCESS;
}

static VkResult VKAPI_CALL make_layout(VkDevice device, const VkPipelineLayoutCreateInfo* info,
        const VkAllocationCallbacks* allocator, VkPipelineLayout* layout) {
    (void)device; (void)allocator;
    assert(info->setLayoutCount == 1u);
    *layout = (VkPipelineLayout)(uintptr_t)2;
    live_objects++;
    return VK_SUCCESS;
}

static VkResult VKAPI_CALL make_module(VkDevice device, const VkShaderModuleCreateInfo* info,
        const VkAllocationCallbacks* allocator, VkShaderModule* module) {
    (void)device; (void)allocator;
    assert(info->codeSize > 20u && info->pCode[0] == 0x07230203u);
    *module = (VkShaderModule)(uintptr_t)3;
    live_objects++;
    return VK_SUCCESS;
}

static VkResult VKAPI_CALL make_compute(VkDevice device, VkPipelineCache cache, uint32_t count,
        const VkComputePipelineCreateInfo* info, const VkAllocationCallbacks* allocator, VkPipeline* pipeline) {
    (void)device; (void)cache; (void)allocator;
    assert(count == 1u && strcmp(info->stage.pName, "btrc_fused_main") == 0);
    if (reject_pipeline) { return VK_ERROR_OUT_OF_HOST_MEMORY; }
    *pipeline = (VkPipeline)(uintptr_t)4;
    live_objects++;
    return VK_SUCCESS;
}

#define DROP_HANDLE(name, type, token) \
    static void VKAPI_CALL name(VkDevice device, type handle, const VkAllocationCallbacks* allocator) { \
        (void)device; (void)allocator; \
        assert(handle == (type)(uintptr_t)token && live_objects > 0); \
        live_objects--; \
    }
DROP_HANDLE(drop_set, VkDescriptorSetLayout, 1)
DROP_HANDLE(drop_layout, VkPipelineLayout, 2)
DROP_HANDLE(drop_module, VkShaderModule, 3)
DROP_HANDLE(drop_compute, VkPipeline, 4)
#undef DROP_HANDLE

__attribute__((noinline)) static BtrcGpuPipeline* build_from_stack(BtrcGpuDevice* device, BtrcGpuError* error) {
    /* A standalone, no-op SPIR-V 1.5 compute entry, void main(). */
    uint32_t words[] = {
        0x07230203u, 0x00010500u, 0, 5, 0,
        0x00020011u, 1, 0x0003000eu, 0, 1,
        0x0005000fu, 5, 3, 0x6e69616du, 0,
        0x00060010u, 3, 17, 1, 1, 1,
        0x00020013u, 1, 0x00030021u, 2, 1,
        0x00050036u, 1, 3, 0, 2, 0x000200f8u, 4, 0x000100fdu, 0x00010038u,
    };
    BtrcGpuShaderPayload payload = {
        .format = BTRC_GPU_PAYLOAD_SPIRV, .data = words, .size = sizeof words, .entry = "main",
    };
    char first[] = "weights";
    char second[] = "offsets";
    BtrcGpuBindingDescriptor bindings[] = {
        {.slot = 0, .kind = BTRC_GPU_BINDING_UNIFORM_BLOCK, .name = "_hdr"},
        {.slot = 1, .kind = BTRC_GPU_BINDING_BUFFER, .name = first, .elementSize = 4},
        {.slot = 2, .kind = BTRC_GPU_BINDING_BUFFER, .name = second, .elementSize = 8},
    };
    BtrcGpuShaderDescriptor stage = {
        .abi = BTRC_GPU_DRIVER_ABI, .stage = BTRC_GPU_STAGE_ELEMENT, .name = "main",
        .bindings = bindings, .bindingCount = 3, .payloads = &payload, .payloadCount = 1,
    };
    const BtrcGpuShaderDescriptor* stages[] = {&stage};
    BtrcGpuFusedDescriptor chain = {
        .stageCount = 1, .stages = stages, .dispatchShape = BTRC_GPU_DISPATCH_ELEMENTS,
        .elementByteSize = 4, .totalUniformSize = 64, .resourceBases = {3},
    };
    BtrcGpuPipeline* pipeline = btrc_gpu_vulkan_driver()->fused_pipeline_create(device, &chain, error);
    if (pipeline != NULL) {
        assert(pipeline->ownedShader != NULL && pipeline->ownedShader->bindingCount == 5u);
        assert(pipeline->ownedShader->bindings[3].name != first);
        assert(pipeline->ownedShader->bindings[4].name != second);
        first[0] = second[0] = 'X';
        memset(bindings, 0, sizeof bindings);
    }
    return pipeline;
}

int main(void) {
    BtrcGpuDevice device = {0};
    device.isVulkan12 = true;
    device.vk.CreateDescriptorSetLayout = make_set;
    device.vk.CreatePipelineLayout = make_layout;
    device.vk.CreateShaderModule = make_module;
    device.vk.CreateComputePipelines = make_compute;
    device.vk.DestroyDescriptorSetLayout = drop_set;
    device.vk.DestroyPipelineLayout = drop_layout;
    device.vk.DestroyShaderModule = drop_module;
    device.vk.DestroyPipeline = drop_compute;
    BtrcGpuError error = {0};
    const BtrcGpuDriver* driver = btrc_gpu_vulkan_driver();
    BtrcGpuPipeline* pipeline = build_from_stack(&device, &error);
    assert(pipeline != NULL && live_objects == 3);
    BtrcGpuBatch* batch = driver->batch_begin(&device, &error);
    assert(batch != NULL && bvk_batch_reference(batch, &pipeline->object));
    driver->pipeline_destroy(pipeline);
    clobber_stack();
    assert(pipeline->object.destroyed && pipeline->object.uses == 1u && live_objects == 3);
    assert(pipeline->shaders[0] == pipeline->ownedShader);
    const BtrcGpuShaderDescriptor* shader = pipeline->shaders[0];
    check_shader(shader, 5u);
    assert(strcmp(shader->bindings[3].name, "weights") == 0 && shader->bindings[3].elementSize == 4u);
    assert(strcmp(shader->bindings[4].name, "offsets") == 0 && shader->bindings[4].elementSize == 8u);

    /* Encode actual presents without a queue submission. Each image is
     * already presentable, so the encoder needs no GPU barrier. */
    BvkEncoder* encoder = bvk_encoder_take(&device, batch);
    assert(encoder != NULL);
    BtrcGpuSurface surfaces[12] = {0};
    BtrcGpuTexture textures[12] = {0};
    BtrcGpuTexture* images[12];
    BvkImageUse uses[12] = {0};
    for (uint32_t i = 0; i < 12u; i++) {
        uses[i].layout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
        images[i] = &textures[i];
        textures[i].surface = &surfaces[i];
        textures[i].mips = textures[i].layers = 1u;
        textures[i].uses = &uses[i];
        surfaces[i].images = &images[i];
        surfaces[i].imageCount = 1u;
        surfaces[i].holding = surfaces[i].waitPending = true;
        assert(driver->batch_present(batch, &surfaces[i], &error));
        assert(bvk_encode_command(encoder, i, &error));
        assert(encoder->waitCount == i + 1u && encoder->presentCount == i + 1u);
        bvk_note_surface(encoder, &surfaces[i]); /* A duplicate use must not wait twice. */
    }
    assert(!encoder->exhausted && encoder->waitCount == 12u && encoder->presentCount == 12u);
    for (uint32_t i = 0; i < 12u; i++) {
        assert(encoder->waits[i] == &surfaces[i]);
        assert(encoder->presents[i].surface == &surfaces[i]);
    }
    driver->batch_discard(batch);
    assert(live_objects == 0);
    bvk_records_free(&device);
    reject_pipeline = true;
    assert(build_from_stack(&device, &error) == NULL);
    assert(error.status == BTRC_GPU_OUT_OF_MEMORY && live_objects == 0);
    puts("PASS_VULKAN_ASAN");
    return 0;
}
"""

_CUDA_FUSED = r"""
#include "CudaDriver.c"

/* Keep the real CUDA driver's mutex, JIT assembly, binding, retain and
 * release paths. The five driver calls below need no installed device. */
static int modules;
static int module_token;
static int kernel_token;
static bool reject_kernel;

static CUresult BTRC_CUDA_CALL push_context(CUcontext context) {
    (void)context;
    return CUDA_SUCCESS;
}

static CUresult BTRC_CUDA_CALL pop_context(CUcontext* context) {
    *context = NULL;
    return CUDA_SUCCESS;
}

static CUresult BTRC_CUDA_CALL load_module(CUmodule* module, const void* image, unsigned int count,
        CUjit_option* options, void** values) {
    (void)count; (void)options; (void)values;
    const char* text = (const char*)image;
    assert(modules == 0 && strstr(text, ".version 7.0") == text);
    assert(strstr(text + 1, ".version") == NULL);
    assert(strstr(text, "_btrc_stage_0_scale(") && strstr(text, "_btrc_stage_1_increment("));
    const char* kernel = strstr(text, ".visible .entry btrc_fused_main(");
    assert(kernel && strstr(kernel, ".param .align 16 .b8 _uniforms[64]"));
    assert(strstr(kernel, "ld.param.u32 %count, [_uniforms]"));
    assert(strstr(kernel, "ld.param.b32 %word4, [_uniforms+32]"));
    const char* first = strstr(kernel, "call.uni (_result), _btrc_stage_0_scale, (_input, _args)");
    assert(first && strstr(first, "ld.param.b32 %value, [_result]"));
    const char* second = strstr(first, "call.uni (_result), _btrc_stage_1_increment, (_input, _args)");
    assert(second && strstr(second, "ld.param.b32 %value, [_result]"));
    assert(strstr(second, "st.global.b32 [%dest], %value;"));
    *module = (CUmodule)(void*)&module_token;
    modules++;
    return CUDA_SUCCESS;
}

static CUresult BTRC_CUDA_CALL get_kernel(CUfunction* function, CUmodule module, const char* entry) {
    assert(module == (CUmodule)(void*)&module_token && modules == 1);
    assert(strcmp(entry, "btrc_fused_main") == 0);
    if (reject_kernel) { return CUDA_ERROR_NOT_FOUND; }
    *function = (CUfunction)(void*)&kernel_token;
    return CUDA_SUCCESS;
}

static CUresult BTRC_CUDA_CALL unload_module(CUmodule module) {
    assert(module == (CUmodule)(void*)&module_token && modules == 1);
    modules--;
    return CUDA_SUCCESS;
}

__attribute__((noinline)) static BtrcGpuPipeline* build_from_stack(BtrcGpuDevice* device, BtrcGpuError* error) {
    /* Match the two inline parameter arrays emitted by PtxEmitter. */
    char scale[] =
        "//\n// btrc PTX: scale\n//\n\n.version 7.0\n.target sm_60\n.address_size 64\n\n"
        ".visible .func (.param .align 4 .b8 __btrc_ret[4]) scale(\n"
        "    .param .align 4 .b8 __btrc_p0[4],\n"
        "    .param .align 16 .b8 __btrc_uniforms[32]\n)\n{\n"
        "    .reg .f32 %f<2>;\n    ld.param.f32 %f0, [__btrc_p0];\n"
        "    ld.param.f32 %f1, [__btrc_uniforms+16];\n    mul.rn.f32 %f0, %f0, %f1;\n"
        "    st.param.f32 [__btrc_ret], %f0;\n    ret;\n}\n";
    char increment[] =
        ".version 7.0\n.target sm_60\n.address_size 64\n\n"
        ".visible .func (.param .align 4 .b8 __btrc_ret[4]) increment(\n"
        "    .param .align 4 .b8 __btrc_p0[4],\n"
        "    .param .align 16 .b8 __btrc_uniforms[16]\n)\n{\n"
        "    .reg .f32 %f<1>;\n    ld.param.f32 %f0, [__btrc_p0];\n"
        "    add.rn.f32 %f0, %f0, 0f3f800000;\n    st.param.f32 [__btrc_ret], %f0;\n    ret;\n}\n";
    BtrcGpuShaderPayload payloads[] = {
        {.format = BTRC_GPU_PAYLOAD_PTX, .data = scale, .size = sizeof scale, .entry = "scale"},
        {.format = BTRC_GPU_PAYLOAD_PTX, .data = increment, .size = sizeof increment - 1, .entry = "increment"},
    };
    BtrcGpuBindingDescriptor uniforms = {.kind = BTRC_GPU_BINDING_UNIFORM_BLOCK};
    BtrcGpuShaderDescriptor first = {
        .abi = BTRC_GPU_DRIVER_ABI, .stage = BTRC_GPU_STAGE_ELEMENT, .name = "scale",
        .payloads = &payloads[0], .payloadCount = 1u, .elementByteSize = 4u,
        .bindings = &uniforms, .bindingCount = 1u, .uniformSize = 32u,
    };
    BtrcGpuShaderDescriptor second = first;
    second.name = "increment";
    second.payloads = &payloads[1];
    second.uniformSize = 16u;
    const BtrcGpuShaderDescriptor* stages[] = {&first, &second};
    BtrcGpuFusedDescriptor chain = {
        .stageCount = 2, .stages = stages, .dispatchShape = BTRC_GPU_DISPATCH_ELEMENTS,
        .elementByteSize = 4, .totalUniformSize = 64, .uniformOffsets = {16u, 48u},
        .resourceBases = {3u, 4u}, .totalResourceCount = 5u,
    };
    second.elementByteSize = 8u;
    assert(btrc_gpu_cuda_driver()->fused_pipeline_create(device, &chain, error) == NULL);
    assert(error->status == BTRC_GPU_UNSUPPORTED && modules == 0);
    second.elementByteSize = 4u;
    chain.uniformOffsets[1] = 32u;
    assert(btrc_gpu_cuda_driver()->fused_pipeline_create(device, &chain, error) == NULL);
    assert(error->status == BTRC_GPU_INVALID_ARGUMENT && modules == 0);
    chain.uniformOffsets[1] = 48u;
    second.specializationCount = 1u;
    assert(btrc_gpu_cuda_driver()->fused_pipeline_create(device, &chain, error) == NULL);
    assert(error->status == BTRC_GPU_UNSUPPORTED && modules == 0);
    second.specializationCount = 0u;
    increment[sizeof increment - 2u] = '\0';
    payloads[1].size = sizeof increment;
    assert(btrc_gpu_cuda_driver()->fused_pipeline_create(device, &chain, error) == NULL);
    assert(error->status == BTRC_GPU_UNSUPPORTED && modules == 0);
    increment[sizeof increment - 2u] = '\n';
    payloads[1].size = sizeof increment - 1u;
    return btrc_gpu_cuda_driver()->fused_pipeline_create(device, &chain, error);
}

int main(void) {
    cuda.cuCtxPushCurrent = push_context;
    cuda.cuCtxPopCurrent = pop_context;
    cuda.cuModuleLoadDataEx = load_module;
    cuda.cuModuleGetFunction = get_kernel;
    cuda.cuModuleUnload = unload_module;
    BtrcGpuDevice device = {0};
    cudaMutexInit(&device.mutex);
    for (unsigned int i = 0; i < 3; i++) { device.limits.maxGrid[i] = 1u; }
    BtrcGpuError error = {0};
    const BtrcGpuDriver* driver = btrc_gpu_cuda_driver();
    BtrcGpuPipeline* pipeline = build_from_stack(&device, &error);
    assert(pipeline != NULL && pipeline->ownedShader != NULL && modules == 1);
    BtrcGpuBatch* batch = driver->batch_begin(&device, &error);
    assert(batch != NULL);
    BtrcGpuBuffer buffers[2] = {
        {.device = &device, .size = 4, .references = 1, .live = true},
        {.device = &device, .size = 4, .references = 1, .live = true},
    };
    BtrcGpuBoundResource resources[] = {
        {.slot = 2, .stage = BTRC_GPU_STAGE_COMPUTE, .buffer = &buffers[1]},
        {.slot = 1, .stage = BTRC_GPU_STAGE_COMPUTE, .buffer = &buffers[0]},
    };
    uint32_t uniforms[16] = {2};
    BtrcGpuArguments args = {.uniforms = {uniforms}, .resources = resources, .resourceCount = 2};
    assert(!driver->batch_dispatch(batch, pipeline, &args, 1u, 1u, 1u, &error));
    assert(error.status == BTRC_GPU_INVALID_ARGUMENT && batch->count == 0u);
    assert(pipeline->references == 1u && buffers[0].references == 1u && buffers[1].references == 1u);
    uniforms[0] = 1u;
    assert(driver->batch_dispatch(batch, pipeline, &args, 1u, 1u, 1u, &error));
    assert(batch->commands[0].payload.dispatch.buffers[0] == &buffers[0]);
    assert(batch->commands[0].payload.dispatch.buffers[1] == &buffers[1]);
    driver->pipeline_destroy(pipeline);
    clobber_stack();
    assert(pipeline->references == 1u && modules == 1);
    assert(pipeline->shader == &pipeline->ownedShader->descriptor);
    assert(pipeline->shader->bindings == pipeline->ownedShader->bindings);
    check_shader(pipeline->shader, 3u);
    driver->batch_discard(batch);
    assert(modules == 0 && buffers[0].references == 1u && buffers[1].references == 1u);
    reject_kernel = true;
    assert(build_from_stack(&device, &error) == NULL);
    assert(error.status == BTRC_GPU_SHADER_REJECTED && modules == 0);
    cudaMutexDestroy(&device.mutex);
    puts("PASS_CUDA_ASAN");
    return 0;
}
"""


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
@pytest.mark.parametrize("backend", ["Vulkan", "Cuda"])
def test_vulkan_and_cuda_owned_shader_and_dynamic_presents_asan(tmp_path: Path, backend: str) -> None:
    """Batch-held descriptors must survive stack reuse and release cleanly, including a failed JIT."""
    runtime = ROOT / "src/runtime/gpu"
    test_c = tmp_path / f"{backend}_fused_asan.c"
    exe = test_c.with_suffix("")
    source = _VULKAN_FUSED if backend == "Vulkan" else _CUDA_FUSED
    test_c.write_text(_FUSED_PROBE + source, encoding="utf-8")
    built = _run_cc(
        [
            _asan_cc(),
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer",
            "-pthread",
            "-I",
            str(runtime),
            "-I",
            str(ROOT / "src/stdlib/GPU" / backend),
            str(test_c),
            *([str(runtime / "btrc_gpu_spirv_fuse.c")] if backend == "Vulkan" else []),
            *(["-ldl"] if sys.platform.startswith("linux") else []),
            "-o",
            str(exe),
        ]
    )
    assert built.returncode == 0, built.stderr
    env = _host_env(
        {"ASAN_OPTIONS": "detect_stack_use_after_return=1:halt_on_error=1", "UBSAN_OPTIONS": "halt_on_error=1"}
    )
    run = subprocess.run([str(exe)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"PASS_{backend.upper()}_ASAN" in run.stdout


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
def test_gpu_stage_chain_64bit_overflow_rejected(tmp_path: Path) -> None:
    """GPUStageChain rejects 64-bit pixel/element byte overflows before allocating memory."""
    src = tmp_path / "StageChainOverflow.btrc"
    src.write_text(
        """
import Library.GPU.GPUStageChain;

int main() {
    var imgChain = GPUStageChain.image(null);
    Array<float> tiny = new Array<float>(4);
    Array<float> dst = new Array<float>(4);

    bool overflow1 = false;
    try {
        // 65536 * 65536 * 4 overflows 32-bit signed int (would wrap to 0 without 64-bit guard!)
        imgChain.executeCpuFloat(tiny, 65536, 65536, dst);
    } catch (string e) {
        overflow1 = e.contains("overflow");
    }
    if (!overflow1) { return 1; }

    bool overflow2 = false;
    try {
        // 46341 * 46341 * 4 overflows INT32_MAX
        imgChain.executeCpuFloat(tiny, 46341, 46341, dst);
    } catch (string e) {
        overflow2 = e.contains("overflow");
    }
    if (!overflow2) { return 2; }

    bool overflow3 = false;
    try {
        // 536870912 * 4 overflows INT32_MAX
        imgChain.executeCpuFloat(tiny, 536870912, 1, dst);
    } catch (string e) {
        overflow3 = e.contains("overflow");
    }
    if (!overflow3) { return 3; }

    // Non-overflowing valid small 1x1 copy still succeeds cleanly.
    tiny.set(0, 0.25f);
    tiny.set(1, 0.5f);
    tiny.set(2, 0.75f);
    tiny.set(3, 1.0f);
    imgChain.executeCpuFloat(tiny, 1, 1, dst);
    if (dst.get(0) != 0.25f || dst.get(3) != 1.0f) { return 4; }

    print("PASS_GPU_OVERFLOW");
    return 0;
}
""",
        encoding="utf-8",
    )
    out_c = tmp_path / "StageChainOverflow.c"
    transpiled = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(src),
            "--strict-imports",
            "--no-cache",
            "-o",
            str(out_c),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=BTRC_TRANSPILE_TIMEOUT,
    )
    assert transpiled.returncode == 0, transpiled.stderr
    gpu_obj = tmp_path / "btrc_gpu_cpu.o"
    built_gpu = _run_cc(
        [
            _asan_cc(),
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DBTRC_GPU_NO_PLATFORM_BACKENDS",
            "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer",
            "-I",
            str(ROOT / "src/runtime/gpu"),
            "-I",
            str(ROOT / "src/runtime/core"),
            "-c",
            str(ROOT / "src/runtime/gpu/btrc_gpu.c"),
            "-o",
            str(gpu_obj),
        ]
    )
    assert built_gpu.returncode == 0, built_gpu.stderr
    exe = tmp_path / "StageChainOverflow"
    built = _run_cc(
        [
            _asan_cc(),
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer",
            "-I",
            str(ROOT / "src/runtime/gpu"),
            str(out_c),
            str(gpu_obj),
            "-lm",
            "-pthread",
            "-o",
            str(exe),
        ]
    )
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(exe)], cwd=ROOT, env=_host_env(), capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    assert "PASS_GPU_OVERFLOW" in run.stdout


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
def test_android_shim_picture_set_64bit_overflow_guard(tmp_path: Path) -> None:
    """Exercise the pixel-size helper used before the signed JNI array allocation."""
    native = ROOT / "src/stdlib/UI/Native/Android"
    shim = (native / "AndroidShim.c").read_text(encoding="utf-8")
    body = shim.split("void btrcShimPictureSet(", 1)[1].split("\n}\n", 1)[0]
    assert body.index("androidPixelBytes(width, height)") < body.index("NewByteArray")

    probe_c = tmp_path / "android_overflow_probe.c"
    probe_c.write_text(
        """
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "AndroidPixels.generated.h"

int main(void) {
    assert(androidPixelBytes(-1, 4) == 0);
    assert(androidPixelBytes(4, 0) == 0);
    assert(androidPixelBytes(65536, 65536) == 0);
    assert(androidPixelBytes(46341, 46341) == 0);
    assert(androidPixelBytes(INT_MAX, 1) == 0);
    assert(androidPixelBytes(1, INT_MAX) == 0);
    assert(androidPixelBytes(INT_MAX, INT_MAX) == 0);
    assert(androidPixelBytes(536870912, 1) == 0);
    assert(androidPixelBytes(536870911, 1) == 2147483644);
    assert(androidPixelBytes(1920, 1080) == 1920 * 1080 * 4);
    printf("PASS_ANDROID_OVERFLOW\\n");
    return 0;
}
""",
        encoding="utf-8",
    )
    exe = tmp_path / "android_overflow_probe"
    built = _run_cc(
        [
            _asan_cc(),
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fsanitize=address,undefined",
            "-I", str(native),
            str(probe_c),
            "-o",
            str(exe),
        ]
    )
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(exe)], cwd=ROOT, env=_host_env(), capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    assert "PASS_ANDROID_OVERFLOW" in run.stdout
