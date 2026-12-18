/* btrc-native-justification: abi — the NVIDIA driver API is reached only
 * through the GPU driver library (libcuda.so.1, nvcuda.dll), whose header is
 * not redistributable, so its types and entry points are restated here.
 *
 * Hand-written declarations of the NVIDIA driver entry points the CUDA
 * backend loads at run time. Everything here restates an interface the driver
 * library exports: the same type widths, enumerator values and parameter
 * lists, so a call through one of these pointers is the call NVIDIA's header
 * would have compiled. The names keep NVIDIA's spelling because that spelling
 * is the contract. No vendor runtime library (cuBLAS, NCCL) is declared:
 * matrix products and collectives are first-party btrc.
 *
 * Only what CudaDriver.c calls is declared. Strict C11.
 */
#ifndef BTRC_GPU_CUDA_API_H
#define BTRC_GPU_CUDA_API_H

#include <stddef.h>
#include <stdint.h>

/* cuda.h: `#define CUDAAPI __stdcall` under _WIN32. The keyword has no effect
 * on a 64-bit target, the only kind CUDA supports, and some compilers warn
 * that they ignore it there, so it is spelled only where it matters. */
#if defined(_WIN32) && !defined(_WIN64)
#define BTRC_CUDA_CALL __stdcall
#else
#define BTRC_CUDA_CALL
#endif

/* ------------------------------------------------------------------ */
/* cuda.h: the driver API                                              */
/* ------------------------------------------------------------------ */

typedef int CUdevice;
typedef struct CUctx_st* CUcontext;
typedef struct CUmod_st* CUmodule;
typedef struct CUfunc_st* CUfunction;
typedef struct CUstream_st* CUstream;
typedef struct CUevent_st* CUevent;
/* cuda.h: `unsigned long long` on every 64-bit target. */
typedef unsigned long long CUdeviceptr;

/* cuda.h: `enum cudaError_enum`. */
typedef enum CUresult {
    CUDA_SUCCESS = 0,
    CUDA_ERROR_INVALID_VALUE = 1,
    CUDA_ERROR_OUT_OF_MEMORY = 2,
    CUDA_ERROR_NOT_INITIALIZED = 3,
    CUDA_ERROR_DEINITIALIZED = 4,
    CUDA_ERROR_PROFILER_DISABLED = 5,
    CUDA_ERROR_PROFILER_NOT_INITIALIZED = 6,
    CUDA_ERROR_PROFILER_ALREADY_STARTED = 7,
    CUDA_ERROR_PROFILER_ALREADY_STOPPED = 8,
    CUDA_ERROR_STUB_LIBRARY = 34,
    CUDA_ERROR_DEVICE_UNAVAILABLE = 46,
    CUDA_ERROR_NO_DEVICE = 100,
    CUDA_ERROR_INVALID_DEVICE = 101,
    CUDA_ERROR_DEVICE_NOT_LICENSED = 102,
    CUDA_ERROR_INVALID_IMAGE = 200,
    CUDA_ERROR_INVALID_CONTEXT = 201,
    CUDA_ERROR_CONTEXT_ALREADY_CURRENT = 202,
    CUDA_ERROR_MAP_FAILED = 205,
    CUDA_ERROR_UNMAP_FAILED = 206,
    CUDA_ERROR_ARRAY_IS_MAPPED = 207,
    CUDA_ERROR_ALREADY_MAPPED = 208,
    CUDA_ERROR_NO_BINARY_FOR_GPU = 209,
    CUDA_ERROR_ALREADY_ACQUIRED = 210,
    CUDA_ERROR_NOT_MAPPED = 211,
    CUDA_ERROR_NOT_MAPPED_AS_ARRAY = 212,
    CUDA_ERROR_NOT_MAPPED_AS_POINTER = 213,
    CUDA_ERROR_ECC_UNCORRECTABLE = 214,
    CUDA_ERROR_UNSUPPORTED_LIMIT = 215,
    CUDA_ERROR_CONTEXT_ALREADY_IN_USE = 216,
    CUDA_ERROR_PEER_ACCESS_UNSUPPORTED = 217,
    CUDA_ERROR_INVALID_PTX = 218,
    CUDA_ERROR_INVALID_GRAPHICS_CONTEXT = 219,
    CUDA_ERROR_NVLINK_UNCORRECTABLE = 220,
    CUDA_ERROR_JIT_COMPILER_NOT_FOUND = 221,
    CUDA_ERROR_UNSUPPORTED_PTX_VERSION = 222,
    CUDA_ERROR_JIT_COMPILATION_DISABLED = 223,
    CUDA_ERROR_UNSUPPORTED_EXEC_AFFINITY = 224,
    CUDA_ERROR_UNSUPPORTED_DEVSIDE_SYNC = 225,
    CUDA_ERROR_INVALID_SOURCE = 300,
    CUDA_ERROR_FILE_NOT_FOUND = 301,
    CUDA_ERROR_SHARED_OBJECT_SYMBOL_NOT_FOUND = 302,
    CUDA_ERROR_SHARED_OBJECT_INIT_FAILED = 303,
    CUDA_ERROR_OPERATING_SYSTEM = 304,
    CUDA_ERROR_INVALID_HANDLE = 400,
    CUDA_ERROR_ILLEGAL_STATE = 401,
    CUDA_ERROR_LOSSY_QUERY = 402,
    CUDA_ERROR_NOT_FOUND = 500,
    CUDA_ERROR_NOT_READY = 600,
    CUDA_ERROR_ILLEGAL_ADDRESS = 700,
    CUDA_ERROR_LAUNCH_OUT_OF_RESOURCES = 701,
    CUDA_ERROR_LAUNCH_TIMEOUT = 702,
    CUDA_ERROR_LAUNCH_INCOMPATIBLE_TEXTURING = 703,
    CUDA_ERROR_PEER_ACCESS_ALREADY_ENABLED = 704,
    CUDA_ERROR_PEER_ACCESS_NOT_ENABLED = 705,
    CUDA_ERROR_PRIMARY_CONTEXT_ACTIVE = 708,
    CUDA_ERROR_CONTEXT_IS_DESTROYED = 709,
    CUDA_ERROR_ASSERT = 710,
    CUDA_ERROR_TOO_MANY_PEERS = 711,
    CUDA_ERROR_HOST_MEMORY_ALREADY_REGISTERED = 712,
    CUDA_ERROR_HOST_MEMORY_NOT_REGISTERED = 713,
    CUDA_ERROR_HARDWARE_STACK_ERROR = 714,
    CUDA_ERROR_ILLEGAL_INSTRUCTION = 715,
    CUDA_ERROR_MISALIGNED_ADDRESS = 716,
    CUDA_ERROR_INVALID_ADDRESS_SPACE = 717,
    CUDA_ERROR_INVALID_PC = 718,
    CUDA_ERROR_LAUNCH_FAILED = 719,
    CUDA_ERROR_COOPERATIVE_LAUNCH_TOO_LARGE = 720,
    CUDA_ERROR_NOT_PERMITTED = 800,
    CUDA_ERROR_NOT_SUPPORTED = 801,
    CUDA_ERROR_SYSTEM_NOT_READY = 802,
    CUDA_ERROR_SYSTEM_DRIVER_MISMATCH = 803,
    CUDA_ERROR_COMPAT_NOT_SUPPORTED_ON_DEVICE = 804,
    CUDA_ERROR_MPS_CONNECTION_FAILED = 805,
    CUDA_ERROR_MPS_RPC_FAILURE = 806,
    CUDA_ERROR_MPS_SERVER_NOT_READY = 807,
    CUDA_ERROR_MPS_MAX_CLIENTS_REACHED = 808,
    CUDA_ERROR_MPS_MAX_CONNECTIONS_REACHED = 809,
    CUDA_ERROR_MPS_CLIENT_TERMINATED = 810,
    CUDA_ERROR_CDP_NOT_SUPPORTED = 811,
    CUDA_ERROR_CDP_VERSION_MISMATCH = 812,
    CUDA_ERROR_STREAM_CAPTURE_UNSUPPORTED = 900,
    CUDA_ERROR_STREAM_CAPTURE_INVALIDATED = 901,
    CUDA_ERROR_STREAM_CAPTURE_MERGE = 902,
    CUDA_ERROR_STREAM_CAPTURE_UNMATCHED = 903,
    CUDA_ERROR_STREAM_CAPTURE_UNJOINED = 904,
    CUDA_ERROR_STREAM_CAPTURE_ISOLATION = 905,
    CUDA_ERROR_STREAM_CAPTURE_IMPLICIT = 906,
    CUDA_ERROR_CAPTURED_EVENT = 907,
    CUDA_ERROR_STREAM_CAPTURE_WRONG_THREAD = 908,
    CUDA_ERROR_TIMEOUT = 909,
    CUDA_ERROR_GRAPH_EXEC_UPDATE_FAILURE = 910,
    CUDA_ERROR_EXTERNAL_DEVICE = 911,
    CUDA_ERROR_INVALID_CLUSTER_SIZE = 912,
    CUDA_ERROR_FUNCTION_NOT_LOADED = 913,
    CUDA_ERROR_INVALID_RESOURCE_TYPE = 914,
    CUDA_ERROR_INVALID_RESOURCE_CONFIGURATION = 915,
    CUDA_ERROR_UNKNOWN = 999
} CUresult;

/* cuda.h: `enum CUdevice_attribute_enum`, the members read here. */
typedef enum CUdevice_attribute {
    CU_DEVICE_ATTRIBUTE_MAX_THREADS_PER_BLOCK = 1,
    CU_DEVICE_ATTRIBUTE_MAX_BLOCK_DIM_X = 2,
    CU_DEVICE_ATTRIBUTE_MAX_BLOCK_DIM_Y = 3,
    CU_DEVICE_ATTRIBUTE_MAX_BLOCK_DIM_Z = 4,
    CU_DEVICE_ATTRIBUTE_MAX_GRID_DIM_X = 5,
    CU_DEVICE_ATTRIBUTE_MAX_GRID_DIM_Y = 6,
    CU_DEVICE_ATTRIBUTE_MAX_GRID_DIM_Z = 7,
    CU_DEVICE_ATTRIBUTE_MAX_SHARED_MEMORY_PER_BLOCK = 8,
    CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR = 75,
    CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR = 76
} CUdevice_attribute;

/* cuda.h: `enum CUjit_option_enum`, the members passed to cuModuleLoadDataEx. */
typedef enum CUjit_option {
    CU_JIT_MAX_REGISTERS = 0,
    CU_JIT_THREADS_PER_BLOCK = 1,
    CU_JIT_WALL_TIME = 2,
    CU_JIT_INFO_LOG_BUFFER = 3,
    CU_JIT_INFO_LOG_BUFFER_SIZE_BYTES = 4,
    CU_JIT_ERROR_LOG_BUFFER = 5,
    CU_JIT_ERROR_LOG_BUFFER_SIZE_BYTES = 6,
    CU_JIT_OPTIMIZATION_LEVEL = 7
} CUjit_option;

/* cuda.h: flags of cuStreamCreate, cuEventCreate and cuMemHostAlloc. */
#define CU_STREAM_DEFAULT 0x0u
#define CU_STREAM_NON_BLOCKING 0x1u
#define CU_EVENT_DEFAULT 0x0u
#define CU_EVENT_BLOCKING_SYNC 0x1u
#define CU_EVENT_DISABLE_TIMING 0x2u
#define CU_MEMHOSTALLOC_PORTABLE 0x01u

/* One member per entry point, typed as cuda.h prototypes it and named for
 * the function. `symbol` in the loader table is the name the library
 * exports, which carries the `_v2` suffix where cuda.h maps the plain name
 * onto it with a macro. */
typedef struct BtrcCudaApi {
    CUresult (BTRC_CUDA_CALL* cuInit)(unsigned int Flags);
    CUresult (BTRC_CUDA_CALL* cuDeviceGetCount)(int* count);
    CUresult (BTRC_CUDA_CALL* cuDeviceGet)(CUdevice* device, int ordinal);
    CUresult (BTRC_CUDA_CALL* cuDeviceGetName)(char* name, int len, CUdevice dev);
    CUresult (BTRC_CUDA_CALL* cuDeviceTotalMem)(size_t* bytes, CUdevice dev);                 /* cuDeviceTotalMem_v2 */
    CUresult (BTRC_CUDA_CALL* cuDeviceGetAttribute)(int* pi, CUdevice_attribute attrib, CUdevice dev);
    CUresult (BTRC_CUDA_CALL* cuDevicePrimaryCtxRetain)(CUcontext* pctx, CUdevice dev);
    CUresult (BTRC_CUDA_CALL* cuDevicePrimaryCtxRelease)(CUdevice dev);                       /* cuDevicePrimaryCtxRelease_v2 */
    CUresult (BTRC_CUDA_CALL* cuCtxPushCurrent)(CUcontext ctx);                               /* cuCtxPushCurrent_v2 */
    CUresult (BTRC_CUDA_CALL* cuCtxPopCurrent)(CUcontext* pctx);                              /* cuCtxPopCurrent_v2 */
    CUresult (BTRC_CUDA_CALL* cuMemAlloc)(CUdeviceptr* dptr, size_t bytesize);                /* cuMemAlloc_v2 */
    CUresult (BTRC_CUDA_CALL* cuMemFree)(CUdeviceptr dptr);                                   /* cuMemFree_v2 */
    CUresult (BTRC_CUDA_CALL* cuMemHostAlloc)(void** pp, size_t bytesize, unsigned int Flags);
    CUresult (BTRC_CUDA_CALL* cuMemFreeHost)(void* p);
    CUresult (BTRC_CUDA_CALL* cuMemcpyHtoDAsync)(CUdeviceptr dstDevice, const void* srcHost, size_t ByteCount, CUstream hStream);  /* _v2 */
    CUresult (BTRC_CUDA_CALL* cuMemcpyDtoHAsync)(void* dstHost, CUdeviceptr srcDevice, size_t ByteCount, CUstream hStream);       /* _v2 */
    CUresult (BTRC_CUDA_CALL* cuMemcpyDtoDAsync)(CUdeviceptr dstDevice, CUdeviceptr srcDevice, size_t ByteCount, CUstream hStream); /* _v2 */
    CUresult (BTRC_CUDA_CALL* cuMemsetD8Async)(CUdeviceptr dstDevice, unsigned char uc, size_t N, CUstream hStream);
    CUresult (BTRC_CUDA_CALL* cuStreamCreate)(CUstream* phStream, unsigned int Flags);
    CUresult (BTRC_CUDA_CALL* cuStreamDestroy)(CUstream hStream);                             /* cuStreamDestroy_v2 */
    CUresult (BTRC_CUDA_CALL* cuStreamSynchronize)(CUstream hStream);
    CUresult (BTRC_CUDA_CALL* cuStreamWaitEvent)(CUstream hStream, CUevent hEvent, unsigned int Flags);
    CUresult (BTRC_CUDA_CALL* cuEventCreate)(CUevent* phEvent, unsigned int Flags);
    CUresult (BTRC_CUDA_CALL* cuEventRecord)(CUevent hEvent, CUstream hStream);
    CUresult (BTRC_CUDA_CALL* cuEventQuery)(CUevent hEvent);
    CUresult (BTRC_CUDA_CALL* cuEventElapsedTime)(float* pMilliseconds, CUevent hStart, CUevent hEnd);
    CUresult (BTRC_CUDA_CALL* cuEventDestroy)(CUevent hEvent);                                /* cuEventDestroy_v2 */
    CUresult (BTRC_CUDA_CALL* cuModuleLoadDataEx)(CUmodule* module, const void* image, unsigned int numOptions, CUjit_option* options, void** optionValues);
    CUresult (BTRC_CUDA_CALL* cuModuleUnload)(CUmodule hmod);
    CUresult (BTRC_CUDA_CALL* cuModuleGetFunction)(CUfunction* hfunc, CUmodule hmod, const char* name);
    CUresult (BTRC_CUDA_CALL* cuLaunchKernel)(CUfunction f, unsigned int gridDimX, unsigned int gridDimY, unsigned int gridDimZ,
                                              unsigned int blockDimX, unsigned int blockDimY, unsigned int blockDimZ,
                                              unsigned int sharedMemBytes, CUstream hStream, void** kernelParams, void** extra);
} BtrcCudaApi;

#endif /* BTRC_GPU_CUDA_API_H */
