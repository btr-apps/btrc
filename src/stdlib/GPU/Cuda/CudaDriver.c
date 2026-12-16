/* The CUDA backend of the btrc GPU driver: `btrc_gpu_cuda_driver`.
 *
 * Compute only. The NVIDIA driver library is loaded at run time and every
 * entry point is declared by hand in CudaApi.h, so building this unit needs
 * no CUDA Toolkit and linking it adds no load-time dependency. On a machine
 * without the library `available()` is false and nothing else is reached.
 *
 * How the contract of btrc_gpu_driver.h is met:
 *
 *   Context.  A device uses the CUDA device's primary context, pushed around
 *             every call and popped before returning, so no thread owns a
 *             device (design decision 20). The primary context is also the
 *             one cuBLAS and NCCL use, which is why the backend does not
 *             create a context of its own.
 *   Streams.  Kernels, device-to-device copies and cuBLAS run in command
 *             order on the device's compute stream. Copies between pinned
 *             host memory and device memory run on a second, transfer stream
 *             and are ordered against the compute stream with events only
 *             where they touch memory that pending compute work uses, so an
 *             upload or a readback of other memory overlaps a running kernel.
 *   Batches.  A batch records commands and `batch_submit` replays them, so a
 *             batch can be discarded and no recording member touches the GPU.
 *   Fences.   A fence is an event recorded on the compute stream after the
 *             batch's last command and after its transfers. Waiting queries
 *             the event until a deadline on the monotonic clock.
 *   Memory.   DEVICE and SHARED bytes come from a pool that keeps every
 *             device allocation and hands freed blocks out again. SHARED,
 *             UPLOAD and READBACK bytes the host addresses are page-locked.
 *   Lifetime. Buffers and pipelines are reference counted. A submitted batch
 *             holds what it uses until its fence is known complete, so
 *             destroying an object that submitted work still uses is safe.
 *
 * Strict C11.
 */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "CudaBackend.h"
#include "../../../runtime/gpu/gpu_telemetry_bridge.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#include <windows.h>
#else
#include <dlfcn.h>
#include <pthread.h>
#include <time.h>
#endif

/* ------------------------------------------------------------------ */
/* Platform: a mutex, the monotonic clock, a sleep and a library loader */
/* ------------------------------------------------------------------ */

#if defined(_WIN32)

typedef SRWLOCK CudaMutex;
#define CUDA_MUTEX_INITIALIZER SRWLOCK_INIT

static void cudaMutexInit(CudaMutex* mutex) { InitializeSRWLock(mutex); }
static void cudaMutexDestroy(CudaMutex* mutex) { (void)mutex; }
static void cudaMutexLock(CudaMutex* mutex) { AcquireSRWLockExclusive(mutex); }
static void cudaMutexUnlock(CudaMutex* mutex) { ReleaseSRWLockExclusive(mutex); }

static uint64_t cudaNow(void) {
    LARGE_INTEGER frequency;
    LARGE_INTEGER counter;
    QueryPerformanceFrequency(&frequency);
    QueryPerformanceCounter(&counter);
    uint64_t ticks = (uint64_t)counter.QuadPart;
    uint64_t rate = (uint64_t)frequency.QuadPart;
    return (ticks / rate) * 1000000000u + ((ticks % rate) * 1000000000u) / rate;
}

static void cudaSleep(uint64_t nanoseconds) { Sleep((DWORD)((nanoseconds + 999999u) / 1000000u)); }

#define CUDA_WINDOWS true
static void* cudaOpenLibrary(const char* name) { return (void*)LoadLibraryA(name); }

static bool cudaResolve(void* library, const char* name, void* api, size_t offset) {
    FARPROC symbol = GetProcAddress((HMODULE)library, name);
    if (symbol == NULL) { return false; }
    memcpy((char*)api + offset, &symbol, sizeof symbol);
    return true;
}

#else

typedef pthread_mutex_t CudaMutex;
#define CUDA_MUTEX_INITIALIZER PTHREAD_MUTEX_INITIALIZER

static void cudaMutexInit(CudaMutex* mutex) { pthread_mutex_init(mutex, NULL); }
static void cudaMutexDestroy(CudaMutex* mutex) { pthread_mutex_destroy(mutex); }
static void cudaMutexLock(CudaMutex* mutex) { pthread_mutex_lock(mutex); }
static void cudaMutexUnlock(CudaMutex* mutex) { pthread_mutex_unlock(mutex); }

static uint64_t cudaNow(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000000000u + (uint64_t)now.tv_nsec;
}

static void cudaSleep(uint64_t nanoseconds) {
    struct timespec duration;
    duration.tv_sec = (time_t)(nanoseconds / 1000000000u);
    duration.tv_nsec = (long)(nanoseconds % 1000000000u);
    nanosleep(&duration, NULL);
}

#define CUDA_WINDOWS false
static void* cudaOpenLibrary(const char* name) { return dlopen(name, RTLD_NOW | RTLD_LOCAL); }

/* ISO C has no conversion from an object pointer to a function pointer, so
 * the address is copied into the function pointer's storage, as POSIX
 * recommends for dlsym. */
static bool cudaResolve(void* library, const char* name, void* api, size_t offset) {
    void* symbol = dlsym(library, name);
    if (symbol == NULL) { return false; }
    memcpy((char*)api + offset, &symbol, sizeof symbol);
    return true;
}

#endif

/* Only platform and ABI operations cross this boundary. The generated
 * policy owns the memory pool, replay, dependencies and fence lifetime. */
static void cudaFail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) {
    if (error == NULL) { return; }
    va_list arguments;
    va_start(arguments, format);
    error->status = status;
    vsnprintf(error->message, sizeof error->message, format, arguments);
    va_end(arguments);
}

static BtrcCudaApi cuda;
static BtrcCublasApi cublas;
static CudaMutex cudaGlobalMutex = CUDA_MUTEX_INITIALIZER;
static BtrcGpuDevice* cudaDevices;

static inline void cudaPop(void) {
    CUcontext previous = NULL;
    cuda.cuCtxPopCurrent(&previous);
}

static inline int cudaInitDriver(void) { return (int)cuda.cuInit(0u); }
static inline int cudaPinHost(void** bytes, size_t length) { return (int)cuda.cuMemHostAlloc(bytes, length, 0u); }
static inline int cudaNewStream(CUstream* stream) { return (int)cuda.cuStreamCreate(stream, CU_STREAM_NON_BLOCKING); }
static inline int cudaStreamWait(CUstream stream, CUevent event) { return (int)cuda.cuStreamWaitEvent(stream, event, 0u); }
static inline bool cudaCanTime(void) { return cuda.cuEventElapsedTime != NULL; }
static inline int cudaEventCreate(CUevent* event, bool timed) {
    return (int)cuda.cuEventCreate(event, timed ? CU_EVENT_DEFAULT : CU_EVENT_DISABLE_TIMING);
}

static int cudaLoadModule(CUmodule* module, const void* image, char* log, size_t length) {
    CUjit_option options[2] = {CU_JIT_ERROR_LOG_BUFFER, CU_JIT_ERROR_LOG_BUFFER_SIZE_BYTES};
    void* values[2] = {log, (void*)(uintptr_t)length};
    return (int)cuda.cuModuleLoadDataEx(module, image, 2u, options, values);
}

static BtrcGpuDevice** cudaLockDevices(void) {
    cudaMutexLock(&cudaGlobalMutex);
    return &cudaDevices;
}

static void cudaUnlockDevices(void) { cudaMutexUnlock(&cudaGlobalMutex); }

static cudaDataType cudaBlasType(uint32_t type) { return type == BTRC_GPU_BLAS_FLOAT16 ? CUDA_R_16F : CUDA_R_16BF; }

struct CudaState;
struct CudaLimits;
struct CudaLibraries;
struct CudaDimensions;
struct CudaDispatch;
struct CudaCopy;

static inline struct CudaState* cudaState(BtrcGpuDevice* device);
static inline struct CudaLimits* cudaLimits(BtrcGpuDevice* device);
static inline void cudaLock(BtrcGpuDevice* device);
static inline void cudaUnlock(BtrcGpuDevice* device);
static BtrcGpuDevice* cudaNewDevice(void);
static void cudaDeleteDevice(BtrcGpuDevice* device);
static const struct CudaLibraries* cudaDriverLibraries(void);
static bool cudaEnsureBlasLibrary(void);
static inline int cudaClearBlock(BtrcGpuDevice* device, CUdeviceptr address, size_t length);
static inline int cudaToDevice(BtrcGpuDevice* device, CUdeviceptr target, const void* source, size_t size);
static inline int cudaToHost(BtrcGpuDevice* device, void* target, CUdeviceptr source, size_t size);
static inline int cudaOnDevice(BtrcGpuDevice* device, CUdeviceptr target, CUdeviceptr source, size_t size);
static int cudaLaunch(BtrcGpuDevice* device, struct CudaDispatch* dispatch, void** parameters);
static int cudaSgemm(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const struct CudaDimensions* dims);
static int cudaSgemmBatched(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const struct CudaDimensions* dims);
static int cudaGemmEx(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const struct CudaDimensions* dims);
static int cudaGemmBatchedEx(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const struct CudaDimensions* dims);

/* Fixed signatures for variadic functions and dynamically loaded entry points. */
#define cudaFailName cudaFail
#define cudaFailIndex cudaFail
#define cudaFailBinding cudaFail
#define cudaFailGrid cudaFail
#define cudaFailTimeout cudaFail
#define cudaFailPair cudaFail
#define cudaFailShader cudaFail
#define cudaFailOrdinal cudaFail
#define cudaFailCapability cudaFail
#define cudaSpecPrefix snprintf
#define cudaFormatName snprintf
#define cudaFormatCode snprintf
#define cudaReportError btrcGpuTelemetryEmitError
#define cudaReportExecution btrcGpuTelemetryEmitExecution
#define cudaReportMemory btrcGpuTelemetryEmitMemory
#define cudaTracking btrcGpuTelemetryIsActive
#define cudaPush cuda.cuCtxPushCurrent
#define cudaGetDevice cuda.cuDeviceGet
#define cudaGetAttribute cuda.cuDeviceGetAttribute
#define cudaGetMemory cuda.cuDeviceTotalMem
#define cudaGetName cuda.cuDeviceGetName
#define cudaRetainContext cuda.cuDevicePrimaryCtxRetain
#define cudaReleaseContext cuda.cuDevicePrimaryCtxRelease
#define cudaSyncStream cuda.cuStreamSynchronize
#define cudaDestroyStream cuda.cuStreamDestroy
#define cudaCountDevices cuda.cuDeviceGetCount
#define cudaAlloc cuda.cuMemAlloc
#define cudaFree cuda.cuMemFree
#define cudaFreeHost cuda.cuMemFreeHost
#define cudaEventQuery cuda.cuEventQuery
#define cudaEventRecord cuda.cuEventRecord
#define cudaEventDestroy cuda.cuEventDestroy
#define cudaElapsed cuda.cuEventElapsedTime
#define cudaGetKernel cuda.cuModuleGetFunction
#define cudaUnload cuda.cuModuleUnload
#define cudaNewBlas cublas.cublasCreate
#define cudaBlasStream cublas.cublasSetStream
#define cudaDestroyBlas cublas.cublasDestroy
#include "CudaPolicy.generated.h"
#undef cudaFailName
#undef cudaFailIndex
#undef cudaFailBinding
#undef cudaFailGrid
#undef cudaFailTimeout
#undef cudaFailPair
#undef cudaFailShader
#undef cudaFailOrdinal
#undef cudaFailCapability
#undef cudaSpecPrefix
#undef cudaFormatName
#undef cudaFormatCode
#undef cudaReportError
#undef cudaReportExecution
#undef cudaReportMemory
#undef cudaTracking
#undef cudaPush
#undef cudaGetDevice
#undef cudaGetAttribute
#undef cudaGetMemory
#undef cudaGetName
#undef cudaRetainContext
#undef cudaReleaseContext
#undef cudaSyncStream
#undef cudaDestroyStream
#undef cudaCountDevices
#undef cudaAlloc
#undef cudaFree
#undef cudaFreeHost
#undef cudaEventQuery
#undef cudaEventRecord
#undef cudaEventDestroy
#undef cudaElapsed
#undef cudaGetKernel
#undef cudaUnload
#undef cudaNewBlas
#undef cudaBlasStream
#undef cudaDestroyBlas

_Static_assert((int)CUDA_ERROR_OUT_OF_MEMORY == (int)CUDA_POOL_OOM, "CUDA memory status ABI");
_Static_assert((int)CUDA_ERROR_NOT_READY == (int)CUDA_EVENT_BUSY, "CUDA query status ABI");

_Static_assert((int)CUDA_ERROR_TIMEOUT == (int)CUDA_EVENT_TIMEOUT, "CUDA timeout status ABI");
_Static_assert((int)CUDA_THREADS == (int)CU_DEVICE_ATTRIBUTE_MAX_THREADS_PER_BLOCK &&
               (int)CUDA_GRID_X == (int)CU_DEVICE_ATTRIBUTE_MAX_GRID_DIM_X &&
               (int)CUDA_GRID_Y == (int)CU_DEVICE_ATTRIBUTE_MAX_GRID_DIM_Y &&
               (int)CUDA_GRID_Z == (int)CU_DEVICE_ATTRIBUTE_MAX_GRID_DIM_Z &&
               (int)CUDA_MAJOR == (int)CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR &&
               (int)CUDA_MINOR == (int)CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR, "CUDA device attribute ABI");

struct BtrcGpuDevice {
    CudaMutex mutex;
    CudaLimits limits;
    CudaState state;
};

static inline CudaState* cudaState(BtrcGpuDevice* device) { return &device->state; }
static inline CudaLimits* cudaLimits(BtrcGpuDevice* device) { return &device->limits; }
static inline void cudaLock(BtrcGpuDevice* device) { cudaMutexLock(&device->mutex); }
static inline void cudaUnlock(BtrcGpuDevice* device) { cudaMutexUnlock(&device->mutex); }

static BtrcGpuDevice* cudaNewDevice(void) {
    BtrcGpuDevice* device = (BtrcGpuDevice*)calloc(1u, sizeof *device);
    if (device != NULL) { cudaMutexInit(&device->mutex); }
    return device;
}

static void cudaDeleteDevice(BtrcGpuDevice* device) {
    cudaMutexDestroy(&device->mutex);
    free(device);
}

static CudaLibraries cudaLibraries;

#define CUDA_SYMBOL(member, exported) {exported, offsetof(BtrcCudaApi, member)}
#define CUBLAS_SYMBOL(member, exported) {exported, offsetof(BtrcCublasApi, member)}

static const CudaSymbol cudaSymbols[] = {
    CUDA_SYMBOL(cuInit, "cuInit"),
    CUDA_SYMBOL(cuDeviceGetCount, "cuDeviceGetCount"),
    CUDA_SYMBOL(cuDeviceGet, "cuDeviceGet"),
    CUDA_SYMBOL(cuDeviceGetName, "cuDeviceGetName"),
    CUDA_SYMBOL(cuDeviceTotalMem, "cuDeviceTotalMem_v2"),
    CUDA_SYMBOL(cuDeviceGetAttribute, "cuDeviceGetAttribute"),
    CUDA_SYMBOL(cuDevicePrimaryCtxRetain, "cuDevicePrimaryCtxRetain"),
    CUDA_SYMBOL(cuDevicePrimaryCtxRelease, "cuDevicePrimaryCtxRelease_v2"),
    CUDA_SYMBOL(cuCtxPushCurrent, "cuCtxPushCurrent_v2"),
    CUDA_SYMBOL(cuCtxPopCurrent, "cuCtxPopCurrent_v2"),
    CUDA_SYMBOL(cuMemAlloc, "cuMemAlloc_v2"),
    CUDA_SYMBOL(cuMemFree, "cuMemFree_v2"),
    CUDA_SYMBOL(cuMemHostAlloc, "cuMemHostAlloc"),
    CUDA_SYMBOL(cuMemFreeHost, "cuMemFreeHost"),
    CUDA_SYMBOL(cuMemcpyHtoDAsync, "cuMemcpyHtoDAsync_v2"),
    CUDA_SYMBOL(cuMemcpyDtoHAsync, "cuMemcpyDtoHAsync_v2"),
    CUDA_SYMBOL(cuMemcpyDtoDAsync, "cuMemcpyDtoDAsync_v2"),
    CUDA_SYMBOL(cuMemsetD8Async, "cuMemsetD8Async"),
    CUDA_SYMBOL(cuStreamCreate, "cuStreamCreate"),
    CUDA_SYMBOL(cuStreamDestroy, "cuStreamDestroy_v2"),
    CUDA_SYMBOL(cuStreamSynchronize, "cuStreamSynchronize"),
    CUDA_SYMBOL(cuStreamWaitEvent, "cuStreamWaitEvent"),
    CUDA_SYMBOL(cuEventCreate, "cuEventCreate"),
    CUDA_SYMBOL(cuEventRecord, "cuEventRecord"),
    CUDA_SYMBOL(cuEventQuery, "cuEventQuery"),
    CUDA_SYMBOL(cuEventDestroy, "cuEventDestroy_v2"),
    CUDA_SYMBOL(cuModuleLoadDataEx, "cuModuleLoadDataEx"),
    CUDA_SYMBOL(cuModuleUnload, "cuModuleUnload"),
    CUDA_SYMBOL(cuModuleGetFunction, "cuModuleGetFunction"),
    CUDA_SYMBOL(cuLaunchKernel, "cuLaunchKernel"),
};

static const CudaSymbol cublasSymbols[] = {
    CUBLAS_SYMBOL(cublasCreate, "cublasCreate_v2"),
    CUBLAS_SYMBOL(cublasDestroy, "cublasDestroy_v2"),
    CUBLAS_SYMBOL(cublasSetStream, "cublasSetStream_v2"),
    CUBLAS_SYMBOL(cublasSgemm, "cublasSgemm_v2"),
    CUBLAS_SYMBOL(cublasSgemmStridedBatched, "cublasSgemmStridedBatched"),
    CUBLAS_SYMBOL(cublasGemmEx, "cublasGemmEx"),
    CUBLAS_SYMBOL(cublasGemmStridedBatchedEx, "cublasGemmStridedBatchedEx"),
};

static const CudaLibraries* cudaDriverLibraries(void) {
    cudaMutexLock(&cudaGlobalMutex);
    cudaLoadDriver(&cudaLibraries, CUDA_WINDOWS, &cuda, cudaSymbols, sizeof cudaSymbols / sizeof cudaSymbols[0],
                   &cuda.cuEventElapsedTime);
    cudaMutexUnlock(&cudaGlobalMutex);
    return &cudaLibraries;
}

static bool cudaEnsureBlasLibrary(void) {
    cudaMutexLock(&cudaGlobalMutex);
    bool usable = cudaLoadBlas(&cudaLibraries, CUDA_WINDOWS, &cublas, cublasSymbols,
                              sizeof cublasSymbols / sizeof cublasSymbols[0]);
    cudaMutexUnlock(&cudaGlobalMutex);
    return usable;
}

static bool cudaAvailable(void) { return cudaDriverLibraries()->driverUsable; }

static inline int cudaClearBlock(BtrcGpuDevice* device, CUdeviceptr address, size_t length) {
    return (int)cuda.cuMemsetD8Async(address, 0u, length, device->state.computeStream);
}

static inline int cudaToDevice(BtrcGpuDevice* device, CUdeviceptr target, const void* source, size_t size) {
    return (int)cuda.cuMemcpyHtoDAsync(target, source, size, device->state.transferStream);
}

static inline int cudaToHost(BtrcGpuDevice* device, void* target, CUdeviceptr source, size_t size) {
    return (int)cuda.cuMemcpyDtoHAsync(target, source, size, device->state.transferStream);
}

static inline int cudaOnDevice(BtrcGpuDevice* device, CUdeviceptr target, CUdeviceptr source, size_t size) {
    return (int)cuda.cuMemcpyDtoDAsync(target, source, size, device->state.computeStream);
}


static BtrcGpuBuffer* cudaBufferWrapHost(BtrcGpuDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes,
                                         BtrcGpuHostRelease release, void* context, BtrcGpuError* error) {
    (void)device;
    (void)descriptor;
    (void)bytes;
    (void)release;
    (void)context;
    return cudaRejectHostWrap(error);
}

static int cudaLaunch(BtrcGpuDevice* device, CudaDispatch* dispatch, void** parameters) {
    BtrcGpuPipeline* pipeline = dispatch->pipeline;
    const BtrcGpuShaderDescriptor* shader = pipeline->shader;
    return (int)cuda.cuLaunchKernel(pipeline->kernel, dispatch->grid[0], dispatch->grid[1], dispatch->grid[2],
                                   shader->workgroupSize[0], shader->workgroupSize[1], shader->workgroupSize[2],
                                   0u, device->state.computeStream, parameters, NULL);
}

static cublasOperation_t cudaTranspose(bool transpose) { return transpose ? CUBLAS_OP_T : CUBLAS_OP_N; }

static int cudaSgemm(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const CudaDimensions* dims) {
    return (int)cublas.cublasSgemm(blas, cudaTranspose(gemm->b.transpose), cudaTranspose(gemm->a.transpose),
        dims->columns, dims->rows, dims->inner, &gemm->alpha, (const float*)(uintptr_t)dims->addressB, dims->leadingB,
        (const float*)(uintptr_t)dims->addressA, dims->leadingA, &gemm->beta, (float*)(uintptr_t)dims->addressC, dims->leadingC);
}

static int cudaSgemmBatched(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const CudaDimensions* dims) {
    return (int)cublas.cublasSgemmStridedBatched(blas, cudaTranspose(gemm->b.transpose), cudaTranspose(gemm->a.transpose),
        dims->columns, dims->rows, dims->inner, &gemm->alpha, (const float*)(uintptr_t)dims->addressB, dims->leadingB, dims->strideB,
        (const float*)(uintptr_t)dims->addressA, dims->leadingA, dims->strideA, &gemm->beta, (float*)(uintptr_t)dims->addressC,
        dims->leadingC, dims->strideC, (int)gemm->batchCount);
}

static int cudaGemmEx(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const CudaDimensions* dims) {
    cudaDataType type = cudaBlasType(gemm->type);
    return (int)cublas.cublasGemmEx(blas, cudaTranspose(gemm->b.transpose), cudaTranspose(gemm->a.transpose),
        dims->columns, dims->rows, dims->inner, &gemm->alpha, (const void*)(uintptr_t)dims->addressB, type, dims->leadingB,
        (const void*)(uintptr_t)dims->addressA, type, dims->leadingA, &gemm->beta, (void*)(uintptr_t)dims->addressC,
        type, dims->leadingC, CUBLAS_COMPUTE_32F, CUBLAS_GEMM_DEFAULT);
}

static int cudaGemmBatchedEx(cublasHandle_t blas, const BtrcGpuBlasGemm* gemm, const CudaDimensions* dims) {
    cudaDataType type = cudaBlasType(gemm->type);
    return (int)cublas.cublasGemmStridedBatchedEx(blas, cudaTranspose(gemm->b.transpose), cudaTranspose(gemm->a.transpose),
        dims->columns, dims->rows, dims->inner, &gemm->alpha, (const void*)(uintptr_t)dims->addressB, type, dims->leadingB, dims->strideB,
        (const void*)(uintptr_t)dims->addressA, type, dims->leadingA, dims->strideA, &gemm->beta, (void*)(uintptr_t)dims->addressC,
        type, dims->leadingC, dims->strideC, (int)gemm->batchCount, CUBLAS_COMPUTE_32F, CUBLAS_GEMM_DEFAULT);
}

static BtrcGpuFenceState cudaFenceState(BtrcGpuFence* fence) { return (BtrcGpuFenceState)cudaFenceObserve(fence, NULL); }

static BtrcGpuFenceState cudaFenceWait(BtrcGpuFence* fence, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    return (BtrcGpuFenceState)cudaWaitForFence(fence, timeoutNanoseconds, error);
}

/* The table                                                           */
/* ------------------------------------------------------------------ */

static const BtrcGpuDriver cudaDriver = {
    .abi = BTRC_GPU_DRIVER_ABI,
    .backend = BTRC_GPU_BACKEND_CUDA,
    .name = "cuda",
    .available = cudaAvailable,
    .device_open = cudaDeviceOpen,
    .device_close = cudaDeviceClose,
    .device_info = cudaDeviceInfo,
    .device_wait_idle = cudaDeviceWaitIdle,
    .buffer_create = cudaBufferCreate,
    .buffer_wrap_host = cudaBufferWrapHost,
    .buffer_destroy = cudaBufferDestroy,
    .buffer_contents = cudaBufferContents,
    .buffer_did_modify = cudaBufferDidModify,
    .texture_create = cudaTextureCreate,
    .texture_destroy = cudaTextureDestroy,
    .sampler_create = cudaSamplerCreate,
    .sampler_destroy = cudaSamplerDestroy,
    .compute_pipeline_create = cudaComputePipelineCreate,
    .render_pipeline_create = cudaRenderPipelineCreate,
    .pipeline_destroy = cudaPipelineDestroy,
    .batch_begin = cudaBatchBegin,
    .batch_discard = cudaBatchDiscard,
    .batch_submit = cudaBatchSubmit,
    .batch_dispatch = cudaBatchDispatch,
    .batch_dispatch_indirect = cudaBatchDispatchIndirect,
    .batch_copy_buffer = cudaBatchCopyBuffer,
    .batch_copy_texture = cudaBatchCopyTexture,
    .batch_copy_buffer_to_texture = cudaBatchCopyBufferToTexture,
    .batch_copy_texture_to_buffer = cudaBatchCopyTextureToBuffer,
    .batch_generate_mipmaps = cudaBatchGenerateMipmaps,
    .batch_render_begin = cudaBatchRenderBegin,
    .batch_render_end = cudaBatchRenderEnd,
    .batch_set_viewport = cudaBatchSetViewport,
    .batch_set_scissor = cudaBatchSetScissor,
    .batch_set_stencil_reference = cudaBatchSetStencilReference,
    .batch_set_vertex_buffer = cudaBatchSetVertexBuffer,
    .batch_set_index_buffer = cudaBatchSetIndexBuffer,
    .batch_draw = cudaBatchDraw,
    .batch_draw_indexed = cudaBatchDrawIndexed,
    .batch_draw_indirect = cudaBatchDrawIndirect,
    .batch_present = cudaBatchPresent,
    .fence_state = cudaFenceState,
    .fence_wait = cudaFenceWait,
    .fence_destroy = cudaFenceDestroy,
    .surface_create = cudaSurfaceCreate,
    .surface_configure = cudaSurfaceConfigure,
    .surface_acquire = cudaSurfaceAcquire,
    .surface_discard = cudaSurfaceDiscard,
    .surface_destroy = cudaSurfaceDestroy,
    .blas_gemm = cudaBlasGemm,
    .fused_pipeline_create = cudaFusedPipelineCreate,
    .surface_capabilities = NULL,
    .fence_gpu_time = NULL,
    /* Compute only: no images to import. */
    .texture_import_dmabuf = NULL,
    .batch_present_damaged = NULL,
    .texture_create_shared = NULL,
    .batch_texture_share = NULL,
    .batch_set_blend_constants = NULL,
    .batch_set_stencil_reference_separate = NULL,
    .occlusion_pool_create = NULL,
    .occlusion_pool_destroy = NULL,
    .occlusion_pool_reset = NULL,
    .batch_occlusion_reset = NULL,
    .batch_occlusion_begin = NULL,
    .batch_occlusion_end = NULL,
    .occlusion_pool_read = NULL,
    .buffer_set_readback_limit = cudaBufferSetReadbackLimit,
    .batch_note_readback_range = cudaBatchNoteReadbackRange,
};

const BtrcGpuDriver* btrc_gpu_cuda_driver(void) { return &cudaDriver; }

/* ------------------------------------------------------------------ */
/* What the backend's other units and its tests use (CudaBackend.h)    */
/* ------------------------------------------------------------------ */

bool btrc_gpu_cuda_is_device(const BtrcGpuDevice* device) { return cudaIsDevice(device); }

bool btrc_gpu_cuda_owns_buffer(BtrcGpuDevice* device, const BtrcGpuBuffer* buffer) { return cudaOwnsBuffer(device, buffer); }

int btrc_gpu_cuda_device_ordinal(BtrcGpuDevice* device) { return device->state.ordinal; }

void btrc_gpu_cuda_device_statistics(BtrcGpuDevice* device, BtrcGpuCudaStatistics* statistics) {
    cudaDeviceStatistics(device, statistics);
}

bool btrc_gpu_cuda_external_begin(BtrcGpuDevice* device, BtrcGpuBuffer* buffer, CUstream* stream, CUdeviceptr* address,
                                  uint64_t* byteCount, BtrcGpuError* error) {
    return cudaExternalBegin(device, buffer, stream, address, byteCount, error);
}

BtrcGpuFence* btrc_gpu_cuda_external_end(BtrcGpuDevice* device, BtrcGpuBuffer* buffer, bool wrote, uint64_t byteCount,
                                        BtrcGpuError* error) {
    return cudaExternalEnd(device, buffer, wrote, byteCount, error);
}
