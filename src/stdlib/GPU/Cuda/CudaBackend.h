/* btrc-native-justification: abi — the CUDA backend's native tests reach
 * backend objects behind driver handles, which only C can name.
 *
 * What the CUDA backend shares with its native tests.
 *
 * CudaDriver.c defines these; the backend's native tests call them. They
 * are not part of the driver ABI: nothing outside src/stdlib/GPU/Cuda and
 * tests/native/gpu/cuda may include this header.
 *
 * Every function takes backend objects, the ones the `BtrcGpuDriver` members
 * of `btrc_gpu_cuda_driver()` create and receive.
 */
#ifndef BTRC_GPU_CUDA_BACKEND_H
#define BTRC_GPU_CUDA_BACKEND_H

#include "CudaApi.h"
#include "../../../runtime/gpu/btrc_gpu_driver.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Counters a test reads to see what the backend did. All are totals since
 * the device opened. */
typedef struct BtrcGpuCudaStatistics {
    uint64_t deviceAllocations;   /* cuMemAlloc calls */
    uint64_t poolReuses;          /* buffers served from a freed block */
    uint64_t pooledBytes;         /* bytes held in freed blocks right now */
    uint64_t pinnedAllocations;   /* cuMemHostAlloc calls */
    uint64_t overlappedTransfers; /* host transfers issued without waiting for the compute stream */
    uint64_t orderedTransfers;    /* host transfers that had to wait for the compute stream */
    uint64_t kernelLaunches;
    uint64_t pendingSubmissions;  /* submitted batches not yet known complete */
} BtrcGpuCudaStatistics;

/* Whether `device` is an open device of this backend. Compares addresses
 * only, so any pointer is a legal argument. Any thread. */
bool btrc_gpu_cuda_is_device(const BtrcGpuDevice* device);

void btrc_gpu_cuda_device_statistics(BtrcGpuDevice* device, BtrcGpuCudaStatistics* statistics);

#ifdef __cplusplus
}
#endif

#endif /* BTRC_GPU_CUDA_BACKEND_H */
