/* btrc-native-justification: abi — the C table every GPU backend implements and the front, generated C and native tests share; safe btrc cannot yet implement or call a context-free C function table. */
/* btrc native GPU driver ABI.
 *
 * One header, three readers:
 *
 *   1. Generated C. A unit that declares a `@gpu` entry point, or makes a
 *      typed GPU call, includes this header for the descriptor and argument
 *      records below (`BtrcGpuShaderDescriptor`, `BtrcGpuArguments`). It calls
 *      no function declared here.
 *   2. Library.GPU. The stdlib binds the `btrc_gpu_*` front functions and
 *      nothing else. Its public classes expose only opaque handles from
 *      here, through methods named `driver*` that exist for the compiler and
 *      for platform surface providers.
 *   3. Backends. Metal, Vulkan, CUDA, WebGPU and Direct3D 12 each export one
 *      `BtrcGpuDriver` table. The front (`DriverPolicy.btrc`) validates, selects a
 *      backend and forwards; a backend never sees an invalid argument.
 *
 * The contract is specified in docs/design/gpu-native.md. This file is
 * strict C11 and must compile with -pedantic-errors -Wall -Wextra.
 *
 * Threading. A device and every object created from it are externally
 * synchronized: one thread at a time. The exceptions are named on the
 * function: fence status and wait, device wait/retain/release and, only
 * with RENDER_PREPARATION, independent render pipeline creation and
 * destruction. A pipeline must still have one owner at a time.
 *
 * Ownership. Every `*_create`, `*_open`, `*_wrap_host` and `*_map_file`
 * result is owned by the caller and released with the matching `*_destroy`
 * or `*_close`. Destroying an object that submitted work still uses is
 * legal: the backend defers the release until that work completes. A device
 * must outlive every object created from it.
 *
 * Errors. A fallible function takes a caller-owned `BtrcGpuError*`, which may
 * be NULL. On failure it returns NULL or false and fills the record. On
 * success the record is left untouched. Failures inside submitted work are
 * reported by the batch's fence.
 *
 * Waiting. Every wait is bounded by a time in nanoseconds on a monotonic
 * clock, never by an iteration count, and a wait that runs out of time is
 * not a failure: a fence stays BTRC_GPU_FENCE_PENDING and a bool-returning
 * wait reports BTRC_GPU_TIMEOUT. The work keeps running and may be waited on
 * again. No function in this file polls a fixed number of times.
 *
 * Limits. `device_open` asks the adapter for the largest limits it offers
 * (texture extents, buffer size, binding size, array layers), never an API's
 * defaults, and `BtrcGpuDeviceInfo` reports the limits actually granted.
 */
#ifndef BTRC_GPU_DRIVER_H
#define BTRC_GPU_DRIVER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Bumped on any incompatible change to a record or a table in this file.
 * Every descriptor the compiler emits carries it, and the front refuses a
 * descriptor or a driver table with another value. */
#define BTRC_GPU_DRIVER_ABI 5u
#define BTRC_GPU_MAX_FUSED_STAGES 16u
/* Shared cross-process / external-display texture creation and ownership
 * transfer API (BtrcGpuSharedTexture, btrc_gpu_texture_create_shared,
 * btrc_gpu_batch_texture_share). */
#define BTRC_GPU_SHARED_TEXTURE_API 1u
/* General per-target color blend state, channel write masks, dynamic blend
 * constants, and depth-only render pipelines/passes (BtrcGpuBlendState,
 * btrc_gpu_batch_set_blend_constants, colorTargetCount == 0). */
#define BTRC_GPU_GENERAL_BLEND_API 1
#define BTRC_GPU_SEPARATE_STENCIL_API 1u
/* Feature-detection macro for hardware occlusion query pools
 * (`BtrcGpuOcclusionPool`, `BtrcGpuRenderPassDescriptor.occlusionPool`, and
 * `btrc_gpu_occlusion_pool_*` / `btrc_gpu_batch_occlusion_*`). */
#define BTRC_GPU_OCCLUSION_QUERY_API 1u
/* Feature-detection macro for 32 binding slots, 1D/Cube/CubeArray/2DMS texture
 * dimensions, and depth/stencil aspect buffer-texture copies. */
#define BTRC_GPU_TEXTURE_DIMENSIONS_API 1u
/* Additive, independently sized render stages. The ABI 5 descriptor,
 * argument pack and driver table retain their original layouts. */
#define BTRC_GPU_RENDER_STAGES_API 1u
/* The optional indirect callback extends the version 1 table by size. */
#define BTRC_GPU_MESH_INDIRECT_API 1u
#define BTRC_GPU_TEXTURE_ATOMIC_API 1u

/* Limits the compiler enforces and backends may rely on. */
#define BTRC_GPU_MAX_BINDING_SLOTS 32u
#define BTRC_GPU_MAX_COLOR_TARGETS 8u
#define BTRC_GPU_MAX_VERTEX_BUFFERS 8u
#define BTRC_GPU_MAX_VERTEX_ATTRIBUTES 16u
/* Byte size of the dispatch header that starts every compute uniform block:
 * uint32_t x, y, z extents of the dispatch, then one zero word. */
#define BTRC_GPU_DISPATCH_HEADER_SIZE 16u
/* BtrcGpuBindingDescriptor.lengthOffset of a buffer whose length the shader
 * never reads. */
#define BTRC_GPU_NO_LENGTH 0xFFFFFFFFu

#define BTRC_GPU_MAX_DAMAGE_RECTS 16u
#define BTRC_GPU_PREPARE_ASYNC_API 1
#define BTRC_GPU_BUFFER_READBACK_CONTROL_API 1u

#include "DriverTypes.generated.h"

/* Non-blocking swapchain acquire retry status (alias of BTRC_GPU_TIMEOUT so
 * every existing surface_acquire caller and GPUSurfaceRenderer map it to
 * GPU_SURFACE_FRAME_RETRY without changing the ABI). */
#define BTRC_GPU_SURFACE_RETRY BTRC_GPU_TIMEOUT

/* Each backend's one exported symbol. A build links exactly the tables its
 * platform selects (docs/design/gpu-native.md, "Backend selection"); a
 * symbol the platform does not select is never referenced. */
const BtrcGpuDriver* btrc_gpu_metal_driver(void);
const BtrcGpuDriver* btrc_gpu_vulkan_driver(void);
const BtrcGpuDriver* btrc_gpu_cuda_driver(void);
const BtrcGpuDriver* btrc_gpu_webgpu_driver(void);
const BtrcGpuDriver* btrc_gpu_d3d12_driver(void);
#ifdef __cplusplus
}
#endif
#endif /* BTRC_GPU_DRIVER_H */
