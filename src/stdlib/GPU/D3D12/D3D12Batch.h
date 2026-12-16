/* Batches, barriers and fences of the Direct3D 12 backend.
 *
 * Private to D3D12Driver.c, which includes it after its records. A batch
 * records commands into a list (copying the argument packs, and staging each
 * uniform block image into the upload ring at once) and encodes the list into
 * one direct command list at `batch_submit`. Encoding walks the commands in
 * order and puts the transition and UAV barriers each one needs in front of
 * it (docs/design/gpu-native.md, section 5.4).
 *
 * Copies between buffers and textures go through CopyTextureRegion, whose
 * buffer footprints need rows 256 bytes apart and images on 512-byte
 * offsets. A layout that meets both is copied directly; any other goes
 * through a scratch buffer with aligned rows, filled or drained one row at a
 * time with CopyBufferRegion.
 *
 * Nothing here allocates once a frame loop is warm: a retired batch record
 * goes back to the device with its arrays and arena, a call's bindings and a
 * pass's views come from that arena, command lists and descriptor pages are
 * reused, and fence records come from a pool.
 */

/* The attachments of a render pass, with their views made at record time. */
typedef struct BdxPass {
    BtrcGpuRenderPassDescriptor descriptor;
    D3D12_CPU_DESCRIPTOR_HANDLE colors[BTRC_GPU_MAX_COLOR_TARGETS];
    D3D12_CPU_DESCRIPTOR_HANDLE depth;
    uint32_t width;
    uint32_t height;
} BdxPass;

static BdxBatchPool* bdx_batch_pool(BtrcGpuDevice* device) { return &device->batches; }

static BdxChunk* bdx_chunk_allocate(BtrcGpuDevice* device, uint64_t size, BtrcGpuError* error) {
    BdxChunk* chunk = calloc(1, sizeof *chunk);
    if (chunk == NULL) {
        bdx_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Direct3D 12: out of memory growing the upload ring");
        return NULL;
    }
    chunk->size = size;
    D3D12_HEAP_PROPERTIES heap = {.Type = D3D12_HEAP_TYPE_UPLOAD};
    D3D12_RESOURCE_DESC desc = bdx_buffer_desc(chunk->size, D3D12_RESOURCE_FLAG_NONE);
    HRESULT result = ID3D12Device_CreateCommittedResource(device->device, &heap, D3D12_HEAP_FLAG_NONE, &desc, D3D12_RESOURCE_STATE_GENERIC_READ, NULL, &bdx_IID_ID3D12Resource, (void**)&chunk->resource);
    if (!bdx_check(device, result, "ID3D12Device::CreateCommittedResource (upload ring)", error)) {
        free(chunk);
        return NULL;
    }
    D3D12_RANGE none = {0, 0};
    void* bytes = NULL;
    result = ID3D12Resource_Map(chunk->resource, 0, &none, &bytes);
    if (!bdx_check(device, result, "ID3D12Resource::Map (upload ring)", error)) {
        ID3D12Resource_Release(chunk->resource);
        free(chunk);
        return NULL;
    }
    chunk->bytes = bytes;
    chunk->address = ID3D12Resource_GetGPUVirtualAddress(chunk->resource);
    bdx_memory_add(device, chunk->size);
    return chunk;
}

static BdxPass* bdx_pass_views(BtrcGpuBatch* batch, const BtrcGpuRenderPassDescriptor* descriptor, BtrcGpuError* error) {
    BdxPass* pass = bdx_batch_allocate(batch, sizeof *pass);
    if (pass == NULL) {
        bdx_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Direct3D 12: out of memory beginning a render pass");
        return NULL;
    }
    pass->descriptor = *descriptor;
    bool sized = false;
    for (uint32_t index = 0; index < descriptor->colorCount; index++) {
        const BtrcGpuColorAttachment* color = &descriptor->colors[index];
        if (!bdx_texture_target(color->texture, color->layer, color->mipLevel, &pass->colors[index], error)) { return NULL; }
        if (!sized) {
            pass->width = bdx_mip_extent(color->texture->descriptor.width, color->mipLevel);
            pass->height = bdx_mip_extent(color->texture->descriptor.height, color->mipLevel);
            sized = true;
        }
    }
    BtrcGpuTexture* depth = descriptor->depthStencil.texture;
    if (depth != NULL) {
        if (!bdx_texture_target(depth, 0, 0, &pass->depth, error)) { return NULL; }
        if (!sized) {
            pass->width = depth->descriptor.width;
            pass->height = depth->descriptor.height;
        }
    }
    return pass;
}

static bool bdx_prepare_view(BtrcGpuTexture* texture, uint32_t slice, uint32_t mip, BtrcGpuError* error) {
    D3D12_CPU_DESCRIPTOR_HANDLE view;
    return bdx_texture_target(texture, slice, mip, &view, error);
}

/* ------------------------------------------------------------------ */
/* Encoding                                                            */
/* ------------------------------------------------------------------ */

#define BDX_BARRIER_BATCH 32u

typedef struct BdxEncoder {
    BtrcGpuBatch* batch;
    BtrcGpuDevice* device;
    ID3D12GraphicsCommandList* list;
    uint64_t encoding;
    D3D12_RESOURCE_BARRIER barriers[BDX_BARRIER_BATCH];
    uint32_t barrierCount;
    /* Input assembler state the draws of the current pass use. */
    BtrcGpuBuffer* vertexBuffers[BTRC_GPU_MAX_VERTEX_BUFFERS];
    uint64_t vertexOffsets[BTRC_GPU_MAX_VERTEX_BUFFERS];
    BtrcGpuBuffer* indexBuffer;
    uint64_t indexOffset;
    uint32_t indexFormat;
    const BdxPass* pass;
    /* The pipeline and root signature last set, to skip repeats. */
    BtrcGpuPipeline* pipeline;
    D3D12_QUERY_TYPE occlusionType;
} BdxEncoder;

static void bdx_barriers_flush(BdxEncoder* encoder) {
    if (encoder->barrierCount == 0) { return; }
    ID3D12GraphicsCommandList_ResourceBarrier(encoder->list, encoder->barrierCount, encoder->barriers);
    encoder->barrierCount = 0;
}

static void bdx_barrier_push(BdxEncoder* encoder, const D3D12_RESOURCE_BARRIER* barrier) {
    if (encoder->barrierCount == BDX_BARRIER_BATCH) { bdx_barriers_flush(encoder); }
    encoder->barriers[encoder->barrierCount++] = *barrier;
}

static void bdx_transition(BdxEncoder* encoder, ID3D12Resource* resource, UINT subresource, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
    D3D12_RESOURCE_BARRIER barrier;
    memset(&barrier, 0, sizeof barrier);
    barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    barrier.Flags = D3D12_RESOURCE_BARRIER_FLAG_NONE;
    barrier.Transition.pResource = resource;
    barrier.Transition.Subresource = subresource;
    barrier.Transition.StateBefore = before;
    barrier.Transition.StateAfter = after;
    bdx_barrier_push(encoder, &barrier);
}

static void bdx_uav_barrier(BdxEncoder* encoder, ID3D12Resource* resource) {
    D3D12_RESOURCE_BARRIER barrier;
    memset(&barrier, 0, sizeof barrier);
    barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
    barrier.UAV.pResource = resource;
    bdx_barrier_push(encoder, &barrier);
}

static uint64_t bdx_encoding(const BdxEncoder* encoder) { return encoder->encoding; }

/* A default-heap buffer that lives until the batch retires. */
static ID3D12Resource* bdx_scratch(BdxEncoder* encoder, uint64_t size, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    ID3D12Resource** grown = bdx_grow(batch->scratch, &batch->scratchCapacity, batch->scratchCount + 1, sizeof *batch->scratch);
    if (grown == NULL) {
        bdx_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Direct3D 12: out of memory encoding a copy");
        return NULL;
    }
    batch->scratch = grown;
    D3D12_HEAP_PROPERTIES heap = {.Type = D3D12_HEAP_TYPE_DEFAULT};
    D3D12_RESOURCE_DESC desc = bdx_buffer_desc(bdx_align(size, 256u), D3D12_RESOURCE_FLAG_NONE);
    ID3D12Resource* resource = NULL;
    HRESULT result = ID3D12Device_CreateCommittedResource(encoder->device->device, &heap, D3D12_HEAP_FLAG_NONE, &desc, D3D12_RESOURCE_STATE_COMMON, NULL, &bdx_IID_ID3D12Resource, (void**)&resource);
    if (!bdx_check(encoder->device, result, "ID3D12Device::CreateCommittedResource (scratch)", error)) { return NULL; }
    batch->scratch[batch->scratchCount++] = resource;
    batch->scratchBytes += desc.Width;
    bdx_memory_add(encoder->device, desc.Width);
    return resource;
}

/* A shader-visible descriptor range of `count` entries in the batch's
 * current heap of `type`, moving to a new heap (and binding both) when the
 * current one is full. */
static bool bdx_descriptors(BdxEncoder* encoder, bool samplers, uint32_t count, D3D12_CPU_DESCRIPTOR_HANDLE* cpu, D3D12_GPU_DESCRIPTOR_HANDLE* gpu, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    BtrcGpuDevice* device = encoder->device;
    BdxPage** pages = samplers ? &batch->samplerPages : &batch->viewPages;
    BdxPage** free_ = samplers ? &device->freeSamplerPages : &device->freeViewPages;
    UINT increment = samplers ? device->samplerIncrement : device->viewIncrement;
    BdxPage* page = *pages;
    if (page == NULL || page->used + count > page->capacity) {
        page = *free_;
        if (page != NULL) {
            *free_ = page->next;
        } else {
            page = calloc(1, sizeof *page);
            if (page == NULL) {
                bdx_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Direct3D 12: out of memory allocating descriptors");
                return false;
            }
            page->capacity = samplers ? BDX_SAMPLER_PAGE : BDX_VIEW_PAGE;
            if (!bdx_descriptor_heap(device, samplers ? D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER : D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, page->capacity, true, &page->heap, error)) {
                free(page);
                return false;
            }
            page->cpu = bdx_heap_cpu(page->heap);
            page->gpu = bdx_heap_gpu(page->heap);
        }
        page->used = 0;
        page->next = *pages;
        *pages = page;
        ID3D12DescriptorHeap* heaps[2];
        UINT heapCount = 0;
        if (batch->viewPages != NULL) { heaps[heapCount++] = batch->viewPages->heap; }
        if (batch->samplerPages != NULL) { heaps[heapCount++] = batch->samplerPages->heap; }
        ID3D12GraphicsCommandList_SetDescriptorHeaps(encoder->list, heapCount, heaps);
    }
    cpu->ptr = page->cpu.ptr + (SIZE_T)page->used * increment;
    gpu->ptr = page->gpu.ptr + (UINT64)page->used * increment;
    page->used += count;
    return true;
}

/* Sets a call's pipeline, root signature and root arguments. `constants0`
 * and `constants1` are DWORDs 0 and 1 of the vertex stage's root constants
 * (the first vertex and first instance of a draw). */
static bool bdx_call_bind(BdxEncoder* encoder, const BdxCall* call, uint32_t constants0, uint32_t constants1, BtrcGpuError* error) {
    BtrcGpuPipeline* pipeline = call->pipeline;
    ID3D12GraphicsCommandList* list = encoder->list;
    bool graphics = pipeline->render;
    if (encoder->pipeline != pipeline) {
        if (graphics) {
            ID3D12GraphicsCommandList_SetGraphicsRootSignature(list, pipeline->root);
            ID3D12GraphicsCommandList_IASetPrimitiveTopology(list, pipeline->topology);
        } else {
            ID3D12GraphicsCommandList_SetComputeRootSignature(list, pipeline->root);
        }
        ID3D12GraphicsCommandList_SetPipelineState(list, pipeline->state);
        encoder->pipeline = pipeline;
    }
    const BdxBind* rows[2][BTRC_GPU_MAX_BINDING_SLOTS];
    memset(rows, 0, sizeof rows);
    for (uint32_t index = 0; index < call->bindCount; index++) { rows[call->binds[index].stage][call->binds[index].row] = &call->binds[index]; }
    BtrcGpuDevice* device = encoder->device;
    for (uint32_t stageIndex = 0; stageIndex < pipeline->stageCount; stageIndex++) {
        BdxStage* stage = &pipeline->stages[stageIndex];
        stage->constants[0] = stageIndex == 0 ? constants0 : 0u;
        stage->constants[1] = stageIndex == 0 ? constants1 : 0u;
        if (graphics) {
            ID3D12GraphicsCommandList_SetGraphicsRoot32BitConstants(list, stage->constantParam, stage->constantCount, stage->constants, 0);
        } else {
            ID3D12GraphicsCommandList_SetComputeRoot32BitConstants(list, stage->constantParam, stage->constantCount, stage->constants, 0);
        }
        D3D12_CPU_DESCRIPTOR_HANDLE tableCpu = {0};
        D3D12_GPU_DESCRIPTOR_HANDLE tableGpu = {0};
        D3D12_CPU_DESCRIPTOR_HANDLE samplerCpu = {0};
        D3D12_GPU_DESCRIPTOR_HANDLE samplerGpu = {0};
        if (stage->tableCount > 0 && !bdx_descriptors(encoder, false, stage->tableCount, &tableCpu, &tableGpu, error)) { return false; }
        if (stage->samplerCount > 0 && !bdx_descriptors(encoder, true, stage->samplerCount, &samplerCpu, &samplerGpu, error)) { return false; }
        for (uint32_t row = 0; row < stage->bindingCount; row++) {
            const BtrcGpuBindingDescriptor* binding = &stage->bindings[row];
            const BdxBind* bind = rows[stageIndex][row];
            const BdxRow* place = &stage->rows[row];
            switch (binding->kind) {
                case BTRC_GPU_BINDING_UNIFORM_BLOCK:
                    if (graphics) {
                        ID3D12GraphicsCommandList_SetGraphicsRootShaderResourceView(list, place->param, call->uniforms[stageIndex]);
                    } else {
                        ID3D12GraphicsCommandList_SetComputeRootShaderResourceView(list, place->param, call->uniforms[stageIndex]);
                    }
                    break;
                case BTRC_GPU_BINDING_BUFFER: {
                    D3D12_GPU_VIRTUAL_ADDRESS address = bind != NULL && bind->buffer != NULL ? bind->buffer->address + bind->offset : 0;
                    bool writes = binding->access != BTRC_GPU_ACCESS_READ;
                    if (address == 0) { break; }
                    if (graphics && writes) {
                        ID3D12GraphicsCommandList_SetGraphicsRootUnorderedAccessView(list, place->param, address);
                    } else if (graphics) {
                        ID3D12GraphicsCommandList_SetGraphicsRootShaderResourceView(list, place->param, address);
                    } else if (writes) {
                        ID3D12GraphicsCommandList_SetComputeRootUnorderedAccessView(list, place->param, address);
                    } else {
                        ID3D12GraphicsCommandList_SetComputeRootShaderResourceView(list, place->param, address);
                    }
                    break;
                }
                case BTRC_GPU_BINDING_TEXTURE:
                case BTRC_GPU_BINDING_SAMPLED_TEXTURE:
                case BTRC_GPU_BINDING_STORAGE_TEXTURE:
                    if (bind != NULL && bind->texture != NULL && bind->texture->views != NULL) {
                        bool uav = binding->kind == BTRC_GPU_BINDING_STORAGE_TEXTURE;
                        D3D12_CPU_DESCRIPTOR_HANDLE source = bdx_cpu_offset(bdx_heap_cpu(bind->texture->views), uav ? 1u : 0u, device->viewIncrement);
                        ID3D12Device_CopyDescriptorsSimple(device->device, 1, bdx_cpu_offset(tableCpu, place->table, device->viewIncrement), source, D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
                    }
                    if (binding->kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE) {
                        ID3D12DescriptorHeap* sampler = bind != NULL && bind->sampler != NULL ? bind->sampler->heap : device->defaultSampler;
                        ID3D12Device_CopyDescriptorsSimple(device->device, 1, bdx_cpu_offset(samplerCpu, place->sampler, device->samplerIncrement), bdx_heap_cpu(sampler), D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER);
                    }
                    break;
                case BTRC_GPU_BINDING_SAMPLER: {
                    ID3D12DescriptorHeap* sampler = bind != NULL && bind->sampler != NULL ? bind->sampler->heap : device->defaultSampler;
                    ID3D12Device_CopyDescriptorsSimple(device->device, 1, bdx_cpu_offset(samplerCpu, place->sampler, device->samplerIncrement), bdx_heap_cpu(sampler), D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER);
                    break;
                }
                default: break;
            }
        }
        if (stage->tableCount > 0) {
            if (graphics) {
                ID3D12GraphicsCommandList_SetGraphicsRootDescriptorTable(list, stage->tableParam, tableGpu);
            } else {
                ID3D12GraphicsCommandList_SetComputeRootDescriptorTable(list, stage->tableParam, tableGpu);
            }
        }
        if (stage->samplerCount > 0) {
            if (graphics) {
                ID3D12GraphicsCommandList_SetGraphicsRootDescriptorTable(list, stage->samplerParam, samplerGpu);
            } else {
                ID3D12GraphicsCommandList_SetComputeRootDescriptorTable(list, stage->samplerParam, samplerGpu);
            }
        }
    }
    return true;
}

static bool bdx_encode_dispatch(BdxEncoder* encoder, const BdxCommand* command, BtrcGpuError* error) {
    const BdxDispatch* data = command->payload;
    const BdxCall* call = &data->call;
    bdx_call_barriers(encoder, call);
    if (command->op == BDX_OP_DISPATCH_INDIRECT) { bdx_buffer_use(encoder, data->indirect, D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT, 0); }
    bdx_barriers_flush(encoder);
    if (!bdx_call_bind(encoder, call, 0, 0, error)) { return false; }
    if (command->op == BDX_OP_DISPATCH_INDIRECT) {
        ID3D12GraphicsCommandList_ExecuteIndirect(encoder->list, encoder->device->dispatchSignature, 1, data->indirect->resource, data->offset, NULL, 0);
    } else {
        ID3D12GraphicsCommandList_Dispatch(encoder->list, data->x, data->y, data->z);
    }
    return true;
}

static bool bdx_encode_copy_buffer(BdxEncoder* encoder, const BdxCommand* command, BtrcGpuError* error) {
    const BdxCopy* data = command->payload;
    BtrcGpuBuffer* source = data->source;
    BtrcGpuBuffer* destination = data->destination;
    uint64_t size = data->size;
    if (source == destination) {
        /* One resource cannot be in COPY_SOURCE and COPY_DEST at once: go
         * through scratch. */
        ID3D12Resource* scratch = bdx_scratch(encoder, size, error);
        if (scratch == NULL) { return false; }
        bdx_buffer_use(encoder, source, D3D12_RESOURCE_STATE_COPY_SOURCE, 0);
        bdx_transition(encoder, scratch, 0, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_DEST);
        bdx_barriers_flush(encoder);
        ID3D12GraphicsCommandList_CopyBufferRegion(encoder->list, scratch, 0, source->resource, data->sourceOffset, size);
        bdx_transition(encoder, scratch, 0, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COPY_SOURCE);
        bdx_buffer_use(encoder, destination, D3D12_RESOURCE_STATE_COPY_DEST, 0);
        bdx_barriers_flush(encoder);
        ID3D12GraphicsCommandList_CopyBufferRegion(encoder->list, destination->resource, data->destinationOffset, scratch, 0, size);
        return true;
    }
    bdx_buffer_use(encoder, source, D3D12_RESOURCE_STATE_COPY_SOURCE, 0);
    bdx_buffer_use(encoder, destination, D3D12_RESOURCE_STATE_COPY_DEST, 0);
    bdx_barriers_flush(encoder);
    ID3D12GraphicsCommandList_CopyBufferRegion(encoder->list, destination->resource, data->destinationOffset, source->resource, data->sourceOffset, size);
    return true;
}

static D3D12_TEXTURE_COPY_LOCATION bdx_location_subresource(const BtrcGpuTexture* texture, UINT subresource) {
    D3D12_TEXTURE_COPY_LOCATION location;
    memset(&location, 0, sizeof location);
    location.pResource = texture->resource;
    location.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    location.SubresourceIndex = subresource;
    return location;
}

static D3D12_TEXTURE_COPY_LOCATION bdx_location_footprint(ID3D12Resource* buffer, uint64_t offset, DXGI_FORMAT format, uint32_t width, uint32_t height, uint32_t depth, uint32_t pitch) {
    D3D12_TEXTURE_COPY_LOCATION location;
    memset(&location, 0, sizeof location);
    location.pResource = buffer;
    location.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    location.PlacedFootprint.Offset = offset;
    location.PlacedFootprint.Footprint.Format = format;
    location.PlacedFootprint.Footprint.Width = width;
    location.PlacedFootprint.Footprint.Height = height;
    location.PlacedFootprint.Footprint.Depth = depth;
    location.PlacedFootprint.Footprint.RowPitch = pitch;
    return location;
}

static bool bdx_encode_copy_texture(BdxEncoder* encoder, const BdxCommand* command) {
    const BdxTextures* data = command->payload;
    const BtrcGpuTextureRegion* source = &data->source;
    const BtrcGpuTextureRegion* destination = &data->destination;
    uint32_t sourceLayer = 0;
    uint32_t destinationLayer = 0;
    uint32_t layers = 0;
    uint32_t ignored = 0;
    bdx_region_layers(source, &sourceLayer, &layers);
    bdx_region_layers(destination, &destinationLayer, &ignored);
    bdx_texture_use(encoder, source->texture, source->mipLevel, 1, sourceLayer, layers, D3D12_RESOURCE_STATE_COPY_SOURCE, 0);
    bdx_texture_use(encoder, destination->texture, destination->mipLevel, 1, destinationLayer, ignored, D3D12_RESOURCE_STATE_COPY_DEST, 0);
    bdx_barriers_flush(encoder);
    bool sourceVolume = bdx_volume(source->texture);
    bool destinationVolume = bdx_volume(destination->texture);
    uint32_t depth = source->depth > 0u ? source->depth : 1u;
    uint32_t copies = sourceVolume && destinationVolume ? 1u : depth;
    for (uint32_t plane = 0; plane < source->texture->planes; plane++) {
        for (uint32_t index = 0; index < copies; index++) {
            uint32_t slices = copies == 1u ? depth : 1u;
            D3D12_BOX box = {
                .left = source->x,
                .top = source->y,
                .front = sourceVolume ? source->z + (copies == 1u ? 0u : index) : 0u,
                .right = source->x + source->width,
                .bottom = source->y + source->height,
            };
            box.back = box.front + slices;
            D3D12_TEXTURE_COPY_LOCATION from = bdx_location_subresource(source->texture, bdx_subresource(source->texture, source->mipLevel, sourceVolume ? 0u : source->z + index, plane));
            D3D12_TEXTURE_COPY_LOCATION to = bdx_location_subresource(destination->texture, bdx_subresource(destination->texture, destination->mipLevel, destinationVolume ? 0u : destination->z + index, plane));
            UINT z = destinationVolume ? destination->z + (copies == 1u ? 0u : index) : 0u;
            ID3D12GraphicsCommandList_CopyTextureRegion(encoder->list, &to, destination->x, destination->y, z, &from, &box);
        }
    }
    return true;
}

/* The format a buffer footprint of the texture's addressed plane names. */
static DXGI_FORMAT bdx_footprint_format(const BtrcGpuTexture* texture, uint32_t aspect) {
    if (texture->format->stencil && aspect == BTRC_GPU_ASPECT_STENCIL) { return DXGI_FORMAT_R8_TYPELESS; }
    if (texture->format->depth) { return DXGI_FORMAT_R32_TYPELESS; }
    return texture->resourceFormat;
}

/* Copy each occupied span in the planned layout without touching padding. */
static void bdx_repack(BdxEncoder* encoder, ID3D12Resource* buffer, ID3D12Resource* staged,
    const BtrcGpuTexelLayout* layout, const BdxCopyPlan* plan, bool upload) {
    for (uint32_t slice = 0; slice < plan->copySlices; slice++) {
        for (uint32_t row = 0; row < plan->copyRows; row++) {
            BdxCopySpan span = bdx_copy_span(plan, layout, slice, row);
            if (upload) {
                ID3D12GraphicsCommandList_CopyBufferRegion(encoder->list, staged, span.staged, buffer, span.resource, plan->copyBytes);
            } else {
                ID3D12GraphicsCommandList_CopyBufferRegion(encoder->list, buffer, span.resource, staged, span.staged, plan->copyBytes);
            }
        }
    }
}

static bool bdx_encode_texels(BdxEncoder* encoder, const BdxCommand* command, BtrcGpuError* error) {
    const BdxTexels* data = command->payload;
    bool upload = command->op == BDX_OP_BUFFER_TO_TEXTURE;
    BtrcGpuBuffer* buffer = data->buffer;
    const BtrcGpuTexelLayout* layout = &data->layout;
    const BtrcGpuTextureRegion* region = &data->region;
    BtrcGpuTexture* texture = region->texture;
    bool volume = bdx_volume(texture);
    BdxCopyPlan plan = bdx_plan_copy(region, layout, volume, texture->format->depth, texture->format->stencil,
        texture->format->texelSize, BDX_PITCH_ALIGNMENT, BDX_PLACEMENT_ALIGNMENT);
    DXGI_FORMAT format = bdx_footprint_format(texture, region->aspect);
    ID3D12Resource* staged = buffer->resource;
    if (!plan.direct) {
        staged = bdx_scratch(encoder, plan.stride * plan.depth, error);
        if (staged == NULL) { return false; }
        bdx_transition(encoder, staged, 0, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_DEST);
    }
    if (upload) {
        bdx_buffer_use(encoder, buffer, D3D12_RESOURCE_STATE_COPY_SOURCE, 0);
        if (!plan.direct) {
            bdx_barriers_flush(encoder);
            bdx_repack(encoder, buffer->resource, staged, layout, &plan, true);
            bdx_transition(encoder, staged, 0, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COPY_SOURCE);
        }
        bdx_texture_use(encoder, texture, region->mipLevel, 1, plan.layer, plan.layers, D3D12_RESOURCE_STATE_COPY_DEST, 0);
    } else {
        bdx_texture_use(encoder, texture, region->mipLevel, 1, plan.layer, plan.layers, D3D12_RESOURCE_STATE_COPY_SOURCE, 0);
        if (plan.direct) { bdx_buffer_use(encoder, buffer, D3D12_RESOURCE_STATE_COPY_DEST, 0); }
    }
    bdx_barriers_flush(encoder);
    for (uint32_t index = 0; index < plan.layers; index++) {
        UINT subresource = bdx_subresource(texture, region->mipLevel, plan.layer + index, plan.plane);
        D3D12_TEXTURE_COPY_LOCATION texels = bdx_location_subresource(texture, subresource);
        D3D12_TEXTURE_COPY_LOCATION footprint = bdx_location_footprint(staged, plan.offset + index * plan.stride,
            format, region->width, volume ? plan.rows : region->height, volume ? plan.depth : 1u, plan.pitch);
        if (upload) {
            D3D12_BOX box = {.left = 0, .top = 0, .front = 0, .right = region->width, .bottom = region->height, .back = volume ? plan.depth : 1u};
            ID3D12GraphicsCommandList_CopyTextureRegion(encoder->list, &texels, region->x, region->y, volume ? region->z : 0u, &footprint, &box);
        } else {
            D3D12_BOX box = {
                .left = region->x,
                .top = region->y,
                .front = volume ? region->z : 0u,
                .right = region->x + region->width,
                .bottom = region->y + region->height,
                .back = volume ? region->z + plan.depth : 1u,
            };
            ID3D12GraphicsCommandList_CopyTextureRegion(encoder->list, &footprint, 0, 0, 0, &texels, &box);
        }
    }
    if (!upload && !plan.direct) {
        bdx_transition(encoder, staged, 0, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COPY_SOURCE);
        bdx_buffer_use(encoder, buffer, D3D12_RESOURCE_STATE_COPY_DEST, 0);
        bdx_barriers_flush(encoder);
        bdx_repack(encoder, buffer->resource, staged, layout, &plan, false);
    }
    return true;
}

static void bdx_encode_render_begin(BdxEncoder* encoder, const BdxPass* pass) {
    const BtrcGpuRenderPassDescriptor* descriptor = &pass->descriptor;
    for (uint32_t index = 0; index < descriptor->colorCount; index++) {
        const BtrcGpuColorAttachment* color = &descriptor->colors[index];
        bdx_texture_use(encoder, color->texture, color->mipLevel, 1, bdx_volume(color->texture) ? 0u : color->layer, 1, D3D12_RESOURCE_STATE_RENDER_TARGET, 0);
    }
    BtrcGpuTexture* depth = descriptor->depthStencil.texture;
    if (depth != NULL) { bdx_texture_use(encoder, depth, 0, 1, 0, 1, D3D12_RESOURCE_STATE_DEPTH_WRITE, 0); }
    bdx_barriers_flush(encoder);
    ID3D12GraphicsCommandList* list = encoder->list;
    ID3D12GraphicsCommandList_OMSetRenderTargets(list, descriptor->colorCount, descriptor->colorCount > 0 ? pass->colors : NULL, FALSE, depth != NULL ? &pass->depth : NULL);
    for (uint32_t index = 0; index < descriptor->colorCount; index++) {
        if (descriptor->colors[index].load == BTRC_GPU_LOAD_CLEAR) { ID3D12GraphicsCommandList_ClearRenderTargetView(list, pass->colors[index], descriptor->colors[index].clear, 0, NULL); }
    }
    if (depth != NULL) {
        D3D12_CLEAR_FLAGS flags = 0;
        if (descriptor->depthStencil.depthLoad == BTRC_GPU_LOAD_CLEAR) { flags |= D3D12_CLEAR_FLAG_DEPTH; }
        if (depth->format->stencil && descriptor->depthStencil.stencilLoad == BTRC_GPU_LOAD_CLEAR) { flags |= D3D12_CLEAR_FLAG_STENCIL; }
        if (flags != 0) { ID3D12GraphicsCommandList_ClearDepthStencilView(list, pass->depth, flags, descriptor->depthStencil.clearDepth, (UINT8)(descriptor->depthStencil.clearStencil & 0xFFu), 0, NULL); }
    }
    D3D12_VIEWPORT viewport = {0.0f, 0.0f, (float)pass->width, (float)pass->height, 0.0f, 1.0f};
    D3D12_RECT scissor = {0, 0, (LONG)pass->width, (LONG)pass->height};
    ID3D12GraphicsCommandList_RSSetViewports(list, 1, &viewport);
    ID3D12GraphicsCommandList_RSSetScissorRects(list, 1, &scissor);
    ID3D12GraphicsCommandList_OMSetStencilRef(list, 0);
    const FLOAT zeroBlend[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    ID3D12GraphicsCommandList_OMSetBlendFactor(list, zeroBlend);
    encoder->pass = pass;
    memset(encoder->vertexBuffers, 0, sizeof encoder->vertexBuffers);
    encoder->indexBuffer = NULL;
}

/* Resolves the pass's multisampled colors into their single-sample twins. */
static void bdx_encode_render_end(BdxEncoder* encoder) {
    const BdxPass* pass = encoder->pass;
    encoder->pass = NULL;
    if (pass == NULL) { return; }
    const BtrcGpuRenderPassDescriptor* descriptor = &pass->descriptor;
    bool any = false;
    for (uint32_t index = 0; index < descriptor->colorCount; index++) {
        const BtrcGpuColorAttachment* color = &descriptor->colors[index];
        if (color->resolve == NULL) { continue; }
        bdx_texture_use(encoder, color->texture, 0, 1, color->layer, 1, D3D12_RESOURCE_STATE_RESOLVE_SOURCE, 0);
        bdx_texture_use(encoder, color->resolve, 0, 1, 0, 1, D3D12_RESOURCE_STATE_RESOLVE_DEST, 0);
        any = true;
    }
    if (!any) { return; }
    bdx_barriers_flush(encoder);
    for (uint32_t index = 0; index < descriptor->colorCount; index++) {
        const BtrcGpuColorAttachment* color = &descriptor->colors[index];
        if (color->resolve == NULL) { continue; }
        ID3D12GraphicsCommandList_ResolveSubresource(encoder->list, color->resolve->resource, 0, color->texture->resource, bdx_subresource(color->texture, 0, color->layer, 0), color->texture->format->typed);
    }
}

static bool bdx_encode_draw(BdxEncoder* encoder, const BdxCommand* command, BtrcGpuError* error) {
    const BdxDraw* data = command->payload;
    const BdxCall* call = &data->call;
    BtrcGpuPipeline* pipeline = call->pipeline;
    bool indexed = data->indexed;
    ID3D12GraphicsCommandList* list = encoder->list;
    bdx_call_barriers(encoder, call);
    for (uint32_t index = 0; index < pipeline->vertexBufferCount; index++) { bdx_buffer_use(encoder, encoder->vertexBuffers[index], D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER, 0); }
    if (indexed) { bdx_buffer_use(encoder, encoder->indexBuffer, D3D12_RESOURCE_STATE_INDEX_BUFFER, 0); }

    /* ExecuteIndirect reads the first vertex (or base vertex) and first
     * instance as root constants ahead of each draw's arguments, so the
     * caller's records are rearranged into scratch with two copies a draw. */
    ID3D12Resource* arguments = NULL;
    uint32_t argumentStride = indexed ? 28u : 24u;
    if (command->op == BDX_OP_DRAW_INDIRECT) {
        BtrcGpuBuffer* indirect = data->indirect;
        uint32_t drawCount = data->drawCount;
        arguments = bdx_scratch(encoder, (uint64_t)argumentStride * (drawCount > 0u ? drawCount : 1u), error);
        if (arguments == NULL) { return false; }
        bdx_buffer_use(encoder, indirect, D3D12_RESOURCE_STATE_COPY_SOURCE, 0);
        bdx_transition(encoder, arguments, 0, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_DEST);
        bdx_barriers_flush(encoder);
        uint64_t recordBytes = indexed ? 20u : 16u;
        uint64_t firsts = indexed ? 12u : 8u;
        for (uint32_t draw = 0; draw < drawCount; draw++) {
            uint64_t from = data->offset + (uint64_t)draw * data->stride;
            uint64_t to = (uint64_t)draw * argumentStride;
            ID3D12GraphicsCommandList_CopyBufferRegion(list, arguments, to + 8u, indirect->resource, from, recordBytes);
            ID3D12GraphicsCommandList_CopyBufferRegion(list, arguments, to, indirect->resource, from + firsts, 8u);
        }
        bdx_transition(encoder, arguments, 0, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT);
    }
    bdx_barriers_flush(encoder);
    uint32_t first = indexed ? (uint32_t)data->base : data->first;
    if (!bdx_call_bind(encoder, call, first, data->firstInstance, error)) { return false; }
    D3D12_VERTEX_BUFFER_VIEW views[BTRC_GPU_MAX_VERTEX_BUFFERS];
    memset(views, 0, sizeof views);
    for (uint32_t index = 0; index < pipeline->vertexBufferCount; index++) {
        BtrcGpuBuffer* buffer = encoder->vertexBuffers[index];
        if (buffer == NULL) { continue; }
        uint64_t offset = encoder->vertexOffsets[index];
        views[index].BufferLocation = buffer->address + offset;
        views[index].SizeInBytes = (UINT)(buffer->allocated > offset ? buffer->allocated - offset : 0u);
        views[index].StrideInBytes = pipeline->strides[index];
    }
    if (pipeline->vertexBufferCount > 0) { ID3D12GraphicsCommandList_IASetVertexBuffers(list, 0, pipeline->vertexBufferCount, views); }
    if (indexed && encoder->indexBuffer != NULL) {
        uint64_t offset = encoder->indexOffset;
        D3D12_INDEX_BUFFER_VIEW view = {
            .BufferLocation = encoder->indexBuffer->address + offset,
            .SizeInBytes = (UINT)(encoder->indexBuffer->allocated > offset ? encoder->indexBuffer->allocated - offset : 0u),
            .Format = encoder->indexFormat == BTRC_GPU_INDEX_UINT16 ? DXGI_FORMAT_R16_UINT : DXGI_FORMAT_R32_UINT,
        };
        ID3D12GraphicsCommandList_IASetIndexBuffer(list, &view);
    }
    if (command->op == BDX_OP_DRAW_INDIRECT) {
        if (data->drawCount > 0) { ID3D12GraphicsCommandList_ExecuteIndirect(list, pipeline->drawSignatures[indexed ? 1 : 0], data->drawCount, arguments, 0, NULL, 0); }
    } else if (indexed) {
        ID3D12GraphicsCommandList_DrawIndexedInstanced(list, data->count, data->instances, data->first, data->base, data->firstInstance);
    } else {
        ID3D12GraphicsCommandList_DrawInstanced(list, data->count, data->instances, data->first, data->firstInstance);
    }
    return true;
}

static bool bdx_encode_mipmaps(BdxEncoder* encoder, const BdxCommand* command, BtrcGpuError* error) {
    const BdxMipmaps* data = command->payload;
    BtrcGpuTexture* texture = data->texture;
    BtrcGpuDevice* device = encoder->device;
    ID3D12GraphicsCommandList* list = encoder->list;
    bool volume = bdx_volume(texture);
    bool array = texture->plan.arrayView;
    for (uint32_t mip = 1; mip < texture->mips; mip++) {
        uint32_t width = bdx_mip_extent(texture->descriptor.width, mip);
        uint32_t height = bdx_mip_extent(texture->descriptor.height, mip);
        uint32_t slices = volume ? bdx_mip_extent(texture->descriptor.depthOrLayers, mip) : texture->layers;
        bdx_texture_use(encoder, texture, mip - 1u, 1, 0, texture->layers, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE, 0);
        bdx_texture_use(encoder, texture, mip, 1, 0, texture->layers, D3D12_RESOURCE_STATE_RENDER_TARGET, 0);
        bdx_barriers_flush(encoder);
        D3D12_CPU_DESCRIPTOR_HANDLE cpu;
        D3D12_GPU_DESCRIPTOR_HANDLE gpu;
        if (!bdx_descriptors(encoder, false, 1, &cpu, &gpu, error)) { return false; }
        /* A view of the level above alone, so the shader samples at LOD 0. */
        D3D12_SHADER_RESOURCE_VIEW_DESC srv;
        memset(&srv, 0, sizeof srv);
        srv.Format = texture->format->srv;
        srv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        if (volume) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE3D;
            srv.Texture3D.MostDetailedMip = mip - 1u;
            srv.Texture3D.MipLevels = 1;
        } else if (array) {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2DARRAY;
            srv.Texture2DArray.MostDetailedMip = mip - 1u;
            srv.Texture2DArray.MipLevels = 1;
            srv.Texture2DArray.ArraySize = texture->layers;
        } else {
            srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
            srv.Texture2D.MostDetailedMip = mip - 1u;
            srv.Texture2D.MipLevels = 1;
        }
        ID3D12Device_CreateShaderResourceView(device->device, texture->resource, &srv, cpu);
        ID3D12GraphicsCommandList_SetGraphicsRootSignature(list, device->mipRoot);
        ID3D12GraphicsCommandList_SetPipelineState(list, data->state);
        ID3D12GraphicsCommandList_IASetPrimitiveTopology(list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ID3D12GraphicsCommandList_SetGraphicsRootDescriptorTable(list, 1, gpu);
        D3D12_VIEWPORT viewport = {0.0f, 0.0f, (float)width, (float)height, 0.0f, 1.0f};
        D3D12_RECT scissor = {0, 0, (LONG)width, (LONG)height};
        ID3D12GraphicsCommandList_RSSetViewports(list, 1, &viewport);
        ID3D12GraphicsCommandList_RSSetScissorRects(list, 1, &scissor);
        for (uint32_t slice = 0; slice < slices; slice++) {
            D3D12_CPU_DESCRIPTOR_HANDLE target;
            if (!bdx_texture_target(texture, slice, mip, &target, error)) { return false; }
            ID3D12GraphicsCommandList_OMSetRenderTargets(list, 1, &target, FALSE, NULL);
            float constants[4] = {1.0f / (float)width, 1.0f / (float)height, volume ? ((float)slice + 0.5f) / (float)slices : (float)slice, 0.0f};
            ID3D12GraphicsCommandList_SetGraphicsRoot32BitConstants(list, 0, 4, constants, 0);
            ID3D12GraphicsCommandList_DrawInstanced(list, 3, 1, 0, 0);
        }
    }
    /* The next call sets its own root signature and pipeline. */
    encoder->pipeline = NULL;
    return true;
}

static bool bdx_encode(BdxEncoder* encoder, BtrcGpuError* error) {
    BtrcGpuBatch* batch = encoder->batch;
    ID3D12GraphicsCommandList* list = encoder->list;
    for (uint32_t index = 0; index < batch->commandCount; index++) {
        const BdxCommand* command = &batch->commands[index];
        switch (command->op) {
            case BDX_OP_DISPATCH:
            case BDX_OP_DISPATCH_INDIRECT:
                if (!bdx_encode_dispatch(encoder, command, error)) { return false; }
                break;
            case BDX_OP_COPY_BUFFER:
                if (!bdx_encode_copy_buffer(encoder, command, error)) { return false; }
                break;
            case BDX_OP_COPY_TEXTURE: bdx_encode_copy_texture(encoder, command); break;
            case BDX_OP_BUFFER_TO_TEXTURE:
            case BDX_OP_TEXTURE_TO_BUFFER:
                if (!bdx_encode_texels(encoder, command, error)) { return false; }
                break;
            case BDX_OP_RENDER_BEGIN: bdx_encode_render_begin(encoder, command->payload); break;
            case BDX_OP_RENDER_END: bdx_encode_render_end(encoder); break;
            case BDX_OP_VIEWPORT: {
                const BdxViewport* view = command->payload;
                D3D12_VIEWPORT viewport = {view->x, view->y, view->width, view->height, view->minDepth, view->maxDepth};
                ID3D12GraphicsCommandList_RSSetViewports(list, 1, &viewport);
                break;
            }
            case BDX_OP_SCISSOR: {
                BtrcGpuDamageRect area = *(const BtrcGpuDamageRect*)command->payload;
                if (encoder->pass != NULL) { area = bdx_clip_rect(area, encoder->pass->width, encoder->pass->height); }
                D3D12_RECT rect = {(LONG)area.x, (LONG)area.y, (LONG)(area.x + area.width), (LONG)(area.y + area.height)};
                ID3D12GraphicsCommandList_RSSetScissorRects(list, 1, &rect);
                break;
            }
            case BDX_OP_STENCIL_REFERENCE: ID3D12GraphicsCommandList_OMSetStencilRef(list, ((const BdxStencil*)command->payload)->reference); break;
            case BDX_OP_BLEND_CONSTANTS: ID3D12GraphicsCommandList_OMSetBlendFactor(list, ((const BdxBlend*)command->payload)->values); break;
            case BDX_OP_VERTEX_BUFFER: {
                const BdxVertex* data = command->payload;
                if (data->index < BTRC_GPU_MAX_VERTEX_BUFFERS) {
                    encoder->vertexBuffers[data->index] = data->buffer;
                    encoder->vertexOffsets[data->index] = data->offset;
                }
                break;
            }
            case BDX_OP_INDEX_BUFFER: {
                const BdxVertex* data = command->payload;
                encoder->indexBuffer = data->buffer;
                encoder->indexOffset = data->offset;
                encoder->indexFormat = data->format;
                break;
            }
            case BDX_OP_DRAW:
            case BDX_OP_DRAW_INDEXED:
            case BDX_OP_DRAW_INDIRECT:
                if (!bdx_encode_draw(encoder, command, error)) { return false; }
                break;
            case BDX_OP_PRESENT: bdx_texture_use_all(encoder, ((const BdxPresent*)command->payload)->texture, D3D12_RESOURCE_STATE_PRESENT, 0); break;
            case BDX_OP_MIPMAPS:
                if (!bdx_encode_mipmaps(encoder, command, error)) { return false; }
                break;
            case BDX_OP_OCCLUSION_RESET: {
                const BdxOcclusionReset* data = command->payload;
                ID3D12GraphicsCommandList_CopyBufferRegion(
                    list,
                    data->pool->readback,
                    (UINT64)data->first * sizeof(uint64_t),
                    data->zeros,
                    data->zerosOffset,
                    (UINT64)data->count * sizeof(uint64_t));
                memset(data->pool->written + data->first, 0, (size_t)data->count);
                break;
            }
            case BDX_OP_OCCLUSION_BEGIN: {
                const BdxOcclusion* data = command->payload;
                D3D12_QUERY_TYPE type = data->precise ? D3D12_QUERY_TYPE_OCCLUSION : D3D12_QUERY_TYPE_BINARY_OCCLUSION;
                encoder->occlusionType = type;
                ID3D12GraphicsCommandList_BeginQuery(list, data->pool->heap, type, data->slot);
                break;
            }
            case BDX_OP_OCCLUSION_END: {
                const BdxOcclusion* data = command->payload;
                D3D12_QUERY_TYPE type = encoder->occlusionType;
                ID3D12GraphicsCommandList_EndQuery(list, data->pool->heap, type, data->slot);
                ID3D12GraphicsCommandList_ResolveQueryData(
                    list,
                    data->pool->heap,
                    type,
                    data->slot,
                    1u,
                    data->pool->readback,
                    (UINT64)data->slot * sizeof(uint64_t));
                data->pool->written[data->slot] = 1u;
                break;
            }
            default: break;
        }
    }
    bdx_barriers_flush(encoder);
    return true;
}

/* ------------------------------------------------------------------ */
/* Submission and retirement                                           */
/* ------------------------------------------------------------------ */

/* A command allocator and list no submission is using, reset for recording. */
static BdxCommands* bdx_commands_take(BtrcGpuDevice* device, BtrcGpuError* error) {
    BdxCommands* commands = device->freeCommands;
    if (commands != NULL) {
        device->freeCommands = commands->next;
        commands->next = NULL;
        HRESULT result = ID3D12CommandAllocator_Reset(commands->allocator);
        if (SUCCEEDED(result)) { result = ID3D12GraphicsCommandList_Reset(commands->list, commands->allocator, NULL); }
        if (!bdx_check(device, result, "ID3D12GraphicsCommandList::Reset", error)) {
            ID3D12GraphicsCommandList_Release(commands->list);
            ID3D12CommandAllocator_Release(commands->allocator);
            free(commands);
            return NULL;
        }
        return commands;
    }
    commands = calloc(1, sizeof *commands);
    if (commands == NULL) {
        bdx_fail(error, BTRC_GPU_OUT_OF_MEMORY, "Direct3D 12: out of memory creating a command list");
        return NULL;
    }
    HRESULT result = ID3D12Device_CreateCommandAllocator(device->device, D3D12_COMMAND_LIST_TYPE_DIRECT, &bdx_IID_ID3D12CommandAllocator, (void**)&commands->allocator);
    if (!bdx_check(device, result, "ID3D12Device::CreateCommandAllocator", error)) {
        free(commands);
        return NULL;
    }
    result = ID3D12Device_CreateCommandList(device->device, 0, D3D12_COMMAND_LIST_TYPE_DIRECT, commands->allocator, NULL, &bdx_IID_ID3D12GraphicsCommandList, (void**)&commands->list);
    if (!bdx_check(device, result, "ID3D12Device::CreateCommandList", error)) {
        ID3D12CommandAllocator_Release(commands->allocator);
        free(commands);
        return NULL;
    }
    return commands;
}

static void bdx_batch_native_release(BtrcGpuBatch* batch) {
    BtrcGpuDevice* device = batch->device;
    BdxPage** lists[2] = {&batch->viewPages, &batch->samplerPages};
    BdxPage** frees[2] = {&device->freeViewPages, &device->freeSamplerPages};
    for (uint32_t kind = 0; kind < 2; kind++) {
        while (*lists[kind] != NULL) {
            BdxPage* page = *lists[kind];
            *lists[kind] = page->next;
            page->next = *frees[kind];
            *frees[kind] = page;
        }
    }
    for (uint32_t index = 0; index < batch->scratchCount; index++) { ID3D12Resource_Release(batch->scratch[index]); }
    batch->scratchCount = 0;
    bdx_memory_remove(device, batch->scratchBytes);
    batch->scratchBytes = 0;
    if (batch->recorded != NULL) {
        batch->recorded->next = device->freeCommands;
        device->freeCommands = batch->recorded;
        batch->recorded = NULL;
    }
}

static void bdx_fence_lock(BtrcGpuDevice* device) {
    while (atomic_flag_test_and_set_explicit(&device->fenceLock, memory_order_acquire)) {}
}

static void bdx_fence_unlock(BtrcGpuDevice* device) { atomic_flag_clear_explicit(&device->fenceLock, memory_order_release); }

static BdxFenceInfo* bdx_fence_info(BtrcGpuFence* fence) { return &fence->info; }

static BtrcGpuFence* bdx_new_fence(void) { return malloc(sizeof(BtrcGpuFence)); }

static void bdx_publish_fence(BtrcGpuFence* fence, uint64_t previousEnd, bool telemetry) {
    atomic_init(&fence->refs, 2u);
    atomic_init(&fence->reportExecution, telemetry);
    atomic_init(&fence->gpuNs, BTRC_GPU_EXECUTION_UNAVAILABLE);
    atomic_init(&fence->previousEnd, previousEnd);
    atomic_store(&fence->info.device->submitted, fence->info.value);
}

static void bdx_fence_destroy(BtrcGpuFence* fence) {
    if (fence != NULL && atomic_fetch_sub_explicit(&fence->refs, 1u, memory_order_acq_rel) == 1u) {
        bdx_recycle_fence(fence);
    }
}

/* Read completed queries only. A generation change means a later batch
 * reused this slot. Its former owner already cached the timing on the fence. */
static bool bdx_read_stamps(BtrcGpuDevice* device, uint32_t slot, uint64_t generation, uint64_t* begin, uint64_t* end) {
    if (slot >= BDX_QUERY_SLOTS || atomic_load(&device->lost)) { return false; }
    if (atomic_load_explicit(&device->queryGeneration[slot], memory_order_acquire) != generation) { return false; }
    *begin = device->timestampValues[2u * slot];
    *end = device->timestampValues[2u * slot + 1u];
    if (*end < *begin) { return false; }
    return atomic_load_explicit(&device->queryGeneration[slot], memory_order_acquire) == generation;
}

static uint64_t bdx_previous_end(BtrcGpuFence* fence) {
    return atomic_load_explicit(&fence->previousEnd, memory_order_acquire);
}

static uint64_t bdx_cached_time(BtrcGpuFence* fence) {
    return atomic_load_explicit(&fence->gpuNs, memory_order_acquire);
}

static uint64_t bdx_cache_time(BtrcGpuFence* fence, uint64_t measured) {
    uint_fast64_t expected = BTRC_GPU_EXECUTION_UNAVAILABLE;
    return atomic_compare_exchange_strong(&fence->gpuNs, &expected, measured) ? measured : expected;
}

static void bdx_publish_time(BtrcGpuFence* fence, uint64_t ns, BtrcGpuFence* next, uint64_t end) {
    atomic_store_explicit(&fence->gpuNs, ns, memory_order_release);
    if (next != NULL) { atomic_store_explicit(&next->previousEnd, end, memory_order_release); }
}

static bool bdx_record_list(BtrcGpuBatch* batch, BdxFenceInfo* info, BtrcGpuError* error) {
    BtrcGpuDevice* device = batch->device;
    BdxEncoder encoder;
    memset(&encoder, 0, sizeof encoder);
    encoder.batch = batch;
    encoder.device = device;
    encoder.list = batch->recorded->list;
    encoder.encoding = ++device->encodings;
    /* The batch's GPU time: a timestamp before its first command and one
     * after its last, resolved into the readback buffer. */
    uint32_t slot = info->slot;
    if (slot < BDX_QUERY_SLOTS) {
        info->generation = atomic_fetch_add_explicit(&device->queryGeneration[slot], 1u, memory_order_acq_rel) + 1u;
        ID3D12GraphicsCommandList_EndQuery(encoder.list, device->timestamps, D3D12_QUERY_TYPE_TIMESTAMP, 2u * slot);
    }
    bool encoded = bdx_encode(&encoder, error);
    if (slot < BDX_QUERY_SLOTS) {
        ID3D12GraphicsCommandList_EndQuery(encoder.list, device->timestamps, D3D12_QUERY_TYPE_TIMESTAMP, 2u * slot + 1u);
        ID3D12GraphicsCommandList_ResolveQueryData(encoder.list, device->timestamps, D3D12_QUERY_TYPE_TIMESTAMP, 2u * slot, 2u, device->timestampReadback, 2u * slot * sizeof(uint64_t));
    }
    HRESULT result = ID3D12GraphicsCommandList_Close(encoder.list);
    return encoded && bdx_check(device, result, "ID3D12GraphicsCommandList::Close", error);
}

static void bdx_execute_list(BtrcGpuBatch* batch) {
    ID3D12CommandList* lists[1] = {(ID3D12CommandList*)(void*)batch->recorded->list};
    ID3D12CommandQueue_ExecuteCommandLists(batch->device->queue, 1, lists);
}

static bool bdx_signal_queue(BtrcGpuDevice* device, uint64_t value, BtrcGpuError* error) {
    HRESULT result = ID3D12CommandQueue_Signal(device->queue, device->fence, value);
    return bdx_check(device, result, "ID3D12CommandQueue::Signal", error);
}

static BtrcGpuFenceState bdx_fence_state(BtrcGpuFence* fence) {
    return (BtrcGpuFenceState)bdx_observe_fence(fence, false, 0, NULL);
}

static BtrcGpuFenceState bdx_fence_wait(BtrcGpuFence* fence, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    return (BtrcGpuFenceState)bdx_observe_fence(fence, true, timeoutNanoseconds, error);
}
