/* btrc-native-justification: abi — adapts the generated SPIR-V stitcher to the C descriptors of the driver table. */
/* GPU driver ABI for the SPIR-V stage stitcher. */

#include "btrc_gpu_spirv_fuse.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "SpirvFuse.generated.h"

static void btrc_spv_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* fmt, ...) {
    va_list args;
    if (error == NULL) { return; }
    error->status = status;
    va_start(args, fmt);
    vsnprintf(error->message, sizeof(error->message), fmt, args);
    va_end(args);
}

static const BtrcGpuShaderPayload* btrc_spv_find_payload(const BtrcGpuShaderDescriptor* stage) {
    uint32_t i;
    if (stage == NULL || stage->payloads == NULL) { return NULL; }
    for (i = 0u; i < stage->payloadCount; ++i) {
        if (stage->payloads[i].format == BTRC_GPU_PAYLOAD_SPIRV &&
            stage->payloads[i].data != NULL &&
            stage->payloads[i].size >= 20u &&
            (stage->payloads[i].size % 4u) == 0u) {
            return &stage->payloads[i];
        }
    }
    return NULL;
}

bool btrc_gpu_spirv_fuse(
    const BtrcGpuFusedDescriptor* descriptor,
    uint32_t** outWords,
    size_t* outWordCount,
    BtrcGpuError* error) {
    struct BtrcSpvModule module = {0};
    struct BtrcSpvCall calls[BTRC_GPU_MAX_FUSED_STAGES];
    uint32_t s;
    bool success = false;

    if (outWords == NULL || outWordCount == NULL) {
        btrc_spv_fail(error, BTRC_GPU_INVALID_ARGUMENT, "SPIR-V fusion requires non-null output pointers");
        return false;
    }
    *outWords = NULL;
    *outWordCount = 0u;
    if (descriptor == NULL || descriptor->stages == NULL ||
        descriptor->stageCount == 0u || descriptor->stageCount > BTRC_GPU_MAX_FUSED_STAGES) {
        btrc_spv_fail(error, BTRC_GPU_INVALID_ARGUMENT, "SPIR-V fusion requires 1..%u stages", (unsigned)BTRC_GPU_MAX_FUSED_STAGES);
        return false;
    }

    spv_begin(&module);
    for (s = 0u; s < descriptor->stageCount; ++s) {
        const BtrcGpuShaderDescriptor* stage = descriptor->stages[s];
        const BtrcGpuShaderPayload* payload = btrc_spv_find_payload(stage);
        if (payload == NULL) {
            btrc_spv_fail(error, BTRC_GPU_UNSUPPORTED, "stage %u ('%s') has no SPIR-V payload", (unsigned)s,
                stage != NULL && stage->name != NULL ? stage->name : "");
            goto cleanup;
        }
        if (!spv_stage(&module, (const uint32_t*)payload->data, payload->size / sizeof(uint32_t),
                            s, descriptor->resourceBases[s], &calls[s])) {
            if (module.fault != NULL) {
                btrc_spv_fail(error, BTRC_GPU_INTERNAL, "stage %u %s", (unsigned)s, module.fault);
            } else {
                btrc_spv_fail(error, BTRC_GPU_OUT_OF_MEMORY, "out of memory allocating SPIR-V id map");
            }
            goto cleanup;
        }
    }
    success = spv_finish(&module, calls, descriptor->stageCount,
                              descriptor->dispatchShape == BTRC_GPU_DISPATCH_PIXELS, outWords, outWordCount);
    if (!success) {
        btrc_spv_fail(error, BTRC_GPU_OUT_OF_MEMORY, "out of memory while fusing SPIR-V stages");
    }
cleanup:
    spv_dispose(&module);
    return success;
}
