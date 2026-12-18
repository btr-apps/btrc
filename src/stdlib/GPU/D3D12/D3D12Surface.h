/* btrc-native-justification: abi — creates DXGI flip-model swapchains over Win32, CoreWindow and composition targets. */
/* Surfaces of the Direct3D 12 backend: flip-model DXGI swapchains.
 *
 * Private to D3D12Driver.c, which includes it after D3D12Batch.h. Two
 * sources make a surface:
 *
 *   WIN32        `second` is the HWND; the swapchain comes from
 *                CreateSwapChainForHwnd.
 *   COMPOSITION  `first` is a BtrcGpuCompositionTarget; the swapchain comes
 *                from CreateSwapChainForComposition and is handed to the
 *                target's `attach` whenever it is made or resized, and NULL
 *                when the surface goes. `second`, when set, is the HWND that
 *                hosts the visual: it names the display for HDR and lets a
 *                Vulkan device present to the same window (section 5.7 of
 *                docs/design/gpu-native.md). This backend always takes the
 *                composition path.
 *
 * Every swapchain is FLIP_DISCARD with three buffers and a frame-latency
 * waitable object. `surface_acquire` polls that object, never waiting on it:
 * a swapchain at its frame-latency limit answers BTRC_GPU_SURFACE_RETRY, and
 * the caller tries again on a later turn. An acquire that succeeds takes the
 * buffer GetCurrentBackBufferIndex names; an acquired frame that is
 * discarded stays acquired, so the next acquire returns it without polling
 * again. The batch that presents a frame calls Present on the queue right
 * after its command list: VSYNC with sync interval 1, MAILBOX with interval
 * 0 (DWM shows the newest frame at each refresh), IMMEDIATE with interval 0
 * and ALLOW_TEARING where the system supports tearing. Composition
 * swapchains ask for tearing too; when the system refuses the flag on one,
 * it is made without it and IMMEDIATE presents as MAILBOX does, still
 * without waiting for the display.
 *
 * Color spaces map to DXGI's: DEFAULT and SRGB to G22_NONE_P709 on an 8-bit
 * buffer, EXTENDED_LINEAR_FLOAT16 (and DEFAULT with extendedRange) to
 * G10_NONE_P709 on RGBA16F, REC2020 to G22_NONE_P2020 on RGB10A2. DXGI names
 * no Display P3 space, so DISPLAY_P3 is refused.
 */

static bool bdx_valid_target(const void* pointer) {
    const BtrcGpuCompositionTarget* target = pointer;
    return target != NULL && target->attach != NULL;
}

static bool bdx_tearable(BtrcGpuDevice* device) { return device->tearing; }

static UINT bdx_swap_flags(const BtrcGpuSurface* surface) {
    return DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT | (surface->tearing ? DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING : 0u);
}

/* Creates the swapchain the surface's source asks for. */
static bool bdx_surface_make(BtrcGpuSurface* surface, uint32_t format, BtrcGpuError* error) {
    BtrcGpuDevice* device = surface->device;
    DXGI_SWAP_CHAIN_DESC1 desc;
    memset(&desc, 0, sizeof desc);
    desc.Width = surface->width;
    desc.Height = surface->height;
    desc.Format = format;
    desc.Stereo = FALSE;
    desc.SampleDesc.Count = 1;
    desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.BufferCount = BDX_SWAPCHAIN_BUFFERS;
    desc.Scaling = DXGI_SCALING_STRETCH;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
    desc.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
    desc.Flags = bdx_swap_flags(surface);
    IDXGISwapChain1* created = NULL;
    HRESULT result;
    const char* what;
    if (surface->window != NULL) {
        what = "IDXGIFactory2::CreateSwapChainForHwnd";
        result = IDXGIFactory4_CreateSwapChainForHwnd(device->factory, (IUnknown*)(void*)device->queue, surface->window, &desc, NULL, NULL, &created);
    } else {
        what = "IDXGIFactory2::CreateSwapChainForComposition";
        result = IDXGIFactory4_CreateSwapChainForComposition(device->factory, (IUnknown*)(void*)device->queue, &desc, NULL, &created);
        if (FAILED(result) && surface->tearing) {
            /* No tearing for this composition swapchain: IMMEDIATE presents
             * as MAILBOX. The flag stays off for every ResizeBuffers. */
            surface->tearing = false;
            desc.Flags = bdx_swap_flags(surface);
            result = IDXGIFactory4_CreateSwapChainForComposition(device->factory, (IUnknown*)(void*)device->queue, &desc, NULL, &created);
        }
    }
    if (!bdx_check(device, result, what, error)) { return false; }
    result = IDXGISwapChain1_QueryInterface(created, &bdx_IID_IDXGISwapChain3, (void**)&surface->swapChain);
    IDXGISwapChain1_Release(created);
    if (!bdx_check(device, result, "IDXGISwapChain1::QueryInterface (IDXGISwapChain3)", error)) {
        surface->swapChain = NULL;
        return false;
    }
    /* Alt+Enter would switch a window to exclusive fullscreen behind the
     * application's back. */
    if (surface->window != NULL) { IDXGIFactory4_MakeWindowAssociation(device->factory, surface->window, DXGI_MWA_NO_ALT_ENTER); }
    IDXGISwapChain3_SetMaximumFrameLatency(surface->swapChain, 2);
    surface->waitable = IDXGISwapChain3_GetFrameLatencyWaitableObject(surface->swapChain);
    return true;
}

static bool bdx_surface_resize(BtrcGpuSurface* surface, uint32_t format, BtrcGpuError* error) {
    HRESULT result = IDXGISwapChain3_ResizeBuffers(surface->swapChain, BDX_SWAPCHAIN_BUFFERS,
        surface->width, surface->height, format, bdx_swap_flags(surface));
    return bdx_check(surface->device, result, "IDXGISwapChain::ResizeBuffers", error);
}

static bool bdx_surface_buffer(BtrcGpuTexture* texture, uint32_t index, BtrcGpuError* error) {
    HRESULT result = IDXGISwapChain3_GetBuffer(texture->surface->swapChain, index, &bdx_IID_ID3D12Resource, (void**)&texture->resource);
    return bdx_check(texture->device, result, "IDXGISwapChain::GetBuffer", error);
}

static void bdx_surface_attach(BtrcGpuSurface* surface, bool attach) {
    const BtrcGpuCompositionTarget* target = surface->target;
    target->attach(target->context, attach ? surface->swapChain : NULL,
        attach ? surface->width : 0u, attach ? surface->height : 0u);
}

static DXGI_COLOR_SPACE_TYPE bdx_color_space(uint32_t format) {
    if (format == BTRC_GPU_FORMAT_RGBA16_FLOAT) { return DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709; }
    if (format == BTRC_GPU_FORMAT_RGB10A2_UNORM) { return DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P2020; }
    return DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709;
}

static bool bdx_surface_supports(BtrcGpuSurface* surface, uint32_t format) {
    UINT support = 0;
    return SUCCEEDED(IDXGISwapChain3_CheckColorSpaceSupport(surface->swapChain, bdx_color_space(format), &support))
        && (support & DXGI_SWAP_CHAIN_COLOR_SPACE_SUPPORT_FLAG_PRESENT) != 0;
}

static bool bdx_surface_set_space(BtrcGpuSurface* surface, uint32_t format, BtrcGpuError* error) {
    return bdx_check(surface->device, IDXGISwapChain3_SetColorSpace1(surface->swapChain, bdx_color_space(format)), "IDXGISwapChain3::SetColorSpace1", error);
}

static uint32_t bdx_surface_poll(BtrcGpuSurface* surface, BtrcGpuError* error) {
    DWORD waited = surface->waitable != NULL ? WaitForSingleObjectEx(surface->waitable, 0u, FALSE) : WAIT_OBJECT_0;
    if (waited == WAIT_OBJECT_0) { return BTRC_GPU_OK; }
    if (waited == WAIT_TIMEOUT) { return BTRC_GPU_SURFACE_RETRY; }
    driver_error1(error, BTRC_GPU_INTERNAL, "Direct3D 12: waiting for the frame-latency object failed (error %lu)", driver_number((unsigned long)GetLastError()));
    return BTRC_GPU_INTERNAL;
}

static uint32_t bdx_present(BtrcGpuSurface* surface, uint32_t interval, bool tearing,
    const BtrcGpuDamageRect* rects, uint32_t count) {
    HRESULT result;
    if (count > 0u) {
        RECT dirty[BTRC_GPU_MAX_DAMAGE_RECTS];
        for (uint32_t index = 0; index < count; index++) {
            const BtrcGpuDamageRect* rect = &rects[index];
            dirty[index] = (RECT){(LONG)rect->x, (LONG)rect->y, (LONG)(rect->x + rect->width), (LONG)(rect->y + rect->height)};
        }
        DXGI_PRESENT_PARAMETERS params = {.DirtyRectsCount = count, .pDirtyRects = dirty};
        result = IDXGISwapChain3_Present1(surface->swapChain, interval, 0u, &params);
        if (result == DXGI_ERROR_INVALID_CALL) { return BTRC_GPU_UNSUPPORTED; }
    } else {
        result = IDXGISwapChain3_Present(surface->swapChain, interval, tearing ? DXGI_PRESENT_ALLOW_TEARING : 0u);
    }
    if (SUCCEEDED(result)) { return BTRC_GPU_OK; }
    if (bdx_hresult((uint32_t)result).status == BTRC_GPU_DEVICE_LOST) {
        bdx_mark_lost(surface->device);
        return BTRC_GPU_DEVICE_LOST;
    }
    return BTRC_GPU_SURFACE_OUTDATED;
}

/* The output the surface shows on: the swapchain's, else the one holding
 * most of the window. NULL when neither is known. */
static IDXGIOutput* bdx_surface_output(BtrcGpuSurface* surface) {
    IDXGIOutput* output = NULL;
    if (surface->swapChain != NULL && SUCCEEDED(IDXGISwapChain3_GetContainingOutput(surface->swapChain, &output)) && output != NULL) { return output; }
    if (surface->host == NULL || bdx.MonitorFromWindow == NULL) { return NULL; }
    HMONITOR monitor = bdx.MonitorFromWindow(surface->host, MONITOR_DEFAULTTONEAREST);
    for (UINT index = 0;; index++) {
        if (IDXGIAdapter1_EnumOutputs(surface->device->adapter, index, &output) != S_OK || output == NULL) { return NULL; }
        DXGI_OUTPUT_DESC desc;
        if (SUCCEEDED(IDXGIOutput_GetDesc(output, &desc)) && desc.Monitor == monitor) { return output; }
        IDXGIOutput_Release(output);
    }
}

static bool bdx_surface_hdr(BtrcGpuSurface* surface) {
    IDXGIOutput* output = bdx_surface_output(surface);
    if (output == NULL) { return false; }
    IDXGIOutput6* output6 = NULL;
    bool hdr = false;
    if (SUCCEEDED(IDXGIOutput_QueryInterface(output, &bdx_IID_IDXGIOutput6, (void**)&output6)) && output6 != NULL) {
        DXGI_OUTPUT_DESC1 desc;
        if (SUCCEEDED(IDXGIOutput6_GetDesc1(output6, &desc))) { hdr = desc.ColorSpace == DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020; }
        IDXGIOutput6_Release(output6);
    }
    IDXGIOutput_Release(output);
    return hdr;
}
