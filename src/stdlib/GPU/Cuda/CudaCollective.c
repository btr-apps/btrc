/* Multi-GPU collectives over NCCL for Library.GPU.Collective.
 *
 * NCCL is loaded at run time and its entry points are declared by hand in
 * CudaApi.h. It exists only for Linux, and it needs the CUDA backend of the
 * same build, so every other target compiles the small unavailable form at
 * the end of this file and links nothing else.
 *
 * NCCL enqueues its work on a stream the caller names. Each device's compute
 * stream is used, through the backend's external-work bracket, so a
 * collective is ordered against the device's batches like any other command
 * and its completion is an ordinary fence.
 *
 * Strict C11.
 */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "CudaCollective.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* BTRC_GPU_CUDA_COLLECTIVE_ENABLED lets the backend's tests build the real
 * form on a host that is not Linux, against a stand-in for NCCL. */
#if (defined(__linux__) && !defined(__ANDROID__)) || defined(BTRC_GPU_CUDA_COLLECTIVE_ENABLED)

#include "CudaBackend.h"

#include <dlfcn.h>
#include <pthread.h>
#include <time.h>

static pthread_once_t collectiveLoad = PTHREAD_ONCE_INIT;
static bool collectiveUsable;
static int collectiveVersion;
static BtrcNcclApi nccl;

static void collectiveLoadLibrary(void);
static void* collectiveOpen(void) { return dlopen("libnccl.so.2", RTLD_NOW | RTLD_LOCAL); }

static bool collectiveResolve(void* library, const char* name, size_t offset) {
    void* symbol = dlsym(library, name);
    if (symbol == NULL) { return false; }
    memcpy((char*)&nccl + offset, &symbol, sizeof symbol);
    return true;
}

static bool collectiveEnsureLibrary(void) {
    return pthread_once(&collectiveLoad, collectiveLoadLibrary) == 0 && collectiveUsable;
}

static int collectiveLibraryVersion(void) { return collectiveVersion; }

static uint64_t collectiveNow(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000000000u + (uint64_t)now.tv_nsec;
}

static ncclDataType_t collectiveType(int type) {
    if (type == BTRC_GPU_BLAS_FLOAT16) { return ncclFloat16; }
    if (type == BTRC_GPU_BLAS_BFLOAT16) { return ncclBfloat16; }
    return ncclFloat32;
}

static int collectiveAllReduce(CUdeviceptr address, size_t count, int type, ncclComm_t comm, CUstream stream) {
    void* data = (void*)(uintptr_t)address;
    return (int)nccl.ncclAllReduce(data, data, count, collectiveType(type), ncclSum, comm, stream);
}

static int collectiveBroadcast(CUdeviceptr address, size_t count, int type, int root, ncclComm_t comm, CUstream stream) {
    void* data = (void*)(uintptr_t)address;
    return (int)nccl.ncclBroadcast(data, data, count, collectiveType(type), root, comm, stream);
}

static int collectiveWait(BtrcGpuFence* fence, uint64_t timeout, BtrcGpuError* error) {
    return (int)btrc_gpu_cuda_driver()->fence_wait(fence, timeout, error);
}

static void collectiveRelease(BtrcGpuFence* fence) { btrc_gpu_cuda_driver()->fence_destroy(fence); }

#define collectiveMessage snprintf
#define collectiveIndex snprintf
#define collectiveError snprintf
#define collectiveSize snprintf
#define collectiveGetVersion nccl.ncclGetVersion
#define collectiveConnect nccl.ncclCommInitAll
#define collectiveDestroy nccl.ncclCommDestroy
#define collectiveErrorString nccl.ncclGetErrorString
#define collectiveGroupStart nccl.ncclGroupStart
#define collectiveGroupEnd nccl.ncclGroupEnd
#define collectiveIsDevice btrc_gpu_cuda_is_device
#define collectiveOwnsBuffer btrc_gpu_cuda_owns_buffer
#define collectiveOrdinal btrc_gpu_cuda_device_ordinal
#define collectiveBegin btrc_gpu_cuda_external_begin
#define collectiveEnd btrc_gpu_cuda_external_end
#include "CollectivePolicy.generated.h"
#undef collectiveIsDevice
#undef collectiveOwnsBuffer
#undef collectiveOrdinal
#undef collectiveBegin
#undef collectiveEnd
#undef collectiveMessage
#undef collectiveIndex
#undef collectiveError
#undef collectiveSize
#undef collectiveGetVersion
#undef collectiveConnect
#undef collectiveDestroy
#undef collectiveErrorString
#undef collectiveGroupStart
#undef collectiveGroupEnd

static const CollectiveSymbol collectiveSymbols[] = {
    {"ncclGetVersion", offsetof(BtrcNcclApi, ncclGetVersion)},
    {"ncclCommInitAll", offsetof(BtrcNcclApi, ncclCommInitAll)},
    {"ncclCommDestroy", offsetof(BtrcNcclApi, ncclCommDestroy)},
    {"ncclGetErrorString", offsetof(BtrcNcclApi, ncclGetErrorString)},
    {"ncclGroupStart", offsetof(BtrcNcclApi, ncclGroupStart)},
    {"ncclGroupEnd", offsetof(BtrcNcclApi, ncclGroupEnd)},
    {"ncclAllReduce", offsetof(BtrcNcclApi, ncclAllReduce)},
    {"ncclBroadcast", offsetof(BtrcNcclApi, ncclBroadcast)},
};

static void collectiveLoadLibrary(void) {
    collectiveUsable = collectiveLoadSymbols(collectiveSymbols, sizeof collectiveSymbols / sizeof collectiveSymbols[0],
                                              &collectiveVersion);
}

_Static_assert(COLLECTIVE_DONE == BTRC_CUDA_COLLECTIVE_DONE, "collective completion ABI");
_Static_assert(COLLECTIVE_TIMED_OUT == BTRC_CUDA_COLLECTIVE_TIMED_OUT, "collective timeout ABI");
_Static_assert(COLLECTIVE_FAILED == BTRC_CUDA_COLLECTIVE_FAILED, "collective failure ABI");

#else /* no NCCL on this target */

BtrcCudaCollective* btrcCudaCollectiveCreate(int deviceCount) {
    (void)deviceCount;
    return NULL;
}

void btrcCudaCollectiveClose(BtrcCudaCollective* collective) { (void)collective; }

bool btrcCudaCollectiveAddDevice(BtrcCudaCollective* collective, BtrcGpuDevice* device) {
    (void)collective;
    (void)device;
    return false;
}

bool btrcCudaCollectiveConnect(BtrcCudaCollective* collective) {
    (void)collective;
    return false;
}

int btrcCudaCollectiveDeviceCount(BtrcCudaCollective* collective) {
    (void)collective;
    return 0;
}

bool btrcCudaCollectiveSetBuffer(BtrcCudaCollective* collective, int index, BtrcGpuBuffer* buffer) {
    (void)collective;
    (void)index;
    (void)buffer;
    return false;
}

int btrcCudaCollectiveAllReduceSum(BtrcCudaCollective* collective, int type, long long elementCount, long long timeoutNanoseconds) {
    (void)collective;
    (void)type;
    (void)elementCount;
    (void)timeoutNanoseconds;
    return BTRC_CUDA_COLLECTIVE_FAILED;
}

int btrcCudaCollectiveBroadcast(BtrcCudaCollective* collective, int type, long long elementCount, int rootDevice, long long timeoutNanoseconds) {
    (void)collective;
    (void)type;
    (void)elementCount;
    (void)rootDevice;
    (void)timeoutNanoseconds;
    return BTRC_CUDA_COLLECTIVE_FAILED;
}

const char* btrcCudaCollectiveError(BtrcCudaCollective* collective) {
    (void)collective;
    return "";
}

#endif
