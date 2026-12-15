/* The Metal backend of the btrc GPU driver (docs/design/gpu-native.md,
 * section 5): one BtrcGpuDriver table over Metal.framework, QuartzCore and
 * MetalPerformanceShaders.
 *
 * The front has validated every argument, so nothing here checks one. The
 * objects this file returns are its own records; the front never reads them.
 *
 * Memory. The unit compiles with and without ARC. A record holds each
 * Objective-C object as a retained `void*` (btrcMetalHold, btrcMetalUnhold),
 * and a `new...` or `alloc` result is dropped with BTRC_METAL_DROP once held.
 * Command buffers hold unretained references (commandBufferWithUnretained-
 * References), so a frame costs Metal no retain of each resource it binds.
 * Instead this file keeps an object alive while work may use it: destroying
 * a buffer, texture, sampler or pipeline, and dropping an object a batch
 * made for itself, retires the object (btrcMetalRetire) until every batch
 * begun before then has finished.
 *
 * Shader conventions the MSL emitter and this file share (section 4.4): a
 * binding slot is the index in the buffer, texture or sampler argument table
 * of its stage, a sampled texture's sampler sits at slot + 1, vertex buffer i
 * is bound at buffer index 30 - i, and the workgroup size is passed to
 * dispatchThreadgroups because the kernel does not state it.
 */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <MetalPerformanceShaders/MetalPerformanceShaders.h>
#import <QuartzCore/CAMetalLayer.h>
#import <QuartzCore/CATransaction.h>

#include <TargetConditionals.h>
#if TARGET_OS_OSX
#import <AppKit/NSScreen.h>
#import <AppKit/NSView.h>
#import <AppKit/NSWindow.h>
#else
#import <UIKit/UIKit.h>
#endif
#include <dlfcn.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "../../../runtime/gpu/btrc_gpu_cache.h"
#include "../../../runtime/gpu/btrc_gpu_driver.h"
#include "../../../runtime/gpu/gpu_telemetry_bridge.h"

#if __has_feature(objc_arc)
#define BTRC_METAL_KEEP(object) (object)
#define BTRC_METAL_DROP(object) ((void)(object))
#else
#define BTRC_METAL_KEEP(object) [(object) retain]
#define BTRC_METAL_DROP(object) [(object) release]
#endif
#define BTRC_METAL(type, pointer) ((__bridge type)(pointer))

/* setBytes copies at most this much; a larger uniform block gets a buffer. */
#define BTRC_METAL_INLINE_UNIFORM_LIMIT 4096u
/* Metal's buffer argument table has 31 entries; vertex buffers fill it from
 * the top so they never meet a binding slot. */
#define BTRC_METAL_LAST_BUFFER_INDEX 30u

enum { BTRC_METAL_COMPUTE = 0, BTRC_METAL_VERTEX = 1, BTRC_METAL_PIXEL = 2, BTRC_METAL_MESH = 3, BTRC_METAL_OBJECT = 4 };

struct BtrcGpuDevice {
	atomic_int references;
	void* device;         /* id<MTLDevice> */
	void* queue;          /* id<MTLCommandQueue> */
	void* defaultSampler; /* id<MTLSamplerState> */
	void* depthDisabled;  /* id<MTLDepthStencilState> */
	void* binaryArchive;  /* id<MTLBinaryArchive>, or NULL */
	char archivePath[1024];
	pthread_mutex_t archiveLock;
	uint32_t archiveAdded;
	bool archiveDirty;
	BtrcGpuDeviceInfo info;
	pthread_mutex_t lock;
	pthread_cond_t idle;
	atomic_uint_least64_t pending;       /* batches submitted and not yet completed */
	atomic_uint_least32_t idleWaiters;   /* threads waiting inside device_wait_idle */
	atomic_uint_least64_t lastGpuEndBits; /* IEEE-754 bits of latest GPUEndTime */
};

struct BtrcGpuBuffer {
	void* buffer; /* id<MTLBuffer> */
	uint32_t storage;
};

struct BtrcGpuTexture {
	void* texture;   /* id<MTLTexture> */
	void* ioSurface; /* held IOSurfaceRef for shared textures, or NULL */
	uint32_t format;
};

struct BtrcGpuSampler {
	void* sampler; /* id<MTLSamplerState> */
};

struct BtrcGpuOcclusionPool {
	void* buffer; /* id<MTLBuffer>, MTLResourceStorageModeShared, 8 bytes/slot */
	uint32_t count;
};

typedef struct BtrcMetalOwnedShader {
	BtrcGpuShaderDescriptor descriptor;
	char* name;
	BtrcGpuBindingDescriptor* bindings;
	char** bindingNames;
	uint32_t bindingCount;
} BtrcMetalOwnedShader;

struct BtrcGpuPipeline {
	void* state;        /* id<MTLComputePipelineState> or id<MTLRenderPipelineState> */
	void* depthStencil; /* id<MTLDepthStencilState>, render only */
	const BtrcGpuShaderDescriptor* shaders[3];
	BtrcMetalOwnedShader* ownedShader; /* heap-allocated descriptor owned by fused pipelines */
	MTLSize threadsPerGroup;
	MTLPrimitiveType primitive;
	MTLCullMode cull;
	MTLWinding winding;
};

/* Fences are pooled (btrcMetalFenceTake): the lock, the condition and the
 * completion handler are made once per record, so a submit allocates
 * nothing of this file's own. The handler captures the record alone and
 * reads what one submission needs from it. */
struct BtrcGpuFence {
	atomic_int references;
	pthread_mutex_t lock;
	pthread_cond_t changed;
	atomic_int state;                 /* BtrcGpuFenceState */
	atomic_uint_least32_t waiters;    /* threads sleeping in fence_wait */
	BtrcGpuError error;
	void* completion;                 /* held block: the command buffer's completed handler */
	BtrcGpuDevice* device;            /* of the submission in flight */
	BtrcGpuSurface* presentedSurface; /* retained while the submission runs, or NULL */
	uint64_t serial;                  /* of the submitted batch */
	atomic_uint_least64_t gpuNs;      /* GPU time or BTRC_GPU_EXECUTION_UNAVAILABLE */
	struct BtrcGpuFence* nextFree;
};

struct BtrcGpuSurface {
	atomic_int references;
	atomic_int inFlight;    /* committed batches presenting to this surface */
	atomic_int unpresented; /* drawables handed to CoreAnimation awaiting presentation */
	atomic_uint_least64_t lastPresentNs;
	BtrcGpuDevice* device;
	void* layer;    /* CAMetalLayer */
	void* drawable; /* id<CAMetalDrawable>, the acquired frame */
	BtrcGpuTexture frame;
	BtrcGpuSurfaceConfiguration configuration;
	bool configured;
	void* presentedHandler; /* held block counting a presented drawable, made once */
};

struct BtrcGpuBatch {
	BtrcGpuDevice* device;
	uint64_t serial; /* this batch's place in gBtrcMetalBegun */
	void* commands; /* id<MTLCommandBuffer> */
	void* compute;  /* the open id<MTLComputeCommandEncoder>, or NULL */
	void* blit;     /* the open id<MTLBlitCommandEncoder>, or NULL */
	void* render;   /* the open id<MTLRenderCommandEncoder>, or NULL */
	void* indexBuffer; /* id<MTLBuffer>, borrowed for the pass */
	MTLIndexType indexType;
	uint64_t indexOffset;
	BtrcGpuSurface* presentedSurface; /* retained while batch is uncommitted or executing */
	void* presentedDrawable;          /* retained id<CAMetalDrawable> until commit/discard */
	void* passDescriptor;             /* held MTLRenderPassDescriptor, reused by every pass */
	uint32_t passWidth;
	uint32_t passHeight;
	struct BtrcGpuBatch* nextFree;
};

/* Batch and fence records come back to these lists instead of being freed,
 * up to a bound, so steady frames allocate no record. Process-wide: a record
 * belongs to no device while it is free. */
#define BTRC_METAL_POOL_LIMIT 32u

static pthread_mutex_t gBtrcMetalPoolLock = PTHREAD_MUTEX_INITIALIZER;
static BtrcGpuBatch* gBtrcMetalFreeBatches = NULL;
static uint32_t gBtrcMetalFreeBatchCount = 0u;
static BtrcGpuFence* gBtrcMetalFreeFences = NULL;
static uint32_t gBtrcMetalFreeFenceCount = 0u;

/* ------------------------------------------------------------------ */
/* Object lifetime, errors and time                                    */
/* ------------------------------------------------------------------ */

static void* btrcMetalHold(id object) {
	return object == nil ? NULL : (void*)CFBridgingRetain(object);
}

static void btrcMetalUnhold(void* object) {
	if (object != NULL) { CFRelease((CFTypeRef)object); }
}

/* Retirement. Every batch takes the next serial when it begins and stays in
 * the open list until it is discarded or its command buffer completes. A
 * retired object waits with a serial: the last one begun when it was
 * retired, or its own batch's. Once no open batch has a serial at or below
 * that, nothing can use the object and its hold is dropped. Process-wide,
 * so records need not know their device; the lists grow and never shrink,
 * so steady frames allocate nothing here. */
typedef struct BtrcMetalRetired {
	void* object;
	uint64_t serial;
} BtrcMetalRetired;

static pthread_mutex_t gBtrcMetalRetireLock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t gBtrcMetalBegun = 0u;
static uint64_t* gBtrcMetalOpen = NULL;
static uint32_t gBtrcMetalOpenCount = 0u;
static uint32_t gBtrcMetalOpenCapacity = 0u;
static BtrcMetalRetired* gBtrcMetalRetired = NULL;
static uint32_t gBtrcMetalRetiredCount = 0u;
static uint32_t gBtrcMetalRetiredCapacity = 0u;

static bool btrcMetalGrow(void** items, uint32_t* capacity, size_t size) {
	uint32_t grown = *capacity == 0u ? 64u : *capacity * 2u;
	void* larger = realloc(*items, (size_t)grown * size);
	if (larger == NULL) { return false; }
	*items = larger;
	*capacity = grown;
	return true;
}

/* Under gBtrcMetalRetireLock: drops every retired object no open batch can
 * still use. */
static void btrcMetalCollectLocked(void) {
	uint64_t frontier = gBtrcMetalBegun + 1u;
	for (uint32_t index = 0; index < gBtrcMetalOpenCount; index++) {
		if (gBtrcMetalOpen[index] < frontier) { frontier = gBtrcMetalOpen[index]; }
	}
	uint32_t kept = 0u;
	for (uint32_t index = 0; index < gBtrcMetalRetiredCount; index++) {
		if (gBtrcMetalRetired[index].serial < frontier) {
			btrcMetalUnhold(gBtrcMetalRetired[index].object);
		} else {
			gBtrcMetalRetired[kept++] = gBtrcMetalRetired[index];
		}
	}
	gBtrcMetalRetiredCount = kept;
}

/* A serial for a batch that is beginning, or 0 when the open list cannot
 * grow. */
static uint64_t btrcMetalOpenBatch(void) {
	pthread_mutex_lock(&gBtrcMetalRetireLock);
	uint64_t serial = 0u;
	if (gBtrcMetalOpenCount < gBtrcMetalOpenCapacity
		|| btrcMetalGrow((void**)&gBtrcMetalOpen, &gBtrcMetalOpenCapacity, sizeof *gBtrcMetalOpen)) {
		serial = ++gBtrcMetalBegun;
		gBtrcMetalOpen[gBtrcMetalOpenCount++] = serial;
	}
	pthread_mutex_unlock(&gBtrcMetalRetireLock);
	return serial;
}

/* The batch with `serial` will use nothing more: it was discarded or its
 * command buffer completed. */
static void btrcMetalCloseBatch(uint64_t serial) {
	if (serial == 0u) { return; }
	pthread_mutex_lock(&gBtrcMetalRetireLock);
	for (uint32_t index = 0; index < gBtrcMetalOpenCount; index++) {
		if (gBtrcMetalOpen[index] == serial) {
			gBtrcMetalOpen[index] = gBtrcMetalOpen[--gBtrcMetalOpenCount];
			break;
		}
	}
	btrcMetalCollectLocked();
	pthread_mutex_unlock(&gBtrcMetalRetireLock);
}

/* Drops `object` (a hold) once no batch begun by now, or by the batch with
 * `serial` when it is not 0, can use it. */
static void btrcMetalRetire(void* object, uint64_t serial) {
	if (object == NULL) { return; }
	pthread_mutex_lock(&gBtrcMetalRetireLock);
	if (gBtrcMetalOpenCount == 0u) {
		pthread_mutex_unlock(&gBtrcMetalRetireLock);
		btrcMetalUnhold(object);
		return;
	}
	if (gBtrcMetalRetiredCount == gBtrcMetalRetiredCapacity
		&& !btrcMetalGrow((void**)&gBtrcMetalRetired, &gBtrcMetalRetiredCapacity, sizeof *gBtrcMetalRetired)) {
		/* Out of memory: keep the object rather than free it under a batch
		 * that may use it, or wait on a batch this thread has yet to submit. */
		pthread_mutex_unlock(&gBtrcMetalRetireLock);
		return;
	}
	gBtrcMetalRetired[gBtrcMetalRetiredCount].object = object;
	gBtrcMetalRetired[gBtrcMetalRetiredCount].serial = serial != 0u ? serial : gBtrcMetalBegun;
	gBtrcMetalRetiredCount++;
	pthread_mutex_unlock(&gBtrcMetalRetireLock);
}

__attribute__((format(printf, 3, 4)))
static void btrcMetalFail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) {
	if (status != BTRC_GPU_OK && status != BTRC_GPU_TIMEOUT) {
		btrcGpuTelemetryEmitError((int32_t)status);
	}
	if (error == NULL) { return; }
	error->status = status;
	va_list arguments;
	va_start(arguments, format);
	vsnprintf(error->message, sizeof error->message, format, arguments);
	va_end(arguments);
}

static const char* btrcMetalReason(NSError* error) {
	if (error == nil || error.localizedDescription == nil) { return "no reason given"; }
	return error.localizedDescription.UTF8String;
}

static uint64_t btrcMetalNow(void) {
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	return (uint64_t)now.tv_sec * 1000000000ull + (uint64_t)now.tv_nsec;
}

/* Optional game-dev telemetry bridge (AppKitTelemetry.m). Discovered once via
 * Objective-C class lookup so GPU-only programs carry no UI link dependency;
 * when telemetry is inactive, every call site reduces to one relaxed load. */
typedef struct BtrcMetalTelemetryHooks {
	const atomic_int* active;
	void (*recordNextDrawable)(uint64_t waitNs, int retried);
	void (*recordPresent)(double presentedTimeSec);
	void (*recordGpuExec)(double gpuExecMs, int hadError);
	void (*recordAllocatedBytes)(uint64_t bytes);
} BtrcMetalTelemetryHooks;

@protocol BtrcMetalTelemetryBridgeProtocol
+ (NSValue*)btrcMetalHookTableValue;
@end

static const BtrcMetalTelemetryHooks* btrcMetalActiveTelemetry(void) {
	static atomic_uintptr_t cached = 0u;
	uintptr_t raw = atomic_load_explicit(&cached, memory_order_acquire);
	if (raw == 0u) {
		const BtrcMetalTelemetryHooks* resolved = NULL;
		Class cls = NSClassFromString(@"BtrcTelemetryMetalBridge");
		if (cls != Nil && [cls respondsToSelector:@selector(btrcMetalHookTableValue)]) {
			NSValue* boxed = [(id<BtrcMetalTelemetryBridgeProtocol>)cls btrcMetalHookTableValue];
			if (boxed != nil) {
				resolved = (const BtrcMetalTelemetryHooks*)[boxed pointerValue];
			}
		}
		raw = resolved != NULL ? (uintptr_t)resolved : (uintptr_t)1u;
		atomic_store_explicit(&cached, raw, memory_order_release);
	}
	if (raw == (uintptr_t)1u) {
		return NULL;
	}
	const BtrcMetalTelemetryHooks* hooks = (const BtrcMetalTelemetryHooks*)raw;
	if (hooks->active == NULL || atomic_load_explicit(hooks->active, memory_order_relaxed) == 0) {
		return NULL;
	}
	return hooks;
}

static atomic_uint_least64_t gBtrcMetalLastPresentedNs = 0u;

/* IOSurface symbols are resolved at runtime from the process image (Metal and
 * QuartzCore already link IOSurface.framework) so callers that link Metal
 * without -framework IOSurface still get zero-copy shared scanout surfaces. */
typedef void* (*BtrcMetalIOSurfaceCreateFn)(CFDictionaryRef properties);
typedef size_t (*BtrcMetalIOSurfaceGetBytesPerRowFn)(void* surface);

static pthread_once_t gBtrcMetalIOSurfaceOnce = PTHREAD_ONCE_INIT;
static BtrcMetalIOSurfaceCreateFn gBtrcMetalIOSurfaceCreate = NULL;
static BtrcMetalIOSurfaceGetBytesPerRowFn gBtrcMetalIOSurfaceGetBytesPerRow = NULL;

static void btrcMetalLoadIOSurface(void) {
	void* createSym = dlsym(RTLD_DEFAULT, "IOSurfaceCreate");
	void* strideSym = dlsym(RTLD_DEFAULT, "IOSurfaceGetBytesPerRow");
	if (createSym != NULL) {
		memcpy(&gBtrcMetalIOSurfaceCreate, &createSym, sizeof gBtrcMetalIOSurfaceCreate);
	}
	if (strideSym != NULL) {
		memcpy(&gBtrcMetalIOSurfaceGetBytesPerRow, &strideSym, sizeof gBtrcMetalIOSurfaceGetBytesPerRow);
	}
}

static bool btrcMetalHasIOSurface(void) {
	pthread_once(&gBtrcMetalIOSurfaceOnce, btrcMetalLoadIOSurface);
	return gBtrcMetalIOSurfaceCreate != NULL;
}

static bool btrcMetalSharedFormat(uint32_t format, uint32_t* pixelFormat, uint32_t* bytesPerElement) {
	switch (format) {
	case BTRC_GPU_FORMAT_BGRA8_UNORM:
	case BTRC_GPU_FORMAT_BGRA8_UNORM_SRGB:
		*pixelFormat = 0x42475241u; /* 'BGRA' (kCVPixelFormatType_32BGRA) */
		*bytesPerElement = 4u;
		return true;
	case BTRC_GPU_FORMAT_RGBA8_UNORM:
	case BTRC_GPU_FORMAT_RGBA8_UNORM_SRGB:
		*pixelFormat = 0x52474241u; /* 'RGBA' (kCVPixelFormatType_32RGBA) */
		*bytesPerElement = 4u;
		return true;
	case BTRC_GPU_FORMAT_RGBA16_FLOAT:
		*pixelFormat = 0x52476841u; /* 'RGhA' (kCVPixelFormatType_64RGBAHalf) */
		*bytesPerElement = 8u;
		return true;
	default:
		return false;
	}
}

/* Waits on a condition whose mutex the caller holds, until it is signalled
 * or `deadline` (monotonic nanoseconds) passes. UINT64_MAX never expires.
 * Returns false once the deadline has passed. */
static bool btrcMetalWait(pthread_cond_t* condition, pthread_mutex_t* lock, uint64_t deadline) {
	if (deadline == UINT64_MAX) {
		pthread_cond_wait(condition, lock);
		return true;
	}
	uint64_t now = btrcMetalNow();
	if (now >= deadline) { return false; }
	uint64_t remaining = deadline - now;
	struct timespec relative = {(time_t)(remaining / 1000000000ull), (long)(remaining % 1000000000ull)};
	pthread_cond_timedwait_relative_np(condition, lock, &relative);
	return true;
}

static uint64_t btrcMetalDeadline(uint64_t timeoutNanoseconds) {
	if (timeoutNanoseconds == UINT64_MAX) { return UINT64_MAX; }
	uint64_t now = btrcMetalNow();
	return timeoutNanoseconds > UINT64_MAX - 1u - now ? UINT64_MAX - 1u : now + timeoutNanoseconds;
}

#define BTRC_METAL_ARCHIVE_MAX_ADDS 512u

static void btrcMetalArchiveOpen(BtrcGpuDevice* record, id<MTLDevice> device) {
	if (@available(macOS 11.0, iOS 14.0, *)) {
		size_t maxBytes = btrc_gpu_cache_max_bytes();
		if (maxBytes == 0u) { return; }
		char dir[768];
		if (!btrc_gpu_cache_resolve_dir(dir, sizeof dir)) { return; }
		uint64_t appKey = btrc_gpu_cache_app_key();
		uint64_t key = btrc_gpu_cache_fnv1a64_str(BTRC_GPU_CACHE_FNV_OFFSET, "metal-v2");
		key = btrc_gpu_cache_fnv1a64(key, &appKey, sizeof appKey);
		key = btrc_gpu_cache_fnv1a64_str(key, device.name != nil ? device.name.UTF8String : "");
		uint64_t registryId = (uint64_t)device.registryID;
		key = btrc_gpu_cache_fnv1a64(key, &registryId, sizeof registryId);
		NSString* osVersion = [NSProcessInfo processInfo].operatingSystemVersionString;
		key = btrc_gpu_cache_fnv1a64_str(key, osVersion != nil ? osVersion.UTF8String : "");
		int written = snprintf(record->archivePath, sizeof record->archivePath, "%s/metal-%016llx.metallib", dir, (unsigned long long)key);
		if (written <= 0 || (size_t)written >= sizeof record->archivePath) {
			record->archivePath[0] = '\0';
			return;
		}
		MTLBinaryArchiveDescriptor* desc = [[MTLBinaryArchiveDescriptor alloc] init];
		NSError* archiveError = nil;
		id<MTLBinaryArchive> archive = nil;
		size_t existingSize = 0u;
		if (btrc_gpu_cache_file_size(record->archivePath, &existingSize)) {
			if (existingSize == 0u || existingSize > maxBytes) {
				/* Oversized or empty archive: discard and rebuild cleanly instead of mapping into RSS. */
				btrc_gpu_cache_remove(record->archivePath);
			} else if (access(record->archivePath, R_OK) == 0) {
				desc.url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:record->archivePath]];
				archive = [device newBinaryArchiveWithDescriptor:desc error:&archiveError];
				if (archive == nil) {
					/* Corrupt or driver-mismatched archive: discard and rebuild cleanly. */
					btrc_gpu_cache_remove(record->archivePath);
					desc.url = nil;
					archiveError = nil;
				}
			}
		}
		if (archive == nil) { archive = [device newBinaryArchiveWithDescriptor:desc error:&archiveError]; }
		BTRC_METAL_DROP(desc);
		if (archive != nil) {
			record->binaryArchive = btrcMetalHold(archive);
			BTRC_METAL_DROP(archive);
		}
	}
}

static void btrcMetalArchiveFlush(BtrcGpuDevice* device) {
	if (device == NULL) { return; }
	if (@available(macOS 11.0, iOS 14.0, *)) {
		size_t maxBytes = btrc_gpu_cache_max_bytes();
		if (maxBytes == 0u) { return; }
		@autoreleasepool {
			pthread_mutex_lock(&device->archiveLock);
			if (device->binaryArchive != NULL && device->archiveDirty && device->archivePath[0] != '\0') {
				char tmpPath[1280];
				if (btrc_gpu_cache_temp_path(device->archivePath, tmpPath, sizeof tmpPath)) {
					NSURL* tmpUrl = [NSURL fileURLWithPath:[NSString stringWithUTF8String:tmpPath]];
					NSError* saveError = nil;
					id<MTLBinaryArchive> archive = BTRC_METAL(id<MTLBinaryArchive>, device->binaryArchive);
					if ([archive serializeToURL:tmpUrl error:&saveError]) {
						size_t serializedSize = 0u;
						if (btrc_gpu_cache_file_size(tmpPath, &serializedSize) && serializedSize > 0u && serializedSize <= maxBytes) {
							if (rename(tmpPath, device->archivePath) == 0) {
								device->archiveDirty = false;
							} else {
								unlink(tmpPath);
							}
						} else {
							/* Refusing to persist an oversized archive keeps startup RSS bounded. */
							unlink(tmpPath);
							btrc_gpu_cache_remove(device->archivePath);
							device->archiveDirty = false;
						}
					} else {
						unlink(tmpPath);
					}
				}
			}
			pthread_mutex_unlock(&device->archiveLock);
		}
	}
}

static void btrcMetalDeviceRelease(BtrcGpuDevice* device) {
	if (atomic_fetch_sub(&device->references, 1) != 1) { return; }
	btrcMetalArchiveFlush(device);
	btrcMetalUnhold(device->binaryArchive);
	btrcMetalUnhold(device->depthDisabled);
	btrcMetalUnhold(device->defaultSampler);
	btrcMetalUnhold(device->queue);
	btrcMetalUnhold(device->device);
	pthread_mutex_destroy(&device->archiveLock);
	pthread_cond_destroy(&device->idle);
	pthread_mutex_destroy(&device->lock);
	free(device);
}

static void btrcMetalFenceRelease(BtrcGpuFence* fence) {
	if (atomic_fetch_sub(&fence->references, 1) != 1) { return; }
	pthread_mutex_lock(&gBtrcMetalPoolLock);
	if (gBtrcMetalFreeFenceCount < BTRC_METAL_POOL_LIMIT) {
		fence->nextFree = gBtrcMetalFreeFences;
		gBtrcMetalFreeFences = fence;
		gBtrcMetalFreeFenceCount++;
		fence = NULL;
	}
	pthread_mutex_unlock(&gBtrcMetalPoolLock);
	if (fence == NULL) { return; }
	btrcMetalUnhold(fence->completion);
	pthread_cond_destroy(&fence->changed);
	pthread_mutex_destroy(&fence->lock);
	free(fence);
}

static void btrcMetalSurfaceDiscard(BtrcGpuSurface* surface);

static void btrcMetalSurfaceRelease(BtrcGpuSurface* surface) {
	if (atomic_fetch_sub(&surface->references, 1) != 1) { return; }
	@autoreleasepool {
		btrcMetalSurfaceDiscard(surface);
		btrcMetalUnhold(surface->presentedHandler);
		btrcMetalUnhold(surface->layer);
		btrcMetalDeviceRelease(surface->device);
		free(surface);
	}
}

/* ------------------------------------------------------------------ */
/* Enumeration mapping                                                 */
/* ------------------------------------------------------------------ */

static MTLPixelFormat btrcMetalPixelFormat(uint32_t format) {
	switch (format) {
	case BTRC_GPU_FORMAT_R8_UNORM: return MTLPixelFormatR8Unorm;
	case BTRC_GPU_FORMAT_RG8_UNORM: return MTLPixelFormatRG8Unorm;
	case BTRC_GPU_FORMAT_RGBA8_UNORM: return MTLPixelFormatRGBA8Unorm;
	case BTRC_GPU_FORMAT_RGBA8_UNORM_SRGB: return MTLPixelFormatRGBA8Unorm_sRGB;
	case BTRC_GPU_FORMAT_BGRA8_UNORM: return MTLPixelFormatBGRA8Unorm;
	case BTRC_GPU_FORMAT_BGRA8_UNORM_SRGB: return MTLPixelFormatBGRA8Unorm_sRGB;
	case BTRC_GPU_FORMAT_RGB10A2_UNORM: return MTLPixelFormatRGB10A2Unorm;
	case BTRC_GPU_FORMAT_R16_UINT: return MTLPixelFormatR16Uint;
	case BTRC_GPU_FORMAT_R16_FLOAT: return MTLPixelFormatR16Float;
	case BTRC_GPU_FORMAT_RG16_FLOAT: return MTLPixelFormatRG16Float;
	case BTRC_GPU_FORMAT_RGBA16_FLOAT: return MTLPixelFormatRGBA16Float;
	case BTRC_GPU_FORMAT_R32_UINT: return MTLPixelFormatR32Uint;
	case BTRC_GPU_FORMAT_R32_SINT: return MTLPixelFormatR32Sint;
	case BTRC_GPU_FORMAT_R32_FLOAT: return MTLPixelFormatR32Float;
	case BTRC_GPU_FORMAT_RG32_FLOAT: return MTLPixelFormatRG32Float;
	case BTRC_GPU_FORMAT_RGBA32_FLOAT: return MTLPixelFormatRGBA32Float;
	case BTRC_GPU_FORMAT_DEPTH32_FLOAT: return MTLPixelFormatDepth32Float;
	case BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8: return MTLPixelFormatDepth32Float_Stencil8;
	default: return MTLPixelFormatInvalid;
	}
}

static bool btrcMetalHasDepth(uint32_t format) {
	return format == BTRC_GPU_FORMAT_DEPTH32_FLOAT || format == BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8;
}

static bool btrcMetalHasStencil(uint32_t format) { return format == BTRC_GPU_FORMAT_DEPTH32_FLOAT_STENCIL8; }

static MTLCompareFunction btrcMetalCompare(uint32_t compare) {
	switch (compare) {
	case BTRC_GPU_COMPARE_NEVER: return MTLCompareFunctionNever;
	case BTRC_GPU_COMPARE_LESS: return MTLCompareFunctionLess;
	case BTRC_GPU_COMPARE_EQUAL: return MTLCompareFunctionEqual;
	case BTRC_GPU_COMPARE_LESS_EQUAL: return MTLCompareFunctionLessEqual;
	case BTRC_GPU_COMPARE_GREATER: return MTLCompareFunctionGreater;
	case BTRC_GPU_COMPARE_NOT_EQUAL: return MTLCompareFunctionNotEqual;
	case BTRC_GPU_COMPARE_GREATER_EQUAL: return MTLCompareFunctionGreaterEqual;
	default: return MTLCompareFunctionAlways;
	}
}

static MTLStencilOperation btrcMetalStencilOperation(uint32_t operation) {
	switch (operation) {
	case BTRC_GPU_STENCIL_ZERO: return MTLStencilOperationZero;
	case BTRC_GPU_STENCIL_REPLACE: return MTLStencilOperationReplace;
	case BTRC_GPU_STENCIL_INCREMENT_CLAMP: return MTLStencilOperationIncrementClamp;
	case BTRC_GPU_STENCIL_DECREMENT_CLAMP: return MTLStencilOperationDecrementClamp;
	case BTRC_GPU_STENCIL_INVERT: return MTLStencilOperationInvert;
	case BTRC_GPU_STENCIL_INCREMENT_WRAP: return MTLStencilOperationIncrementWrap;
	case BTRC_GPU_STENCIL_DECREMENT_WRAP: return MTLStencilOperationDecrementWrap;
	default: return MTLStencilOperationKeep;
	}
}

static MTLSamplerAddressMode btrcMetalAddressMode(uint32_t mode) {
	switch (mode) {
	case BTRC_GPU_ADDRESS_REPEAT: return MTLSamplerAddressModeRepeat;
	case BTRC_GPU_ADDRESS_MIRROR_REPEAT: return MTLSamplerAddressModeMirrorRepeat;
	default: return MTLSamplerAddressModeClampToEdge;
	}
}

static MTLVertexFormat btrcMetalVertexFormat(uint32_t format) {
	switch (format) {
	case BTRC_GPU_VERTEX_FLOAT: return MTLVertexFormatFloat;
	case BTRC_GPU_VERTEX_FLOAT2: return MTLVertexFormatFloat2;
	case BTRC_GPU_VERTEX_FLOAT3: return MTLVertexFormatFloat3;
	case BTRC_GPU_VERTEX_FLOAT4: return MTLVertexFormatFloat4;
	case BTRC_GPU_VERTEX_INT: return MTLVertexFormatInt;
	case BTRC_GPU_VERTEX_INT2: return MTLVertexFormatInt2;
	case BTRC_GPU_VERTEX_INT3: return MTLVertexFormatInt3;
	case BTRC_GPU_VERTEX_INT4: return MTLVertexFormatInt4;
	case BTRC_GPU_VERTEX_UINT: return MTLVertexFormatUInt;
	case BTRC_GPU_VERTEX_UINT2: return MTLVertexFormatUInt2;
	case BTRC_GPU_VERTEX_UINT3: return MTLVertexFormatUInt3;
	case BTRC_GPU_VERTEX_UINT4: return MTLVertexFormatUInt4;
	default: return MTLVertexFormatInvalid;
	}
}

static MTLPrimitiveType btrcMetalPrimitive(uint32_t topology) {
	switch (topology) {
	case BTRC_GPU_TOPOLOGY_TRIANGLE_STRIP: return MTLPrimitiveTypeTriangleStrip;
	case BTRC_GPU_TOPOLOGY_LINE_LIST: return MTLPrimitiveTypeLine;
	case BTRC_GPU_TOPOLOGY_POINT_LIST: return MTLPrimitiveTypePoint;
	default: return MTLPrimitiveTypeTriangle;
	}
}

static MTLLoadAction btrcMetalLoad(uint32_t action) {
	switch (action) {
	case BTRC_GPU_LOAD_CLEAR: return MTLLoadActionClear;
	case BTRC_GPU_LOAD_KEEP: return MTLLoadActionLoad;
	default: return MTLLoadActionDontCare;
	}
}

/* ------------------------------------------------------------------ */
/* Device                                                              */
/* ------------------------------------------------------------------ */

static bool btrcMetalAvailable(void) {
	static atomic_int cached = 0; /* 0 unknown, 1 available, 2 absent */
	int known = atomic_load(&cached);
	if (known != 0) { return known == 1; }
	@autoreleasepool {
		id<MTLDevice> device = MTLCreateSystemDefaultDevice();
		bool available = device != nil;
		BTRC_METAL_DROP(device);
		atomic_store(&cached, available ? 1 : 2);
		return available;
	}
}

/* The adapter the descriptor asks for, returned +1, or nil. */
NS_RETURNS_RETAINED static id<MTLDevice> btrcMetalSelectDevice(const BtrcGpuDeviceDescriptor* descriptor) {
#if TARGET_OS_OSX
	if (descriptor->deviceIndex >= 0 || descriptor->preferLowPower) {
		NSArray<id<MTLDevice>>* devices = MTLCopyAllDevices();
		id<MTLDevice> chosen = nil;
		if (descriptor->deviceIndex >= 0) {
			if ((NSUInteger)descriptor->deviceIndex < devices.count) { chosen = devices[(NSUInteger)descriptor->deviceIndex]; }
		} else {
			for (id<MTLDevice> candidate in devices) {
				if (candidate.isLowPower) {
					chosen = candidate;
					break;
				}
			}
		}
		if (chosen != nil) {
			id<MTLDevice> kept = BTRC_METAL_KEEP(chosen);
			BTRC_METAL_DROP(devices);
			return kept;
		}
		BTRC_METAL_DROP(devices);
		if (descriptor->deviceIndex >= 0) { return nil; }
	}
#else
	if (descriptor->deviceIndex > 0) { return nil; }
#endif
	return MTLCreateSystemDefaultDevice();
}

static void btrcMetalDescribeDevice(id<MTLDevice> device, BtrcGpuDeviceInfo* info) {
	memset(info, 0, sizeof *info);
	info->backend = BTRC_GPU_BACKEND_METAL;
	uint32_t features = BTRC_GPU_FEATURE_FLOAT16 | BTRC_GPU_FEATURE_INT64 | BTRC_GPU_FEATURE_STORAGE_8BIT |
		BTRC_GPU_FEATURE_STORAGE_16BIT | BTRC_GPU_FEATURE_FORMATLESS_STORAGE | BTRC_GPU_FEATURE_RENDER |
		BTRC_GPU_FEATURE_HOST_NO_COPY | BTRC_GPU_FEATURE_INDIRECT | BTRC_GPU_FEATURE_RENDER_PREPARATION;
	if (@available(macOS 14.0, iOS 17.0, *)) {
		features |= BTRC_GPU_FEATURE_BFLOAT16;
		if ([device supportsFamily:MTLGPUFamilyApple6]) { features |= BTRC_GPU_FEATURE_TEXTURE_ATOMIC; }
	}
	if (@available(macOS 13.0, iOS 16.0, *)) {
		if ([device supportsFamily:MTLGPUFamilyMetal3] || [device supportsFamily:MTLGPUFamilyApple7]) {
			features |= BTRC_GPU_FEATURE_MESH | BTRC_GPU_FEATURE_MESH_INDIRECT;
		}
	}
	if (device.hasUnifiedMemory) { features |= BTRC_GPU_FEATURE_UNIFIED_MEMORY; }
	if (MPSSupportsMTLDevice(device)) { features |= BTRC_GPU_FEATURE_BLAS; }
	if (btrcMetalHasIOSurface()) { features |= BTRC_GPU_FEATURE_SHARED_TEXTURE; }
	info->features = features;
	snprintf(info->name, sizeof info->name, "%s", device.name.UTF8String);
	info->maxBufferSize = (uint64_t)device.maxBufferLength;
	info->maxBufferBindingSize = (uint64_t)device.maxBufferLength;
	/* A block larger than setBytes takes is bound as a buffer of its own. */
	info->maxUniformBlockSize = (uint64_t)device.maxBufferLength;
	info->totalMemory = (uint64_t)device.recommendedMaxWorkingSetSize;
	/* Metal has no limit queries; these are the documented limits of the
	 * GPU families (Metal Feature Set Tables). */
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
	/* The Mac2 family is how an Intel Mac's GPU answers. */
	bool large = [device supportsFamily:MTLGPUFamilyApple3] || [device supportsFamily:MTLGPUFamilyMac2];
#pragma clang diagnostic pop
	info->maxTextureDimension2D = large ? 16384u : 8192u;
	info->maxTextureDimension3D = 2048u;
	info->maxTextureArrayLayers = 2048u;
	info->maxSampleCount = 1u;
	for (uint32_t count = 8u; count > 1u; count /= 2u) {
		if ([device supportsTextureSampleCount:count]) {
			info->maxSampleCount = count;
			break;
		}
	}
	MTLSize threads = device.maxThreadsPerThreadgroup;
	info->maxWorkgroupTotal = (uint32_t)threads.width;
	/* A thread's grid position is a 32-bit word per axis. */
	info->maxWorkgroupsPerDimension = (uint32_t)(UINT32_MAX / (threads.width == 0 ? 1u : threads.width));
}

static BtrcGpuDevice* btrcMetalDeviceOpen(const BtrcGpuDeviceDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		id<MTLDevice> device = btrcMetalSelectDevice(descriptor);
		if (device == nil) {
			btrcMetalFail(error, BTRC_GPU_UNAVAILABLE, "Metal: no device matches the request");
			return NULL;
		}
		BtrcGpuDeviceInfo info;
		btrcMetalDescribeDevice(device, &info);
		if ((descriptor->requiredFeatures & ~info.features) != 0u) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: device '%s' lacks required features 0x%x", info.name,
				descriptor->requiredFeatures & ~info.features);
			BTRC_METAL_DROP(device);
			return NULL;
		}
		id<MTLCommandQueue> queue = [device newCommandQueue];
		MTLSamplerDescriptor* samplerDescriptor = [[MTLSamplerDescriptor alloc] init];
		samplerDescriptor.minFilter = MTLSamplerMinMagFilterLinear;
		samplerDescriptor.magFilter = MTLSamplerMinMagFilterLinear;
		samplerDescriptor.mipFilter = MTLSamplerMipFilterLinear;
		id<MTLSamplerState> sampler = [device newSamplerStateWithDescriptor:samplerDescriptor];
		MTLDepthStencilDescriptor* depthDescriptor = [[MTLDepthStencilDescriptor alloc] init];
		id<MTLDepthStencilState> depthDisabled = [device newDepthStencilStateWithDescriptor:depthDescriptor];
		BtrcGpuDevice* record = calloc(1, sizeof *record);
		if (record == NULL || queue == nil || sampler == nil || depthDisabled == nil) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot create the device's command queue");
			free(record);
			record = NULL;
		} else {
			atomic_init(&record->references, 1);
			record->device = btrcMetalHold(device);
			record->queue = btrcMetalHold(queue);
			record->defaultSampler = btrcMetalHold(sampler);
			record->depthDisabled = btrcMetalHold(depthDisabled);
			record->info = info;
			pthread_mutex_init(&record->lock, NULL);
			pthread_cond_init(&record->idle, NULL);
			pthread_mutex_init(&record->archiveLock, NULL);
			atomic_init(&record->pending, 0u);
			atomic_init(&record->idleWaiters, 0u);
			atomic_init(&record->lastGpuEndBits, 0u);
			btrcMetalArchiveOpen(record, device);
		}
		BTRC_METAL_DROP(depthDisabled);
		BTRC_METAL_DROP(depthDescriptor);
		BTRC_METAL_DROP(sampler);
		BTRC_METAL_DROP(samplerDescriptor);
		BTRC_METAL_DROP(queue);
		BTRC_METAL_DROP(device);
		return record;
	}
}

static void btrcMetalDeviceClose(BtrcGpuDevice* device) {
	if (device != NULL) {
		btrcMetalArchiveFlush(device);
		btrcMetalDeviceRelease(device);
	}
}

static void btrcMetalDeviceInfo(BtrcGpuDevice* device, BtrcGpuDeviceInfo* info) { *info = device->info; }

static bool btrcMetalDeviceWaitIdle(BtrcGpuDevice* device, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
	uint64_t pending = atomic_load_explicit(&device->pending, memory_order_acquire);
	if (pending == 0u) { return true; }
	if (timeoutNanoseconds == 0u) {
		btrcMetalFail(error, BTRC_GPU_TIMEOUT, "Metal: %llu submitted batches are still running",
			(unsigned long long)pending);
		return false;
	}
	uint64_t deadline = btrcMetalDeadline(timeoutNanoseconds);
	pthread_mutex_lock(&device->lock);
	atomic_fetch_add_explicit(&device->idleWaiters, 1u, memory_order_seq_cst);
	while ((pending = atomic_load_explicit(&device->pending, memory_order_seq_cst)) != 0u) {
		if (!btrcMetalWait(&device->idle, &device->lock, deadline)) { break; }
	}
	pending = atomic_load_explicit(&device->pending, memory_order_acquire);
	atomic_fetch_sub_explicit(&device->idleWaiters, 1u, memory_order_relaxed);
	pthread_mutex_unlock(&device->lock);
	if (pending != 0u) {
		btrcMetalFail(error, BTRC_GPU_TIMEOUT, "Metal: %llu submitted batches are still running",
			(unsigned long long)pending);
		return false;
	}
	return true;
}

/* ------------------------------------------------------------------ */
/* Buffers, textures and samplers                                      */
/* ------------------------------------------------------------------ */

static MTLResourceOptions btrcMetalBufferOptions(uint32_t storage) {
	/* Shared storage is addressable from both sides on every Metal device,
	 * so SHARED, UPLOAD and READBACK need no mirror. */
	return storage == BTRC_GPU_STORAGE_DEVICE ? MTLResourceStorageModePrivate : MTLResourceStorageModeShared;
}

static BtrcGpuBuffer* btrcMetalBufferRecord(id<MTLBuffer> buffer, const BtrcGpuBufferDescriptor* descriptor, BtrcGpuError* error) {
	BtrcGpuBuffer* record = buffer == nil ? NULL : calloc(1, sizeof *record);
	if (record == NULL) {
		btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a buffer of %llu bytes",
			(unsigned long long)descriptor->size);
		return NULL;
	}
	if (descriptor->label != NULL) { buffer.label = [NSString stringWithUTF8String:descriptor->label]; }
	record->buffer = btrcMetalHold(buffer);
	record->storage = descriptor->storage;
	return record;
}

static BtrcGpuBuffer* btrcMetalBufferCreate(BtrcGpuDevice* device, const BtrcGpuBufferDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		id<MTLBuffer> buffer = [BTRC_METAL(id<MTLDevice>, device->device) newBufferWithLength:(NSUInteger)descriptor->size
			options:btrcMetalBufferOptions(descriptor->storage)];
		BtrcGpuBuffer* record = btrcMetalBufferRecord(buffer, descriptor, error);
		BTRC_METAL_DROP(buffer);
		if (record != NULL && btrcGpuTelemetryIsActive()) {
			btrcGpuTelemetryEmitMemory((uint64_t)[BTRC_METAL(id<MTLDevice>, device->device) currentAllocatedSize]);
		}
		return record;
	}
}

static BtrcGpuBuffer* btrcMetalBufferWrapHost(BtrcGpuDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes,
	BtrcGpuHostRelease release, void* context, BtrcGpuError* error) {
	@autoreleasepool {
		/* Metal wraps whole pages: the address must be page-aligned and the
		 * length is rounded up to the page that holds the last byte, which a
		 * page-aligned allocation or a file mapping always spans. */
		uint64_t page = (uint64_t)getpagesize();
		if (((uintptr_t)bytes % page) != 0u) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: host memory must be page-aligned to be wrapped without a copy");
			return NULL;
		}
		uint64_t size = descriptor->size;
		uint64_t length = (size + page - 1u) / page * page;
		void (^deallocator)(void*, NSUInteger) = nil;
		if (release != NULL) {
			deallocator = ^(void* pointer, NSUInteger wrapped) {
				(void)wrapped;
				release(pointer, size, context);
			};
		}
		id<MTLBuffer> buffer = [BTRC_METAL(id<MTLDevice>, device->device) newBufferWithBytesNoCopy:bytes
			length:(NSUInteger)length options:MTLResourceStorageModeShared deallocator:deallocator];
		BtrcGpuBuffer* record = btrcMetalBufferRecord(buffer, descriptor, error);
		if (record != NULL) { record->storage = BTRC_GPU_STORAGE_SHARED; }
		BTRC_METAL_DROP(buffer);
		if (record != NULL && btrcGpuTelemetryIsActive()) {
			btrcGpuTelemetryEmitMemory((uint64_t)[BTRC_METAL(id<MTLDevice>, device->device) currentAllocatedSize]);
		}
		return record;
	}
}

static void btrcMetalBufferDestroy(BtrcGpuBuffer* buffer) {
	if (buffer == NULL) { return; }
	void* deviceRef = NULL;
	if (btrcGpuTelemetryIsActive() && buffer->buffer != NULL) {
		deviceRef = btrcMetalHold(BTRC_METAL(id<MTLBuffer>, buffer->buffer).device);
	}
	btrcMetalRetire(buffer->buffer, 0u);
	free(buffer);
	if (deviceRef != NULL) {
		btrcGpuTelemetryEmitMemory((uint64_t)[BTRC_METAL(id<MTLDevice>, deviceRef) currentAllocatedSize]);
		btrcMetalUnhold(deviceRef);
	}
}

static void* btrcMetalBufferContents(BtrcGpuBuffer* buffer) {
	if (buffer->storage == BTRC_GPU_STORAGE_DEVICE) { return NULL; }
	return BTRC_METAL(id<MTLBuffer>, buffer->buffer).contents;
}

static void btrcMetalBufferDidModify(BtrcGpuBuffer* buffer, uint64_t offset, uint64_t size) {
	/* Shared storage has one copy of the bytes. */
	(void)buffer;
	(void)offset;
	(void)size;
}

static BtrcGpuTexture* btrcMetalTextureCreate(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		MTLTextureDescriptor* texture = [[MTLTextureDescriptor alloc] init];
		texture.pixelFormat = btrcMetalPixelFormat(descriptor->format);
		texture.width = descriptor->width;
		texture.height = descriptor->height;
		texture.mipmapLevelCount = descriptor->mipLevels;
		if (descriptor->dimension == BTRC_GPU_TEXTURE_1D) {
			if (descriptor->mipLevels > 1u) {
				BTRC_METAL_DROP(texture);
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: 1D textures support 1 mip level only");
				return NULL;
			}
			texture.textureType = MTLTextureType1D;
			texture.height = 1u;
		} else if (descriptor->dimension == BTRC_GPU_TEXTURE_1D_ARRAY) {
			if (descriptor->mipLevels > 1u) {
				BTRC_METAL_DROP(texture);
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: 1D array textures support 1 mip level only");
				return NULL;
			}
			texture.textureType = MTLTextureType1DArray;
			texture.height = 1u;
			texture.arrayLength = descriptor->depthOrLayers;
		} else if (descriptor->dimension == BTRC_GPU_TEXTURE_3D) {
			texture.textureType = MTLTextureType3D;
			texture.depth = descriptor->depthOrLayers;
		} else if (descriptor->dimension == BTRC_GPU_TEXTURE_2D_ARRAY) {
			texture.textureType = MTLTextureType2DArray;
			texture.arrayLength = descriptor->depthOrLayers;
		} else if (descriptor->dimension == BTRC_GPU_TEXTURE_CUBE) {
			texture.textureType = MTLTextureTypeCube;
			texture.arrayLength = 1u;
		} else if (descriptor->dimension == BTRC_GPU_TEXTURE_CUBE_ARRAY) {
			texture.textureType = MTLTextureTypeCubeArray;
			texture.arrayLength = descriptor->depthOrLayers / 6u;
		} else if (descriptor->dimension == BTRC_GPU_TEXTURE_2D_MS || descriptor->sampleCount > 1u) {
			texture.textureType = MTLTextureType2DMultisample;
			texture.sampleCount = descriptor->sampleCount;
		} else {
			texture.textureType = MTLTextureType2D;
		}
		MTLTextureUsage usage = MTLTextureUsageShaderRead;
		if ((descriptor->usage & BTRC_GPU_TEXTURE_STORAGE) != 0u) { usage |= MTLTextureUsageShaderWrite; }
		if ((descriptor->usage & BTRC_GPU_TEXTURE_RENDER_TARGET) != 0u) { usage |= MTLTextureUsageRenderTarget; }
		if ((descriptor->usage & BTRC_GPU_TEXTURE_ATOMIC) != 0u) {
			if ((device->info.features & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) == 0u) {
				BTRC_METAL_DROP(texture);
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: texture atomics require Apple6 and Metal 3.1");
				return NULL;
			}
			if (@available(macOS 14.0, iOS 17.0, *)) { usage |= MTLTextureUsageShaderAtomic; }
		}
		texture.usage = usage;
		/* Texels reach the host through copies to and from buffers. */
		texture.storageMode = MTLStorageModePrivate;
		id<MTLTexture> created = texture.pixelFormat == MTLPixelFormatInvalid
			? nil
			: [BTRC_METAL(id<MTLDevice>, device->device) newTextureWithDescriptor:texture];
		BtrcGpuTexture* record = created == nil ? NULL : calloc(1, sizeof *record);
		if (record == NULL) {
			btrcMetalFail(error, texture.pixelFormat == MTLPixelFormatInvalid ? BTRC_GPU_UNSUPPORTED : BTRC_GPU_OUT_OF_MEMORY,
				"Metal: cannot create a %ux%ux%u texture of format %u", descriptor->width, descriptor->height,
				descriptor->depthOrLayers, descriptor->format);
		} else {
			if (descriptor->label != NULL) { created.label = [NSString stringWithUTF8String:descriptor->label]; }
			record->texture = btrcMetalHold(created);
			record->format = descriptor->format;
		}
		BTRC_METAL_DROP(created);
		BTRC_METAL_DROP(texture);
		if (record != NULL && btrcGpuTelemetryIsActive()) {
			btrcGpuTelemetryEmitMemory((uint64_t)[BTRC_METAL(id<MTLDevice>, device->device) currentAllocatedSize]);
		}
		return record;
	}
}

static BtrcGpuTexture* btrcMetalTextureCreateShared(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor,
	BtrcGpuSharedTexture* shared, BtrcGpuError* error) {
	@autoreleasepool {
		if ((descriptor->usage & BTRC_GPU_TEXTURE_ATOMIC) != 0u) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: IOSurface textures cannot be used for atomic operations");
			return NULL;
		}
		if (!btrcMetalHasIOSurface()) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: IOSurfaceCreate is unavailable in this process");
			return NULL;
		}
		uint32_t pixelFormat = 0u;
		uint32_t bytesPerElement = 0u;
		MTLPixelFormat mtlFormat = btrcMetalPixelFormat(descriptor->format);
		if (mtlFormat == MTLPixelFormatInvalid || !btrcMetalSharedFormat(descriptor->format, &pixelFormat, &bytesPerElement)) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: shared IOSurface textures do not support format %u", descriptor->format);
			return NULL;
		}
		uint64_t rawRow = (uint64_t)descriptor->width * (uint64_t)bytesPerElement;
		uint64_t alignedRow = (rawRow + 63ull) & ~63ull;
		if (alignedRow == 0ull || alignedRow > UINT32_MAX || (uint64_t)descriptor->height > UINT64_MAX / alignedRow) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: shared IOSurface %ux%u overflows allocation size", descriptor->width, descriptor->height);
			return NULL;
		}
		uint64_t allocSize = alignedRow * (uint64_t)descriptor->height;
		if (allocSize > (uint64_t)SIZE_MAX) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: shared IOSurface %ux%u exceeds address space", descriptor->width, descriptor->height);
			return NULL;
		}
		NSDictionary* properties = @{
			@"IOSurfaceWidth": @(descriptor->width),
			@"IOSurfaceHeight": @(descriptor->height),
			@"IOSurfaceBytesPerElement": @(bytesPerElement),
			@"IOSurfaceBytesPerRow": @(alignedRow),
			@"IOSurfaceAllocSize": @(allocSize),
			@"IOSurfacePixelFormat": @(pixelFormat),
		};
		void* surface = gBtrcMetalIOSurfaceCreate((__bridge CFDictionaryRef)properties);
		if (surface == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate an IOSurface of %ux%u", descriptor->width, descriptor->height);
			return NULL;
		}
		MTLTextureDescriptor* texture = [[MTLTextureDescriptor alloc] init];
		texture.textureType = MTLTextureType2D;
		texture.pixelFormat = mtlFormat;
		texture.width = descriptor->width;
		texture.height = descriptor->height;
		texture.mipmapLevelCount = 1u;
		MTLTextureUsage usage = MTLTextureUsageShaderRead;
		if ((descriptor->usage & BTRC_GPU_TEXTURE_STORAGE) != 0u) { usage |= MTLTextureUsageShaderWrite; }
		if ((descriptor->usage & BTRC_GPU_TEXTURE_RENDER_TARGET) != 0u) { usage |= MTLTextureUsageRenderTarget; }
		texture.usage = usage;
		/* IOSurface-backed Metal textures require shared storage mode so GPU,
		 * host and external compositors share one zero-copy allocation. */
		texture.storageMode = MTLStorageModeShared;
		id<MTLTexture> created = [BTRC_METAL(id<MTLDevice>, device->device) newTextureWithDescriptor:texture
			iosurface:(IOSurfaceRef)surface plane:0];
		BtrcGpuTexture* record = created == nil ? NULL : calloc(1, sizeof *record);
		if (record == NULL) {
			CFRelease((CFTypeRef)surface);
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot wrap a %ux%u IOSurface of format %u",
				descriptor->width, descriptor->height, descriptor->format);
		} else {
			if (descriptor->label != NULL) { created.label = [NSString stringWithUTF8String:descriptor->label]; }
			record->texture = btrcMetalHold(created);
			record->ioSurface = surface;
			record->format = descriptor->format;
			size_t actualStride = gBtrcMetalIOSurfaceGetBytesPerRow != NULL
				? gBtrcMetalIOSurfaceGetBytesPerRow(surface)
				: (size_t)alignedRow;
			shared->ioSurface = surface;
			shared->dmabufFd = -1;
			shared->fourcc = pixelFormat;
			shared->stride = (uint32_t)actualStride;
			shared->offset = 0u;
			shared->modifier = 0u;
		}
		BTRC_METAL_DROP(created);
		BTRC_METAL_DROP(texture);
		if (record != NULL && btrcGpuTelemetryIsActive()) {
			btrcGpuTelemetryEmitMemory((uint64_t)[BTRC_METAL(id<MTLDevice>, device->device) currentAllocatedSize]);
		}
		return record;
	}
}

static void btrcMetalTextureDestroy(BtrcGpuTexture* texture) {
	if (texture == NULL) { return; }
	void* deviceRef = NULL;
	if (btrcGpuTelemetryIsActive() && texture->texture != NULL) {
		deviceRef = btrcMetalHold(BTRC_METAL(id<MTLTexture>, texture->texture).device);
	}
	btrcMetalRetire(texture->texture, 0u);
	btrcMetalRetire(texture->ioSurface, 0u);
	free(texture);
	if (deviceRef != NULL) {
		btrcGpuTelemetryEmitMemory((uint64_t)[BTRC_METAL(id<MTLDevice>, deviceRef) currentAllocatedSize]);
		btrcMetalUnhold(deviceRef);
	}
}

static BtrcGpuSampler* btrcMetalSamplerCreate(BtrcGpuDevice* device, const BtrcGpuSamplerDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		MTLSamplerDescriptor* sampler = [[MTLSamplerDescriptor alloc] init];
		sampler.minFilter = descriptor->minFilter == BTRC_GPU_FILTER_LINEAR ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
		sampler.magFilter = descriptor->magFilter == BTRC_GPU_FILTER_LINEAR ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest;
		sampler.mipFilter = descriptor->mipFilter == BTRC_GPU_FILTER_LINEAR ? MTLSamplerMipFilterLinear : MTLSamplerMipFilterNearest;
		sampler.sAddressMode = btrcMetalAddressMode(descriptor->addressU);
		sampler.tAddressMode = btrcMetalAddressMode(descriptor->addressV);
		sampler.rAddressMode = btrcMetalAddressMode(descriptor->addressW);
		sampler.maxAnisotropy = descriptor->maxAnisotropy == 0u ? 1u : descriptor->maxAnisotropy;
		id<MTLSamplerState> created = [BTRC_METAL(id<MTLDevice>, device->device) newSamplerStateWithDescriptor:sampler];
		BtrcGpuSampler* record = created == nil ? NULL : calloc(1, sizeof *record);
		if (record == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot create a sampler");
		} else {
			record->sampler = btrcMetalHold(created);
		}
		BTRC_METAL_DROP(created);
		BTRC_METAL_DROP(sampler);
		return record;
	}
}

static void btrcMetalSamplerDestroy(BtrcGpuSampler* sampler) {
	if (sampler == NULL) { return; }
	btrcMetalRetire(sampler->sampler, 0u);
	free(sampler);
}

static BtrcGpuOcclusionPool* btrcMetalOcclusionPoolCreate(BtrcGpuDevice* device, uint32_t count, BtrcGpuError* error) {
	@autoreleasepool {
		NSUInteger bytes = (NSUInteger)count * sizeof(uint64_t);
		id<MTLBuffer> created = [BTRC_METAL(id<MTLDevice>, device->device) newBufferWithLength:bytes options:MTLResourceStorageModeShared];
		BtrcGpuOcclusionPool* pool = created == nil ? NULL : calloc(1u, sizeof *pool);
		if (pool == NULL) {
			BTRC_METAL_DROP(created);
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot create an occlusion query pool of %u slots", count);
			return NULL;
		}
		memset([created contents], 0, (size_t)bytes);
		pool->buffer = btrcMetalHold(created);
		pool->count = count;
		BTRC_METAL_DROP(created);
		return pool;
	}
}

static void btrcMetalOcclusionPoolDestroy(BtrcGpuOcclusionPool* pool) {
	if (pool == NULL) { return; }
	btrcMetalRetire(pool->buffer, 0u);
	free(pool);
}

static bool btrcMetalOcclusionPoolReset(BtrcGpuDevice* device, BtrcGpuOcclusionPool* pool, uint32_t first, uint32_t count, BtrcGpuError* error) {
	(void)device;
	(void)error;
	memset((uint8_t*)[BTRC_METAL(id<MTLBuffer>, pool->buffer) contents] + (size_t)first * sizeof(uint64_t), 0, (size_t)count * sizeof(uint64_t));
	return true;
}

static bool btrcMetalOcclusionPoolRead(BtrcGpuDevice* device, BtrcGpuOcclusionPool* pool, uint32_t first, uint32_t count, uint64_t* outSamples, BtrcGpuError* error) {
	(void)device;
	(void)error;
	memcpy(outSamples, (const uint8_t*)[BTRC_METAL(id<MTLBuffer>, pool->buffer) contents] + (size_t)first * sizeof(uint64_t), (size_t)count * sizeof(uint64_t));
	return true;
}

/* ------------------------------------------------------------------ */
/* Pipelines                                                           */
/* ------------------------------------------------------------------ */

static MTLDataType btrcMetalSpecializationType(uint32_t type) {
	switch (type) {
	case BTRC_GPU_SPECIALIZE_BOOL: return MTLDataTypeBool;
	case BTRC_GPU_SPECIALIZE_U8: return MTLDataTypeUChar;
	case BTRC_GPU_SPECIALIZE_I32: return MTLDataTypeInt;
	case BTRC_GPU_SPECIALIZE_U32: return MTLDataTypeUInt;
	case BTRC_GPU_SPECIALIZE_I64: return MTLDataTypeLong;
	case BTRC_GPU_SPECIALIZE_U64: return MTLDataTypeULong;
	case BTRC_GPU_SPECIALIZE_F32: return MTLDataTypeFloat;
	case BTRC_GPU_SPECIALIZE_F16: return MTLDataTypeHalf;
	case BTRC_GPU_SPECIALIZE_BF16:
		if (@available(macOS 14.0, iOS 17.0, *)) { return MTLDataTypeBFloat; }
		break;
	}
	return MTLDataTypeNone;
}

/* The shader's Metal function, +1, from its metallib payload when it has
 * one and from its MSL source otherwise. */
NS_RETURNS_RETAINED static id<MTLFunction> btrcMetalFunction(BtrcGpuDevice* device, const BtrcGpuShaderDescriptor* shader, BtrcGpuError* error) {
	if ((shader->requiredFeatures & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) != 0u &&
		(device->info.features & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) == 0u) {
		btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: shader '%s' needs texture atomics", shader->name);
		return nil;
	}
	const BtrcGpuShaderPayload* source = NULL;
	const BtrcGpuShaderPayload* compiled = NULL;
	for (uint32_t index = 0; index < shader->payloadCount; index++) {
		const BtrcGpuShaderPayload* payload = &shader->payloads[index];
		if (payload->format == BTRC_GPU_PAYLOAD_METALLIB && compiled == NULL) { compiled = payload; }
		if (payload->format == BTRC_GPU_PAYLOAD_MSL_SOURCE && source == NULL) { source = payload; }
	}
	if (source == NULL && compiled == NULL) {
		btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: shader '%s' has no MSL or metallib payload", shader->name);
		return nil;
	}
	id<MTLDevice> metal = BTRC_METAL(id<MTLDevice>, device->device);
	NSError* failure = nil;
	id<MTLLibrary> library = nil;
	const BtrcGpuShaderPayload* payload = compiled != NULL ? compiled : source;
	if (compiled != NULL) {
		dispatch_data_t data = dispatch_data_create(compiled->data, (size_t)compiled->size, NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
		library = [metal newLibraryWithData:data error:&failure];
		BTRC_METAL_DROP(data);
	} else {
		NSString* text = [NSString stringWithUTF8String:(const char*)source->data];
		MTLCompileOptions* options = [[MTLCompileOptions alloc] init];
		/* Only shaders using bfloat or texture atomics need MSL 3.1. */
		options.languageVersion = MTLLanguageVersion3_0;
		if ((shader->requiredFeatures & (BTRC_GPU_FEATURE_BFLOAT16 | BTRC_GPU_FEATURE_TEXTURE_ATOMIC)) != 0u) {
			if (@available(macOS 14.0, iOS 17.0, *)) { options.languageVersion = MTLLanguageVersion3_1; }
		}
		/* No contraction and no fast math: `a * b + c` is two rounded
		 * operations, as on every other backend. */
#if __MAC_OS_X_VERSION_MAX_ALLOWED >= 150000 || __IPHONE_OS_VERSION_MAX_ALLOWED >= 180000
		if (@available(macOS 15.0, iOS 18.0, *)) {
			options.mathMode = MTLMathModeSafe;
		} else
#endif
		{
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
			options.fastMathEnabled = NO;
#pragma clang diagnostic pop
		}
		library = text == nil ? nil : [metal newLibraryWithSource:text options:options error:&failure];
		BTRC_METAL_DROP(options);
	}
	if (library == nil) {
		btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: shader '%s' was rejected: %s", shader->name, btrcMetalReason(failure));
		return nil;
	}
	NSString* name = [NSString stringWithUTF8String:payload->entry];
	id<MTLFunction> function = nil;
	if (shader->specializationCount == 0u) {
		function = [library newFunctionWithName:name];
		if (function != nil && function.functionConstantsDictionary.count > 0u) {
			MTLFunctionConstantValues* constants = [[MTLFunctionConstantValues alloc] init];
			const uint64_t zero[2] = {0u, 0u};
			for (MTLFunctionConstant* fc in function.functionConstantsDictionary.allValues) {
				[constants setConstantValue:zero type:fc.type atIndex:fc.index];
			}
			BTRC_METAL_DROP(function);
			function = [library newFunctionWithName:name constantValues:constants error:&failure];
			BTRC_METAL_DROP(constants);
		}
	} else {
		MTLFunctionConstantValues* constants = [[MTLFunctionConstantValues alloc] init];
		for (uint32_t index = 0; index < shader->specializationCount; index++) {
			MTLDataType type = btrcMetalSpecializationType(shader->specializationTypes[index]);
			if (type == MTLDataTypeNone) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: shader '%s' uses an unsupported function constant type at index %u", shader->name, index);
				BTRC_METAL_DROP(constants);
				BTRC_METAL_DROP(library);
				return nil;
			}
			uint64_t bits = shader->specializationValues == NULL ? 0 : shader->specializationValues[index];
			[constants setConstantValue:&bits type:type atIndex:index];
		}
		function = [library newFunctionWithName:name constantValues:constants error:&failure];
		BTRC_METAL_DROP(constants);
	}
	BTRC_METAL_DROP(library);
	if (function == nil) {
		btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: shader '%s' has no entry '%s' in its payload: %s", shader->name, payload->entry, btrcMetalReason(failure));
	}
	return function;
}

static BtrcGpuPipeline* btrcMetalComputePipelineCreate(BtrcGpuDevice* device, const BtrcGpuShaderDescriptor* shader, BtrcGpuError* error) {
	@autoreleasepool {
		id<MTLFunction> function = btrcMetalFunction(device, shader, error);
		if (function == nil) { return NULL; }
		id<MTLDevice> metal = BTRC_METAL(id<MTLDevice>, device->device);
		NSError* failure = nil;
		id<MTLComputePipelineState> state = nil;
		if (@available(macOS 11.0, iOS 14.0, *)) {
			if (device->binaryArchive != NULL) {
				MTLComputePipelineDescriptor* desc = [[MTLComputePipelineDescriptor alloc] init];
				desc.computeFunction = function;
				id<MTLBinaryArchive> archive = BTRC_METAL(id<MTLBinaryArchive>, device->binaryArchive);
				desc.binaryArchives = @[archive];
				NSError* missError = nil;
				pthread_mutex_lock(&device->archiveLock);
				state = [metal newComputePipelineStateWithDescriptor:desc options:MTLPipelineOptionFailOnBinaryArchiveMiss reflection:nil error:&missError];
				pthread_mutex_unlock(&device->archiveLock);
				/* The slow path compiles without the shared archive. A second
				 * worker may already be adding functions under archiveLock. */
				desc.binaryArchives = @[];
				if (state == nil) {
					state = [metal newComputePipelineStateWithDescriptor:desc options:MTLPipelineOptionNone reflection:nil error:&failure];
					if (state != nil) {
						NSError* addError = nil;
						pthread_mutex_lock(&device->archiveLock);
						if (device->archiveAdded < BTRC_METAL_ARCHIVE_MAX_ADDS && [archive addComputePipelineFunctionsWithDescriptor:desc error:&addError]) {
							device->archiveAdded++;
							device->archiveDirty = true;
						}
						pthread_mutex_unlock(&device->archiveLock);
					}
				}
				BTRC_METAL_DROP(desc);
			}
		}
		if (state == nil && failure == nil) {
			state = [metal newComputePipelineStateWithFunction:function error:&failure];
		}
		BTRC_METAL_DROP(function);
		if (state == nil) {
			btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: no compute pipeline for '%s': %s", shader->name, btrcMetalReason(failure));
			return NULL;
		}
		uint64_t threads = (uint64_t)shader->workgroupSize[0] * shader->workgroupSize[1] * shader->workgroupSize[2];
		BtrcGpuPipeline* pipeline = NULL;
		if (threads > (uint64_t)state.maxTotalThreadsPerThreadgroup) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: '%s' has a workgroup of %llu threads and this kernel allows %lu",
				shader->name, (unsigned long long)threads, (unsigned long)state.maxTotalThreadsPerThreadgroup);
		} else if ((pipeline = calloc(1, sizeof *pipeline)) == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a pipeline record");
		} else {
			pipeline->state = btrcMetalHold(state);
			pipeline->shaders[0] = shader;
			pipeline->threadsPerGroup = MTLSizeMake(shader->workgroupSize[0], shader->workgroupSize[1], shader->workgroupSize[2]);
		}
		BTRC_METAL_DROP(state);
		return pipeline;
	}
}

static MTLBlendFactor btrcMetalBlendFactor(uint32_t factor) {
	switch (factor) {
	case BTRC_GPU_BLEND_FACTOR_ZERO: return MTLBlendFactorZero;
	case BTRC_GPU_BLEND_FACTOR_ONE: return MTLBlendFactorOne;
	case BTRC_GPU_BLEND_FACTOR_SRC_COLOR: return MTLBlendFactorSourceColor;
	case BTRC_GPU_BLEND_FACTOR_ONE_MINUS_SRC_COLOR: return MTLBlendFactorOneMinusSourceColor;
	case BTRC_GPU_BLEND_FACTOR_DST_COLOR: return MTLBlendFactorDestinationColor;
	case BTRC_GPU_BLEND_FACTOR_ONE_MINUS_DST_COLOR: return MTLBlendFactorOneMinusDestinationColor;
	case BTRC_GPU_BLEND_FACTOR_SRC_ALPHA: return MTLBlendFactorSourceAlpha;
	case BTRC_GPU_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA: return MTLBlendFactorOneMinusSourceAlpha;
	case BTRC_GPU_BLEND_FACTOR_DST_ALPHA: return MTLBlendFactorDestinationAlpha;
	case BTRC_GPU_BLEND_FACTOR_ONE_MINUS_DST_ALPHA: return MTLBlendFactorOneMinusDestinationAlpha;
	case BTRC_GPU_BLEND_FACTOR_CONSTANT_COLOR: return MTLBlendFactorBlendColor;
	case BTRC_GPU_BLEND_FACTOR_ONE_MINUS_CONSTANT_COLOR: return MTLBlendFactorOneMinusBlendColor;
	case BTRC_GPU_BLEND_FACTOR_CONSTANT_ALPHA: return MTLBlendFactorBlendAlpha;
	case BTRC_GPU_BLEND_FACTOR_ONE_MINUS_CONSTANT_ALPHA: return MTLBlendFactorOneMinusBlendAlpha;
	case BTRC_GPU_BLEND_FACTOR_SRC_ALPHA_SATURATE: return MTLBlendFactorSourceAlphaSaturated;
	default: return MTLBlendFactorOne;
	}
}

static MTLBlendOperation btrcMetalBlendOperation(uint32_t op) {
	switch (op) {
	case BTRC_GPU_BLEND_OP_SUBTRACT: return MTLBlendOperationSubtract;
	case BTRC_GPU_BLEND_OP_REVERSE_SUBTRACT: return MTLBlendOperationReverseSubtract;
	case BTRC_GPU_BLEND_OP_MIN: return MTLBlendOperationMin;
	case BTRC_GPU_BLEND_OP_MAX: return MTLBlendOperationMax;
	default: return MTLBlendOperationAdd;
	}
}

static MTLColorWriteMask btrcMetalColorWriteMask(uint32_t mask) {
	MTLColorWriteMask out = MTLColorWriteMaskNone;
	if ((mask & BTRC_GPU_COLOR_WRITE_R) != 0u) { out |= MTLColorWriteMaskRed; }
	if ((mask & BTRC_GPU_COLOR_WRITE_G) != 0u) { out |= MTLColorWriteMaskGreen; }
	if ((mask & BTRC_GPU_COLOR_WRITE_B) != 0u) { out |= MTLColorWriteMaskBlue; }
	if ((mask & BTRC_GPU_COLOR_WRITE_A) != 0u) { out |= MTLColorWriteMaskAlpha; }
	return out;
}

static void btrcMetalBlend(MTLRenderPipelineColorAttachmentDescriptor* attachment, const BtrcGpuRenderPipelineDescriptor* descriptor, uint32_t index) {
	if (descriptor->blendStates != NULL) {
		const BtrcGpuBlendState* state = &descriptor->blendStates[index];
		attachment.writeMask = btrcMetalColorWriteMask(state->colorWriteMask);
		if (state->blendEnable) {
			attachment.blendingEnabled = YES;
			attachment.sourceRGBBlendFactor = btrcMetalBlendFactor(state->srcColor);
			attachment.destinationRGBBlendFactor = btrcMetalBlendFactor(state->dstColor);
			attachment.rgbBlendOperation = btrcMetalBlendOperation(state->colorOp);
			attachment.sourceAlphaBlendFactor = btrcMetalBlendFactor(state->srcAlpha);
			attachment.destinationAlphaBlendFactor = btrcMetalBlendFactor(state->dstAlpha);
			attachment.alphaBlendOperation = btrcMetalBlendOperation(state->alphaOp);
		} else {
			attachment.blendingEnabled = NO;
		}
		return;
	}
	uint32_t blend = descriptor->blend[index];
	attachment.writeMask = MTLColorWriteMaskAll;
	if (blend == BTRC_GPU_BLEND_ALPHA || blend == BTRC_GPU_BLEND_PREMULTIPLIED || blend == BTRC_GPU_BLEND_ADDITIVE) {
		attachment.blendingEnabled = YES;
		attachment.rgbBlendOperation = MTLBlendOperationAdd;
		attachment.alphaBlendOperation = MTLBlendOperationAdd;
		attachment.sourceRGBBlendFactor = blend == BTRC_GPU_BLEND_ALPHA ? MTLBlendFactorSourceAlpha : MTLBlendFactorOne;
		attachment.sourceAlphaBlendFactor = MTLBlendFactorOne;
		MTLBlendFactor destination = blend == BTRC_GPU_BLEND_ADDITIVE ? MTLBlendFactorOne : MTLBlendFactorOneMinusSourceAlpha;
		attachment.destinationRGBBlendFactor = destination;
		attachment.destinationAlphaBlendFactor = destination;
	} else {
		attachment.blendingEnabled = NO;
	}
}

static void btrcMetalStencilFace(MTLStencilDescriptor* stencil, const BtrcGpuStencilFace* face, uint32_t readMask, uint32_t writeMask) {
	stencil.stencilCompareFunction = btrcMetalCompare(face->compare);
	stencil.stencilFailureOperation = btrcMetalStencilOperation(face->fail);
	stencil.depthFailureOperation = btrcMetalStencilOperation(face->depthFail);
	stencil.depthStencilPassOperation = btrcMetalStencilOperation(face->pass);
	stencil.readMask = readMask;
	stencil.writeMask = writeMask;
}

/* Both render pipelines use identical depth/stencil state and retirement. */
static BtrcGpuPipeline* btrcMetalRenderRecord(id<MTLDevice> metal, id<MTLRenderPipelineState> state, NSError* failure,
	const BtrcGpuRenderPipelineDescriptor* descriptor, const BtrcGpuShaderDescriptor* input,
	const BtrcGpuShaderDescriptor* object, BtrcGpuError* error) {
	MTLDepthStencilDescriptor* depth = [[MTLDepthStencilDescriptor alloc] init];
	if (btrcMetalHasDepth(descriptor->depthStencilFormat)) {
		depth.depthCompareFunction = btrcMetalCompare(descriptor->depthCompare);
		depth.depthWriteEnabled = descriptor->depthWrite;
	}
	if (descriptor->stencilEnabled && btrcMetalHasStencil(descriptor->depthStencilFormat)) {
		MTLStencilDescriptor* front = [[MTLStencilDescriptor alloc] init];
		MTLStencilDescriptor* back = [[MTLStencilDescriptor alloc] init];
		uint32_t backRead = descriptor->separateStencilMasks ? descriptor->stencilBackReadMask : descriptor->stencilReadMask;
		uint32_t backWrite = descriptor->separateStencilMasks ? descriptor->stencilBackWriteMask : descriptor->stencilWriteMask;
		btrcMetalStencilFace(front, &descriptor->stencilFront, descriptor->stencilReadMask, descriptor->stencilWriteMask);
		btrcMetalStencilFace(back, &descriptor->stencilBack, backRead, backWrite);
		depth.frontFaceStencil = front;
		depth.backFaceStencil = back;
		BTRC_METAL_DROP(front);
		BTRC_METAL_DROP(back);
	}
	id<MTLDepthStencilState> depthState = [metal newDepthStencilStateWithDescriptor:depth];

	BtrcGpuPipeline* record = NULL;
	if (state == nil) {
		btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: no render pipeline for '%s' and '%s': %s",
			input->name, descriptor->pixel != NULL ? descriptor->pixel->name : "<none>", btrcMetalReason(failure));
	} else if (depthState == nil || (record = calloc(1, sizeof *record)) == NULL) {
		btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a pipeline record");
	} else {
		record->state = btrcMetalHold(state);
		record->depthStencil = btrcMetalHold(depthState);
		record->shaders[0] = input;
		record->shaders[2] = object;
		record->shaders[1] = descriptor->pixel;
		record->primitive = btrcMetalPrimitive(descriptor->topology);
		record->cull = descriptor->cullMode == BTRC_GPU_CULL_FRONT ? MTLCullModeFront
			: descriptor->cullMode == BTRC_GPU_CULL_BACK ? MTLCullModeBack : MTLCullModeNone;
		/* Both sides judge winding as the triangle appears on the target. */
		record->winding = descriptor->frontFace == BTRC_GPU_FRONT_CLOCKWISE ? MTLWindingClockwise : MTLWindingCounterClockwise;
	}
	BTRC_METAL_DROP(depthState);
	BTRC_METAL_DROP(depth);
	BTRC_METAL_DROP(state);
	return record;
}

static bool btrcMetalGroupFits(const BtrcGpuShaderDescriptor* shader, NSUInteger maximum, BtrcGpuError* error) {
	uint64_t total = (uint64_t)shader->workgroupSize[0] * shader->workgroupSize[1] * shader->workgroupSize[2];
	if (total <= maximum) { return true; }
	btrcMetalFail(error, BTRC_GPU_INVALID_ARGUMENT, "Metal: '%s' needs %llu threads per group, the pipeline allows %lu",
		shader->name, (unsigned long long)total, (unsigned long)maximum);
	return false;
}

static BtrcGpuPipeline* btrcMetalRenderStagesCreate(BtrcGpuDevice* device, const BtrcGpuRenderPipelineDescriptor* descriptor,
	const BtrcGpuRenderStages* stages, BtrcGpuError* error) {
	if (@available(macOS 13.0, iOS 16.0, *)) {
		@autoreleasepool {
			if ((device->info.features & BTRC_GPU_FEATURE_MESH) == 0u || stages->mesh == NULL) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: this device does not offer the requested render stages");
				return NULL;
			}
			if (descriptor->pixel == NULL) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: rasterizing a mesh requires a fragment function");
				return NULL;
			}
			id<MTLDevice> metal = BTRC_METAL(id<MTLDevice>, device->device);
			id<MTLFunction> mesh = btrcMetalFunction(device, stages->mesh, error);
			if (mesh == nil) { return NULL; }
			id<MTLFunction> object = stages->object != NULL ? btrcMetalFunction(device, stages->object, error) : nil;
			if (stages->object != NULL && object == nil) {
				BTRC_METAL_DROP(mesh);
				return NULL;
			}
			id<MTLFunction> pixel = btrcMetalFunction(device, descriptor->pixel, error);
			if (pixel == nil) {
				BTRC_METAL_DROP(object);
				BTRC_METAL_DROP(mesh);
				return NULL;
			}
			if (mesh.functionType != MTLFunctionTypeMesh || pixel.functionType != MTLFunctionTypeFragment ||
				(object != nil && object.functionType != MTLFunctionTypeObject)) {
				btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: entry point type does not match the requested mesh pipeline stage");
				BTRC_METAL_DROP(pixel);
				BTRC_METAL_DROP(object);
				BTRC_METAL_DROP(mesh);
				return NULL;
			}
			MTLMeshRenderPipelineDescriptor* pipeline = [[MTLMeshRenderPipelineDescriptor alloc] init];
			if (descriptor->label != NULL) { pipeline.label = [NSString stringWithUTF8String:descriptor->label]; }
			pipeline.meshFunction = mesh;
			pipeline.objectFunction = object;
			pipeline.fragmentFunction = pixel;
			pipeline.rasterSampleCount = descriptor->sampleCount;
			for (uint32_t index = 0; index < descriptor->colorTargetCount; index++) {
				pipeline.colorAttachments[index].pixelFormat = btrcMetalPixelFormat(descriptor->colorFormats[index]);
				btrcMetalBlend(pipeline.colorAttachments[index], descriptor, index);
			}
			if (btrcMetalHasDepth(descriptor->depthStencilFormat)) {
				pipeline.depthAttachmentPixelFormat = btrcMetalPixelFormat(descriptor->depthStencilFormat);
			}
			if (btrcMetalHasStencil(descriptor->depthStencilFormat)) {
				pipeline.stencilAttachmentPixelFormat = btrcMetalPixelFormat(descriptor->depthStencilFormat);
			}
			NSError* failure = nil;
			id<MTLRenderPipelineState> state = [metal newRenderPipelineStateWithMeshDescriptor:pipeline
				options:MTLPipelineOptionNone reflection:nil error:&failure];
			BtrcGpuPipeline* record = NULL;
			if (state != nil && (!btrcMetalGroupFits(stages->mesh, state.maxTotalThreadsPerMeshThreadgroup, error)
				|| (object != nil && !btrcMetalGroupFits(stages->object, state.maxTotalThreadsPerObjectThreadgroup, error)))) {
				BTRC_METAL_DROP(state);
			} else {
				record = btrcMetalRenderRecord(metal, state, failure, descriptor, stages->mesh, stages->object, error);
			}
			BTRC_METAL_DROP(pipeline);
			BTRC_METAL_DROP(pixel);
			BTRC_METAL_DROP(object);
			BTRC_METAL_DROP(mesh);
			return record;
		}
	}
	btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: mesh pipelines require Metal 3");
	return NULL;
}

static BtrcGpuPipeline* btrcMetalRenderPipelineCreate(BtrcGpuDevice* device, const BtrcGpuRenderPipelineDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		id<MTLDevice> metal = BTRC_METAL(id<MTLDevice>, device->device);
		id<MTLFunction> vertex = btrcMetalFunction(device, descriptor->vertex, error);
		if (vertex == nil) { return NULL; }
		id<MTLFunction> pixel = descriptor->pixel != NULL ? btrcMetalFunction(device, descriptor->pixel, error) : nil;
		if (descriptor->pixel != NULL && pixel == nil) {
			BTRC_METAL_DROP(vertex);
			return NULL;
		}
		MTLRenderPipelineDescriptor* pipeline = [[MTLRenderPipelineDescriptor alloc] init];
		if (descriptor->label != NULL) { pipeline.label = [NSString stringWithUTF8String:descriptor->label]; }
		pipeline.vertexFunction = vertex;
		pipeline.fragmentFunction = pixel;
		pipeline.rasterSampleCount = descriptor->sampleCount == 0u ? 1u : descriptor->sampleCount;
		for (uint32_t index = 0; index < descriptor->colorTargetCount; index++) {
			pipeline.colorAttachments[index].pixelFormat = btrcMetalPixelFormat(descriptor->colorFormats[index]);
			btrcMetalBlend(pipeline.colorAttachments[index], descriptor, index);
		}
		if (btrcMetalHasDepth(descriptor->depthStencilFormat)) {
			pipeline.depthAttachmentPixelFormat = btrcMetalPixelFormat(descriptor->depthStencilFormat);
		}
		if (btrcMetalHasStencil(descriptor->depthStencilFormat)) {
			pipeline.stencilAttachmentPixelFormat = btrcMetalPixelFormat(descriptor->depthStencilFormat);
		}
		const BtrcGpuShaderDescriptor* shader = descriptor->vertex;
		if (shader->attributeCount > 0u) {
			MTLVertexDescriptor* layout = [MTLVertexDescriptor vertexDescriptor];
			for (uint32_t index = 0; index < shader->attributeCount; index++) {
				const BtrcGpuVertexAttribute* attribute = &shader->attributes[index];
				layout.attributes[attribute->location].format = btrcMetalVertexFormat(attribute->format);
				layout.attributes[attribute->location].offset = attribute->offset;
				layout.attributes[attribute->location].bufferIndex = BTRC_METAL_LAST_BUFFER_INDEX - attribute->buffer;
			}
			for (uint32_t index = 0; index < shader->vertexBufferCount; index++) {
				MTLVertexBufferLayoutDescriptor* buffer = layout.layouts[BTRC_METAL_LAST_BUFFER_INDEX - index];
				buffer.stride = shader->vertexBuffers[index].stride;
				buffer.stepFunction = shader->vertexBuffers[index].step == BTRC_GPU_STEP_INSTANCE
					? MTLVertexStepFunctionPerInstance
					: MTLVertexStepFunctionPerVertex;
				buffer.stepRate = 1;
			}
			pipeline.vertexDescriptor = layout;
		}
		NSError* failure = nil;
		id<MTLRenderPipelineState> state = nil;
		if (@available(macOS 11.0, iOS 14.0, *)) {
			if (device->binaryArchive != NULL) {
				id<MTLBinaryArchive> archive = BTRC_METAL(id<MTLBinaryArchive>, device->binaryArchive);
				pipeline.binaryArchives = @[archive];
				NSError* missError = nil;
				pthread_mutex_lock(&device->archiveLock);
				state = [metal newRenderPipelineStateWithDescriptor:pipeline options:MTLPipelineOptionFailOnBinaryArchiveMiss reflection:nil error:&missError];
				pthread_mutex_unlock(&device->archiveLock);
				/* The slow path compiles without the shared archive. A second
				 * worker may already be adding functions under archiveLock. */
				pipeline.binaryArchives = @[];
				if (state == nil) {
					state = [metal newRenderPipelineStateWithDescriptor:pipeline options:MTLPipelineOptionNone reflection:nil error:&failure];
					if (state != nil) {
						NSError* addError = nil;
						pthread_mutex_lock(&device->archiveLock);
						if (device->archiveAdded < BTRC_METAL_ARCHIVE_MAX_ADDS && [archive addRenderPipelineFunctionsWithDescriptor:pipeline error:&addError]) {
							device->archiveAdded++;
							device->archiveDirty = true;
						}
						pthread_mutex_unlock(&device->archiveLock);
					}
				}
			}
		}
		if (state == nil && failure == nil) {
			state = [metal newRenderPipelineStateWithDescriptor:pipeline error:&failure];
		}

		BtrcGpuPipeline* record = btrcMetalRenderRecord(metal, state, failure, descriptor, descriptor->vertex, NULL, error);
		BTRC_METAL_DROP(pipeline);
		BTRC_METAL_DROP(pixel);
		BTRC_METAL_DROP(vertex);
		return record;
	}
}

static char* btrcMetalCopyString(const char* text) {
	if (text == NULL) { return NULL; }
	size_t length = strlen(text) + 1u;
	char* copy = (char*)malloc(length);
	if (copy != NULL) { memcpy(copy, text, length); }
	return copy;
}

static void btrcMetalOwnedShaderFree(BtrcMetalOwnedShader* owned) {
	if (owned == NULL) { return; }
	if (owned->bindingNames != NULL) {
		for (uint32_t index = 0u; index < owned->bindingCount; index++) {
			free(owned->bindingNames[index]);
		}
		free(owned->bindingNames);
	}
	free(owned->bindings);
	free(owned->name);
	free(owned);
}

static BtrcMetalOwnedShader* btrcMetalOwnedShaderClone(const BtrcGpuShaderDescriptor* source) {
	if (source == NULL) { return NULL; }
	BtrcMetalOwnedShader* owned = (BtrcMetalOwnedShader*)calloc(1u, sizeof *owned);
	if (owned == NULL) { return NULL; }
	owned->descriptor = *source;
	owned->descriptor.name = NULL;
	owned->descriptor.payloads = NULL;
	owned->descriptor.payloadCount = 0u;
	owned->descriptor.bindings = NULL;
	owned->descriptor.bindingCount = 0u;
	owned->descriptor.attributes = NULL;
	owned->descriptor.attributeCount = 0u;
	owned->descriptor.vertexBuffers = NULL;
	owned->descriptor.vertexBufferCount = 0u;
	owned->descriptor.specializationTypes = NULL;
	owned->descriptor.specializationValues = NULL;
	owned->descriptor.specializationCount = 0u;
	if (source->name != NULL) {
		owned->name = btrcMetalCopyString(source->name);
		if (owned->name == NULL) {
			btrcMetalOwnedShaderFree(owned);
			return NULL;
		}
		owned->descriptor.name = owned->name;
	}
	if (source->bindingCount > 0u && source->bindings != NULL) {
		owned->bindings = (BtrcGpuBindingDescriptor*)calloc(source->bindingCount, sizeof *owned->bindings);
		owned->bindingNames = (char**)calloc(source->bindingCount, sizeof *owned->bindingNames);
		if (owned->bindings == NULL || owned->bindingNames == NULL) {
			btrcMetalOwnedShaderFree(owned);
			return NULL;
		}
		owned->bindingCount = source->bindingCount;
		for (uint32_t index = 0u; index < source->bindingCount; index++) {
			owned->bindings[index] = source->bindings[index];
			owned->bindings[index].name = NULL;
			if (source->bindings[index].name != NULL) {
				owned->bindingNames[index] = btrcMetalCopyString(source->bindings[index].name);
				if (owned->bindingNames[index] == NULL) {
					btrcMetalOwnedShaderFree(owned);
					return NULL;
				}
				owned->bindings[index].name = owned->bindingNames[index];
			}
		}
		owned->descriptor.bindings = owned->bindings;
		owned->descriptor.bindingCount = source->bindingCount;
	}
	return owned;
}

static void btrcMetalPipelineDestroy(BtrcGpuPipeline* pipeline) {
	if (pipeline == NULL) { return; }
	btrcMetalOwnedShaderFree(pipeline->ownedShader);
	btrcMetalRetire(pipeline->depthStencil, 0u);
	btrcMetalRetire(pipeline->state, 0u);
	free(pipeline);
}

/* ------------------------------------------------------------------ */
/* Batches: encoders                                                   */
/* ------------------------------------------------------------------ */

static void btrcMetalEndEncoders(BtrcGpuBatch* batch) {
	if (batch->compute != NULL) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->compute) endEncoding];
		btrcMetalUnhold(batch->compute);
		batch->compute = NULL;
	}
	if (batch->blit != NULL) {
		[BTRC_METAL(id<MTLBlitCommandEncoder>, batch->blit) endEncoding];
		btrcMetalUnhold(batch->blit);
		batch->blit = NULL;
	}
	if (batch->render != NULL) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) endEncoding];
		btrcMetalUnhold(batch->render);
		batch->render = NULL;
		batch->passWidth = 0u;
		batch->passHeight = 0u;
	}
}

/* Consecutive dispatches share one compute encoder. */
static id<MTLComputeCommandEncoder> btrcMetalComputeEncoder(BtrcGpuBatch* batch) {
	if (batch->compute == NULL) {
		btrcMetalEndEncoders(batch);
		batch->compute = btrcMetalHold([BTRC_METAL(id<MTLCommandBuffer>, batch->commands) computeCommandEncoder]);
	}
	return BTRC_METAL(id<MTLComputeCommandEncoder>, batch->compute);
}

/* Consecutive copies share one blit encoder. */
static id<MTLBlitCommandEncoder> btrcMetalBlitEncoder(BtrcGpuBatch* batch) {
	if (batch->blit == NULL) {
		btrcMetalEndEncoders(batch);
		batch->blit = btrcMetalHold([BTRC_METAL(id<MTLCommandBuffer>, batch->commands) blitCommandEncoder]);
	}
	return BTRC_METAL(id<MTLBlitCommandEncoder>, batch->blit);
}

/* A cleared batch record, from the free list when it has one. The record
 * keeps its render pass descriptor across uses. */
static BtrcGpuBatch* btrcMetalBatchTake(void) {
	pthread_mutex_lock(&gBtrcMetalPoolLock);
	BtrcGpuBatch* batch = gBtrcMetalFreeBatches;
	if (batch != NULL) {
		gBtrcMetalFreeBatches = batch->nextFree;
		gBtrcMetalFreeBatchCount--;
	}
	pthread_mutex_unlock(&gBtrcMetalPoolLock);
	if (batch == NULL) { return calloc(1, sizeof *batch); }
	void* passDescriptor = batch->passDescriptor;
	memset(batch, 0, sizeof *batch);
	batch->passDescriptor = passDescriptor;
	return batch;
}

static void btrcMetalBatchFree(BtrcGpuBatch* batch);

static BtrcGpuBatch* btrcMetalBatchBegin(BtrcGpuDevice* device, BtrcGpuError* error) {
	@autoreleasepool {
		id<MTLCommandBuffer> commands = [BTRC_METAL(id<MTLCommandQueue>, device->queue) commandBufferWithUnretainedReferences];
		BtrcGpuBatch* batch = commands == nil ? NULL : btrcMetalBatchTake();
		uint64_t serial = batch == NULL ? 0u : btrcMetalOpenBatch();
		if (serial == 0u) {
			if (batch != NULL) { btrcMetalBatchFree(batch); }
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot create a command buffer");
			return NULL;
		}
		atomic_fetch_add(&device->references, 1);
		batch->device = device;
		batch->serial = serial;
		batch->commands = btrcMetalHold(commands);
		return batch;
	}
}

static void btrcMetalBatchFree(BtrcGpuBatch* batch) {
	btrcMetalUnhold(batch->presentedDrawable);
	batch->presentedDrawable = NULL;
	if (batch->presentedSurface != NULL) {
		atomic_fetch_sub(&batch->presentedSurface->inFlight, 1);
		btrcMetalSurfaceRelease(batch->presentedSurface);
		batch->presentedSurface = NULL;
	}
	btrcMetalUnhold(batch->commands);
	batch->commands = NULL;
	if (batch->device != NULL) { btrcMetalDeviceRelease(batch->device); }
	batch->device = NULL;
	batch->serial = 0u;
	pthread_mutex_lock(&gBtrcMetalPoolLock);
	if (gBtrcMetalFreeBatchCount < BTRC_METAL_POOL_LIMIT) {
		batch->nextFree = gBtrcMetalFreeBatches;
		gBtrcMetalFreeBatches = batch;
		gBtrcMetalFreeBatchCount++;
		batch = NULL;
	}
	pthread_mutex_unlock(&gBtrcMetalPoolLock);
	if (batch == NULL) { return; }
	btrcMetalUnhold(batch->passDescriptor);
	free(batch);
}

static void btrcMetalBatchDiscard(BtrcGpuBatch* batch) {
	if (batch == NULL) { return; }
	@autoreleasepool {
		uint64_t serial = batch->serial;
		btrcMetalEndEncoders(batch);
		btrcMetalBatchFree(batch);
		btrcMetalCloseBatch(serial);
	}
}

/* Advances a monotonic GPUEndTime high-water mark without taking device->lock
 * and returns max(start, previous end) so overlapping batches are counted once. */
static double btrcMetalAdvanceGpuEnd(atomic_uint_least64_t* cell, double start, double end) {
	uint64_t oldBits = atomic_load_explicit(cell, memory_order_relaxed);
	for (;;) {
		double prev = 0.0;
		memcpy(&prev, &oldBits, sizeof prev);
		double begin = start > prev ? start : prev;
		if (!(end > prev)) { return begin; }
		uint64_t newBits = 0u;
		memcpy(&newBits, &end, sizeof newBits);
		if (atomic_compare_exchange_weak_explicit(cell, &oldBits, newBits, memory_order_relaxed, memory_order_relaxed)) {
			return begin;
		}
	}
}

/* Runs once per finished command buffer, on a Metal thread. */
static void btrcMetalFenceComplete(BtrcGpuFence* fence, id<MTLCommandBuffer> completed) {
	BtrcGpuDevice* device = fence->device;
	BtrcGpuSurface* presentedSurface = fence->presentedSurface;
	uint64_t serial = fence->serial;
	bool hadError = completed.status != MTLCommandBufferStatusCompleted;
	uint64_t gpuNs = BTRC_GPU_EXECUTION_UNAVAILABLE;
	if (@available(macOS 10.15, iOS 10.3, *)) {
		/* The GPU runs consecutive command buffers of a queue overlapped
		 * (one's vertex work beside the last one's pixels), so a buffer's
		 * own start-to-end span counts the overlap twice. Its time is the
		 * span after the previous buffer's end: the times then add up to
		 * how long the GPU was busy. */
		double start = (double)completed.GPUStartTime;
		double end = (double)completed.GPUEndTime;
		double begin = btrcMetalAdvanceGpuEnd(&device->lastGpuEndBits, start, end);
		if (!hadError && end >= begin && start > 0.0) { gpuNs = (uint64_t)((end - begin) * 1e9); }
	}
	/* Prefer the portable C11 bridge when registered so active dual
	 * bridges (C11 + legacy ObjC BtrcTelemetryMetalBridge) never double-count. */
	const BtrcGpuTelemetryHooks* c11Tel = btrcGpuTelemetryGet();
	const BtrcMetalTelemetryHooks* legacyTel = c11Tel == NULL ? btrcMetalActiveTelemetry() : NULL;
	if (c11Tel != NULL || legacyTel != NULL) {
		uint64_t allocBytes = (uint64_t)[BTRC_METAL(id<MTLDevice>, device->device) currentAllocatedSize];
		if (c11Tel != NULL) {
			btrcGpuTelemetryEmitExecution(gpuNs, hadError);
			btrcGpuTelemetryEmitMemory(allocBytes);
		} else {
			legacyTel->recordGpuExec(gpuNs == BTRC_GPU_EXECUTION_UNAVAILABLE ? -1.0 : (double)gpuNs / 1e6, hadError ? 1 : 0);
			legacyTel->recordAllocatedBytes(allocBytes);
		}
	}
	BtrcGpuFenceState nextState;
	if (!hadError) {
		atomic_store_explicit(&fence->gpuNs, gpuNs, memory_order_relaxed);
		nextState = BTRC_GPU_FENCE_SIGNALED;
	} else {
		NSError* failure = completed.error;
		BtrcGpuStatus status = BTRC_GPU_INTERNAL;
		if (failure != nil && failure.code == MTLCommandBufferErrorOutOfMemory) { status = BTRC_GPU_OUT_OF_MEMORY; }
#if TARGET_OS_OSX
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
		/* An external GPU was unplugged; it cannot happen on Apple silicon. */
		if (failure != nil && failure.code == MTLCommandBufferErrorDeviceRemoved) { status = BTRC_GPU_DEVICE_LOST; }
#pragma clang diagnostic pop
#endif
		btrcMetalFail(&fence->error, status, "Metal: the batch failed: %s", btrcMetalReason(failure));
		nextState = BTRC_GPU_FENCE_FAILED;
	}
	fence->device = NULL;
	fence->presentedSurface = NULL;
	atomic_store_explicit(&fence->state, (int)nextState, memory_order_seq_cst);
	if (atomic_load_explicit(&fence->waiters, memory_order_seq_cst) > 0u) {
		pthread_mutex_lock(&fence->lock);
		pthread_cond_broadcast(&fence->changed);
		pthread_mutex_unlock(&fence->lock);
	}
	btrcMetalFenceRelease(fence);
	if (presentedSurface != NULL) {
		atomic_fetch_sub(&presentedSurface->inFlight, 1);
		btrcMetalSurfaceRelease(presentedSurface);
	}
	btrcMetalCloseBatch(serial);
	uint64_t previous = atomic_fetch_sub_explicit(&device->pending, 1u, memory_order_seq_cst);
	if (previous == 1u && atomic_load_explicit(&device->idleWaiters, memory_order_seq_cst) > 0u) {
		pthread_mutex_lock(&device->lock);
		pthread_cond_broadcast(&device->idle);
		pthread_mutex_unlock(&device->lock);
	}
	btrcMetalDeviceRelease(device);
}

/* A pending fence record with one reference for the caller and one for the
 * completed handler, from the free list when it has one. */
static BtrcGpuFence* btrcMetalFenceTake(void) {
	pthread_mutex_lock(&gBtrcMetalPoolLock);
	BtrcGpuFence* fence = gBtrcMetalFreeFences;
	if (fence != NULL) {
		gBtrcMetalFreeFences = fence->nextFree;
		gBtrcMetalFreeFenceCount--;
	}
	pthread_mutex_unlock(&gBtrcMetalPoolLock);
	if (fence == NULL) {
		fence = calloc(1, sizeof *fence);
		if (fence == NULL) { return NULL; }
		pthread_mutex_init(&fence->lock, NULL);
		pthread_cond_init(&fence->changed, NULL);
		BtrcGpuFence* record = fence;
		void (^completion)(id<MTLCommandBuffer>) = [^(id<MTLCommandBuffer> completed) {
			btrcMetalFenceComplete(record, completed);
		} copy];
		fence->completion = btrcMetalHold(completion);
		BTRC_METAL_DROP(completion);
		if (fence->completion == NULL) {
			pthread_cond_destroy(&fence->changed);
			pthread_mutex_destroy(&fence->lock);
			free(fence);
			return NULL;
		}
	}
	atomic_init(&fence->references, 2);
	atomic_init(&fence->state, (int)BTRC_GPU_FENCE_PENDING);
	atomic_init(&fence->waiters, 0u);
	memset(&fence->error, 0, sizeof fence->error);
	atomic_store_explicit(&fence->gpuNs, BTRC_GPU_EXECUTION_UNAVAILABLE, memory_order_relaxed);
	fence->nextFree = NULL;
	return fence;
}

static BtrcGpuFence* btrcMetalBatchSubmit(BtrcGpuBatch* batch, BtrcGpuError* error) {
	@autoreleasepool {
		btrcMetalEndEncoders(batch);
		BtrcGpuFence* fence = btrcMetalFenceTake();
		if (fence == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a fence");
			uint64_t serial = batch->serial;
			btrcMetalBatchFree(batch);
			btrcMetalCloseBatch(serial);
			return NULL;
		}
		BtrcGpuDevice* device = batch->device;
		BtrcGpuSurface* presentedSurface = batch->presentedSurface;
		batch->presentedSurface = NULL;
		void* presentedDrawableRaw = batch->presentedDrawable;
		batch->presentedDrawable = NULL;
		atomic_fetch_add(&device->references, 1);
		atomic_fetch_add_explicit(&device->pending, 1u, memory_order_acq_rel);
		id<MTLCommandBuffer> commands = BTRC_METAL(id<MTLCommandBuffer>, batch->commands);
		if (presentedSurface != NULL && presentedDrawableRaw != NULL) {
			/* The iOS simulator's MTLDrawable declares no presented handler, so
			 * a simulator surface counts no unpresented drawables and is paced
			 * by its in-flight batches alone. */
#if !TARGET_OS_SIMULATOR
			if (@available(macOS 10.15.4, iOS 10.3, *)) {
				CAMetalLayer* layer = BTRC_METAL(CAMetalLayer*, presentedSurface->layer);
				if (layer != nil && layer.superlayer != nil && presentedSurface->presentedHandler != NULL) {
					atomic_fetch_add(&presentedSurface->references, 1);
					atomic_fetch_add(&presentedSurface->unpresented, 1);
					atomic_store(&presentedSurface->lastPresentNs, btrcMetalNow());
					id<CAMetalDrawable> drawable = BTRC_METAL(id<CAMetalDrawable>, presentedDrawableRaw);
					[drawable addPresentedHandler:BTRC_METAL(MTLDrawablePresentedHandler, presentedSurface->presentedHandler)];
				}
			}
#endif
			btrcMetalRetire(presentedDrawableRaw, batch->serial);
		}
		fence->device = device;
		fence->presentedSurface = presentedSurface;
		fence->serial = batch->serial;
		[commands addCompletedHandler:BTRC_METAL(MTLCommandBufferHandler, fence->completion)];
		[commands commit];
		btrcMetalBatchFree(batch);
		return fence;
	}
}

/* ------------------------------------------------------------------ */
/* Batches: binding a typed call's arguments                           */
/* ------------------------------------------------------------------ */

static void btrcMetalSetBuffer(BtrcGpuBatch* batch, int target, id<MTLBuffer> buffer, uint64_t offset, uint32_t index) {
	if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->compute) setBuffer:buffer offset:(NSUInteger)offset atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setVertexBuffer:buffer offset:(NSUInteger)offset atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render);
			if (target == BTRC_METAL_MESH) { [encoder setMeshBuffer:buffer offset:(NSUInteger)offset atIndex:index]; }
			else { [encoder setObjectBuffer:buffer offset:(NSUInteger)offset atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setFragmentBuffer:buffer offset:(NSUInteger)offset atIndex:index];
	}
}

static void btrcMetalSetBytes(BtrcGpuBatch* batch, int target, const void* bytes, uint32_t size, uint32_t index) {
	if (size > BTRC_METAL_INLINE_UNIFORM_LIMIT) {
		id<MTLBuffer> block = [BTRC_METAL(id<MTLDevice>, batch->device->device) newBufferWithBytes:bytes length:size
			options:MTLResourceStorageModeShared];
		btrcMetalSetBuffer(batch, target, block, 0u, index);
		btrcMetalRetire(btrcMetalHold(block), batch->serial);
		BTRC_METAL_DROP(block);
	} else if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->compute) setBytes:bytes length:size atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setVertexBytes:bytes length:size atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render);
			if (target == BTRC_METAL_MESH) { [encoder setMeshBytes:bytes length:size atIndex:index]; }
			else { [encoder setObjectBytes:bytes length:size atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setFragmentBytes:bytes length:size atIndex:index];
	}
}

static void btrcMetalSetTexture(BtrcGpuBatch* batch, int target, id<MTLTexture> texture, uint32_t index) {
	if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->compute) setTexture:texture atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setVertexTexture:texture atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render);
			if (target == BTRC_METAL_MESH) { [encoder setMeshTexture:texture atIndex:index]; }
			else { [encoder setObjectTexture:texture atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setFragmentTexture:texture atIndex:index];
	}
}

static void btrcMetalSetSampler(BtrcGpuBatch* batch, int target, id<MTLSamplerState> sampler, uint32_t index) {
	if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->compute) setSamplerState:sampler atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setVertexSamplerState:sampler atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render);
			if (target == BTRC_METAL_MESH) { [encoder setMeshSamplerState:sampler atIndex:index]; }
			else { [encoder setObjectSamplerState:sampler atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setFragmentSamplerState:sampler atIndex:index];
	}
}

static const BtrcGpuBindingDescriptor* btrcMetalBinding(const BtrcGpuShaderDescriptor* shader, const BtrcGpuBoundResource* resource) {
	const BtrcGpuBindingDescriptor* fallback = NULL;
	for (uint32_t index = 0; index < shader->bindingCount; index++) {
		const BtrcGpuBindingDescriptor* binding = &shader->bindings[index];
		if (binding->slot != resource->slot || binding->kind == BTRC_GPU_BINDING_UNIFORM_BLOCK) { continue; }
		if (resource->buffer != NULL && binding->kind == BTRC_GPU_BINDING_BUFFER) { return binding; }
		if (resource->texture != NULL && (binding->kind == BTRC_GPU_BINDING_TEXTURE || binding->kind == BTRC_GPU_BINDING_STORAGE_TEXTURE || binding->kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE)) { return binding; }
		if (resource->sampler != NULL && resource->texture == NULL && binding->kind == BTRC_GPU_BINDING_SAMPLER) { return binding; }
		if (fallback == NULL) { fallback = binding; }
	}
	return fallback;
}

/* Binds one stage of a typed call: its uniform block image and every
 * resource the arguments name for that stage. */
static void btrcMetalBind(BtrcGpuBatch* batch, int target, const BtrcGpuShaderDescriptor* shader, const void* uniforms,
	const BtrcGpuArguments* arguments) {
	if (shader->uniformSize > 0u && uniforms != NULL) {
		for (uint32_t index = 0; index < shader->bindingCount; index++) {
			if (shader->bindings[index].kind == BTRC_GPU_BINDING_UNIFORM_BLOCK) {
				btrcMetalSetBytes(batch, target, uniforms, shader->uniformSize, shader->bindings[index].slot);
			}
		}
	}
	for (uint32_t index = 0; index < arguments->resourceCount; index++) {
		const BtrcGpuBoundResource* resource = &arguments->resources[index];
		if (resource->stage != shader->stage) { continue; }
		const BtrcGpuBindingDescriptor* binding = btrcMetalBinding(shader, resource);
		if (binding == NULL) { continue; }
		if (binding->kind == BTRC_GPU_BINDING_BUFFER) {
			btrcMetalSetBuffer(batch, target, BTRC_METAL(id<MTLBuffer>, resource->buffer->buffer), resource->offset, resource->slot);
		} else if (binding->kind == BTRC_GPU_BINDING_SAMPLER) {
			btrcMetalSetSampler(batch, target, BTRC_METAL(id<MTLSamplerState>, resource->sampler->sampler), resource->slot);
		} else if (binding->kind != BTRC_GPU_BINDING_UNIFORM_BLOCK) {
			btrcMetalSetTexture(batch, target, BTRC_METAL(id<MTLTexture>, resource->texture->texture), resource->slot);
			if (binding->kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE) {
				void* sampler = resource->sampler != NULL ? resource->sampler->sampler : batch->device->defaultSampler;
				btrcMetalSetSampler(batch, target, BTRC_METAL(id<MTLSamplerState>, sampler), resource->slot + 1u);
			}
		}
	}
}

/* ------------------------------------------------------------------ */
/* Batches: compute and copies                                         */
/* ------------------------------------------------------------------ */

static bool btrcMetalBatchDispatch(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, uint32_t x,
	uint32_t y, uint32_t z, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		id<MTLComputeCommandEncoder> encoder = btrcMetalComputeEncoder(batch);
		[encoder setComputePipelineState:BTRC_METAL(id<MTLComputePipelineState>, pipeline->state)];
		btrcMetalBind(batch, BTRC_METAL_COMPUTE, pipeline->shaders[0], arguments->uniforms[0], arguments);
		[encoder dispatchThreadgroups:MTLSizeMake(x, y, z) threadsPerThreadgroup:pipeline->threadsPerGroup];
		return true;
	}
}

static bool btrcMetalBatchDispatchIndirect(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments,
	BtrcGpuBuffer* indirect, uint64_t offset, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		id<MTLComputeCommandEncoder> encoder = btrcMetalComputeEncoder(batch);
		[encoder setComputePipelineState:BTRC_METAL(id<MTLComputePipelineState>, pipeline->state)];
		btrcMetalBind(batch, BTRC_METAL_COMPUTE, pipeline->shaders[0], arguments->uniforms[0], arguments);
		[encoder dispatchThreadgroupsWithIndirectBuffer:BTRC_METAL(id<MTLBuffer>, indirect->buffer)
			indirectBufferOffset:(NSUInteger)offset threadsPerThreadgroup:pipeline->threadsPerGroup];
		return true;
	}
}

static bool btrcMetalBatchCopyBuffer(BtrcGpuBatch* batch, BtrcGpuBuffer* source, uint64_t sourceOffset, BtrcGpuBuffer* destination,
	uint64_t destinationOffset, uint64_t size, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		[btrcMetalBlitEncoder(batch) copyFromBuffer:BTRC_METAL(id<MTLBuffer>, source->buffer) sourceOffset:(NSUInteger)sourceOffset
			toBuffer:BTRC_METAL(id<MTLBuffer>, destination->buffer) destinationOffset:(NSUInteger)destinationOffset
			size:(NSUInteger)size];
		return true;
	}
}

/* A region's `z` and `depth` count array layers on an array texture and
 * slices on a 3D one. Metal copies one array layer per call. */
static bool btrcMetalIs3D(id<MTLTexture> texture) { return texture.textureType == MTLTextureType3D; }

static bool btrcMetalBatchCopyTexture(BtrcGpuBatch* batch, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination,
	BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		id<MTLBlitCommandEncoder> encoder = btrcMetalBlitEncoder(batch);
		id<MTLTexture> from = BTRC_METAL(id<MTLTexture>, source->texture->texture);
		id<MTLTexture> to = BTRC_METAL(id<MTLTexture>, destination->texture->texture);
		bool volume = btrcMetalIs3D(from) && btrcMetalIs3D(to);
		uint32_t copies = volume ? 1u : source->depth;
		for (uint32_t index = 0; index < copies; index++) {
			uint32_t fromSlice = btrcMetalIs3D(from) ? 0u : source->z + index;
			uint32_t toSlice = btrcMetalIs3D(to) ? 0u : destination->z + index;
			MTLOrigin fromOrigin = MTLOriginMake(source->x, source->y, btrcMetalIs3D(from) ? source->z + (volume ? 0u : index) : 0u);
			MTLOrigin toOrigin = MTLOriginMake(destination->x, destination->y, btrcMetalIs3D(to) ? destination->z + (volume ? 0u : index) : 0u);
			[encoder copyFromTexture:from sourceSlice:fromSlice sourceLevel:source->mipLevel sourceOrigin:fromOrigin
				sourceSize:MTLSizeMake(source->width, source->height, volume ? source->depth : 1u) toTexture:to
				destinationSlice:toSlice destinationLevel:destination->mipLevel destinationOrigin:toOrigin];
		}
		return true;
	}
}

static uint64_t btrcMetalBytesPerImage(const BtrcGpuTexelLayout* layout, uint32_t height) {
	return (uint64_t)layout->bytesPerRow * (layout->rowsPerImage == 0u ? height : layout->rowsPerImage);
}

static MTLBlitOption btrcMetalBlitOptions(const BtrcGpuTextureRegion* region) {
	if (!btrcMetalHasStencil(region->texture->format)) { return MTLBlitOptionNone; }
	return region->aspect == BTRC_GPU_ASPECT_STENCIL
		? MTLBlitOptionStencilFromDepthStencil
		: MTLBlitOptionDepthFromDepthStencil;
}

static bool btrcMetalIs1D(id<MTLTexture> texture) {
	return texture.textureType == MTLTextureType1D || texture.textureType == MTLTextureType1DArray;
}

static bool btrcMetalBatchCopyBufferToTexture(BtrcGpuBatch* batch, BtrcGpuBuffer* source, const BtrcGpuTexelLayout* layout,
	const BtrcGpuTextureRegion* destination, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		id<MTLBlitCommandEncoder> encoder = btrcMetalBlitEncoder(batch);
		id<MTLTexture> to = BTRC_METAL(id<MTLTexture>, destination->texture->texture);
		bool volume = btrcMetalIs3D(to);
		bool is1D = btrcMetalIs1D(to);
		uint64_t image = btrcMetalBytesPerImage(layout, destination->height);
		uint32_t copies = volume ? 1u : destination->depth;
		NSUInteger rowStride = is1D ? 0u : (NSUInteger)layout->bytesPerRow;
		NSUInteger imageStride = is1D ? 0u : (NSUInteger)image;
		for (uint32_t index = 0; index < copies; index++) {
			[encoder copyFromBuffer:BTRC_METAL(id<MTLBuffer>, source->buffer) sourceOffset:(NSUInteger)(layout->offset + image * index)
				sourceBytesPerRow:rowStride sourceBytesPerImage:imageStride
				sourceSize:MTLSizeMake(destination->width, destination->height, volume ? destination->depth : 1u) toTexture:to
				destinationSlice:volume ? 0u : destination->z + index destinationLevel:destination->mipLevel
				destinationOrigin:MTLOriginMake(destination->x, destination->y, volume ? destination->z : 0u)
				options:btrcMetalBlitOptions(destination)];
		}
		return true;
	}
}

static bool btrcMetalBatchCopyTextureToBuffer(BtrcGpuBatch* batch, const BtrcGpuTextureRegion* source, BtrcGpuBuffer* destination,
	const BtrcGpuTexelLayout* layout, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		id<MTLBlitCommandEncoder> encoder = btrcMetalBlitEncoder(batch);
		id<MTLTexture> from = BTRC_METAL(id<MTLTexture>, source->texture->texture);
		bool volume = btrcMetalIs3D(from);
		bool is1D = btrcMetalIs1D(from);
		uint64_t image = btrcMetalBytesPerImage(layout, source->height);
		uint32_t copies = volume ? 1u : source->depth;
		NSUInteger rowStride = is1D ? 0u : (NSUInteger)layout->bytesPerRow;
		NSUInteger imageStride = is1D ? 0u : (NSUInteger)image;
		for (uint32_t index = 0; index < copies; index++) {
			[encoder copyFromTexture:from sourceSlice:volume ? 0u : source->z + index sourceLevel:source->mipLevel
				sourceOrigin:MTLOriginMake(source->x, source->y, volume ? source->z : 0u)
				sourceSize:MTLSizeMake(source->width, source->height, volume ? source->depth : 1u)
				toBuffer:BTRC_METAL(id<MTLBuffer>, destination->buffer) destinationOffset:(NSUInteger)(layout->offset + image * index)
				destinationBytesPerRow:rowStride destinationBytesPerImage:imageStride
				options:btrcMetalBlitOptions(source)];
		}
		return true;
	}
}

static bool btrcMetalBatchGenerateMipmaps(BtrcGpuBatch* batch, BtrcGpuTexture* texture, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		[btrcMetalBlitEncoder(batch) generateMipmapsForTexture:BTRC_METAL(id<MTLTexture>, texture->texture)];
		return true;
	}
}

static bool btrcMetalBatchTextureShare(BtrcGpuBatch* batch, BtrcGpuTexture* texture, bool release, BtrcGpuError* error) {
	/* Ending any active encoder orders prior writes before command-buffer
	 * completion. IOSurface-backed textures use MTLStorageModeShared and are
	 * coherent across Metal and external display consumers at batch completion. */
	(void)texture;
	(void)release;
	(void)error;
	btrcMetalEndEncoders(batch);
	return true;
}

/* ------------------------------------------------------------------ */
/* Batches: render passes                                              */
/* ------------------------------------------------------------------ */

static void btrcMetalAttach(MTLRenderPassAttachmentDescriptor* attachment, const BtrcGpuTexture* texture, uint32_t layer, uint32_t mipLevel) {
	id<MTLTexture> target = BTRC_METAL(id<MTLTexture>, texture->texture);
	attachment.texture = target;
	attachment.level = mipLevel;
	/* Both are set: a batch reuses its descriptor across passes. */
	if (btrcMetalIs3D(target)) {
		attachment.slice = 0u;
		attachment.depthPlane = layer;
	} else {
		attachment.slice = layer;
		attachment.depthPlane = 0u;
	}
}

static bool btrcMetalBatchRenderBegin(BtrcGpuBatch* batch, const BtrcGpuRenderPassDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		btrcMetalEndEncoders(batch);
		if (batch->passDescriptor == NULL) { batch->passDescriptor = btrcMetalHold([MTLRenderPassDescriptor renderPassDescriptor]); }
		MTLRenderPassDescriptor* pass = BTRC_METAL(MTLRenderPassDescriptor*, batch->passDescriptor);
		/* The descriptor is reused: clear what the last pass attached. */
		for (uint32_t index = 0; index < BTRC_GPU_MAX_COLOR_TARGETS; index++) {
			MTLRenderPassColorAttachmentDescriptor* stale = pass.colorAttachments[index];
			if (stale.texture == nil && stale.resolveTexture == nil) { continue; }
			stale.texture = nil;
			stale.resolveTexture = nil;
		}
		pass.depthAttachment.texture = nil;
		pass.stencilAttachment.texture = nil;
		pass.visibilityResultBuffer = descriptor->occlusionPool != NULL
			? BTRC_METAL(id<MTLBuffer>, descriptor->occlusionPool->buffer)
			: nil;
		for (uint32_t index = 0; index < descriptor->colorCount; index++) {
			const BtrcGpuColorAttachment* color = &descriptor->colors[index];
			MTLRenderPassColorAttachmentDescriptor* attachment = pass.colorAttachments[index];
			btrcMetalAttach(attachment, color->texture, color->layer, color->mipLevel);
			attachment.loadAction = btrcMetalLoad(color->load);
			attachment.clearColor = MTLClearColorMake(color->clear[0], color->clear[1], color->clear[2], color->clear[3]);
			bool keep = color->store == BTRC_GPU_STORE_KEEP;
			attachment.resolveTexture = nil;
			if (color->resolve != NULL) {
				attachment.resolveTexture = BTRC_METAL(id<MTLTexture>, color->resolve->texture);
				attachment.storeAction = keep ? MTLStoreActionStoreAndMultisampleResolve : MTLStoreActionMultisampleResolve;
			} else {
				attachment.storeAction = keep ? MTLStoreActionStore : MTLStoreActionDontCare;
			}
		}
		const BtrcGpuDepthStencilAttachment* depth = &descriptor->depthStencil;
		if (depth->texture != NULL) {
			btrcMetalAttach(pass.depthAttachment, depth->texture, 0u, 0u);
			pass.depthAttachment.loadAction = btrcMetalLoad(depth->depthLoad);
			pass.depthAttachment.storeAction = depth->depthStore == BTRC_GPU_STORE_KEEP ? MTLStoreActionStore : MTLStoreActionDontCare;
			pass.depthAttachment.clearDepth = depth->clearDepth;
			if (btrcMetalHasStencil(depth->texture->format)) {
				btrcMetalAttach(pass.stencilAttachment, depth->texture, 0u, 0u);
				pass.stencilAttachment.loadAction = btrcMetalLoad(depth->stencilLoad);
				pass.stencilAttachment.storeAction = depth->stencilStore == BTRC_GPU_STORE_KEEP ? MTLStoreActionStore : MTLStoreActionDontCare;
				pass.stencilAttachment.clearStencil = depth->clearStencil;
			}
		}
		id<MTLRenderCommandEncoder> encoder = [BTRC_METAL(id<MTLCommandBuffer>, batch->commands) renderCommandEncoderWithDescriptor:pass];
		if (encoder == nil) {
			btrcMetalFail(error, BTRC_GPU_INTERNAL, "Metal: cannot begin the render pass");
			return false;
		}
		batch->render = btrcMetalHold(encoder);
		batch->indexBuffer = NULL;
		batch->indexOffset = 0u;
		batch->indexType = MTLIndexTypeUInt32;
		uint32_t passWidth = 0u;
		uint32_t passHeight = 0u;
		if (descriptor->colorCount > 0u) {
			id<MTLTexture> target = BTRC_METAL(id<MTLTexture>, descriptor->colors[0].texture->texture);
			uint32_t level = descriptor->colors[0].mipLevel;
			passWidth = level >= 32u ? 1u : ((uint32_t)target.width >> level);
			passHeight = level >= 32u ? 1u : ((uint32_t)target.height >> level);
		} else if (depth->texture != NULL) {
			id<MTLTexture> target = BTRC_METAL(id<MTLTexture>, depth->texture->texture);
			passWidth = (uint32_t)target.width;
			passHeight = (uint32_t)target.height;
		}
		batch->passWidth = passWidth > 0u ? passWidth : 1u;
		batch->passHeight = passHeight > 0u ? passHeight : 1u;
		return true;
	}
}

static void btrcMetalBatchRenderEnd(BtrcGpuBatch* batch) {
	@autoreleasepool {
		btrcMetalEndEncoders(batch);
		if (batch->passDescriptor != NULL) {
			BTRC_METAL(MTLRenderPassDescriptor*, batch->passDescriptor).visibilityResultBuffer = nil;
		}
		batch->indexBuffer = NULL;
		batch->passWidth = 0u;
		batch->passHeight = 0u;
	}
}

static bool btrcMetalBatchOcclusionReset(BtrcGpuBatch* batch, BtrcGpuOcclusionPool* pool, uint32_t first, uint32_t count, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		[btrcMetalBlitEncoder(batch) fillBuffer:BTRC_METAL(id<MTLBuffer>, pool->buffer)
			range:NSMakeRange((NSUInteger)first * sizeof(uint64_t), (NSUInteger)count * sizeof(uint64_t))
			value:0u];
		return true;
	}
}

static bool btrcMetalBatchOcclusionBegin(BtrcGpuBatch* batch, BtrcGpuOcclusionPool* pool, uint32_t slot, bool precise, BtrcGpuError* error) {
	(void)pool;
	(void)error;
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render)
		setVisibilityResultMode:(precise ? MTLVisibilityResultModeCounting : MTLVisibilityResultModeBoolean)
		offset:(NSUInteger)slot * sizeof(uint64_t)];
	return true;
}

static bool btrcMetalBatchOcclusionEnd(BtrcGpuBatch* batch, BtrcGpuOcclusionPool* pool, uint32_t slot, BtrcGpuError* error) {
	(void)pool;
	(void)slot;
	(void)error;
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render)
		setVisibilityResultMode:MTLVisibilityResultModeDisabled
		offset:0u];
	return true;
}

static void btrcMetalBatchSetViewport(BtrcGpuBatch* batch, float x, float y, float width, float height, float minDepth, float maxDepth) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setViewport:(MTLViewport){x, y, width, height, minDepth, maxDepth}];
}

static void btrcMetalBatchSetScissor(BtrcGpuBatch* batch, uint32_t x, uint32_t y, uint32_t width, uint32_t height) {
	if (batch->passWidth > 0u && batch->passHeight > 0u) {
		if (x >= batch->passWidth || y >= batch->passHeight) {
			x = 0u;
			y = 0u;
			width = 0u;
			height = 0u;
		} else {
			uint32_t maxWidth = batch->passWidth - x;
			uint32_t maxHeight = batch->passHeight - y;
			if (width > maxWidth) { width = maxWidth; }
			if (height > maxHeight) { height = maxHeight; }
		}
	}
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setScissorRect:(MTLScissorRect){x, y, width, height}];
}

static void btrcMetalBatchSetStencilReference(BtrcGpuBatch* batch, uint32_t reference) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setStencilReferenceValue:reference];
}

static void btrcMetalBatchSetStencilReferenceSeparate(BtrcGpuBatch* batch, uint32_t frontReference, uint32_t backReference) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setStencilFrontReferenceValue:frontReference backReferenceValue:backReference];
}

static void btrcMetalBatchSetBlendConstants(BtrcGpuBatch* batch, float r, float g, float b, float a) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setBlendColorRed:r green:g blue:b alpha:a];
}

static void btrcMetalBatchSetVertexBuffer(BtrcGpuBatch* batch, uint32_t index, BtrcGpuBuffer* buffer, uint64_t offset) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render) setVertexBuffer:BTRC_METAL(id<MTLBuffer>, buffer->buffer)
		offset:(NSUInteger)offset atIndex:BTRC_METAL_LAST_BUFFER_INDEX - index];
}

static void btrcMetalBatchSetIndexBuffer(BtrcGpuBatch* batch, BtrcGpuBuffer* buffer, uint32_t format, uint64_t offset) {
	batch->indexBuffer = buffer->buffer;
	batch->indexType = format == BTRC_GPU_INDEX_UINT16 ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32;
	batch->indexOffset = offset;
}

/* Apply fixed-function state and bind each active stage. */
static id<MTLRenderCommandEncoder> btrcMetalPrepareDraw(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments) {
	id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->render);
	[encoder setRenderPipelineState:BTRC_METAL(id<MTLRenderPipelineState>, pipeline->state)];
	[encoder setDepthStencilState:BTRC_METAL(id<MTLDepthStencilState>, pipeline->depthStencil)];
	[encoder setCullMode:pipeline->cull];
	[encoder setFrontFacingWinding:pipeline->winding];
	int target = pipeline->shaders[0]->stage == BTRC_GPU_STAGE_MESH ? BTRC_METAL_MESH : BTRC_METAL_VERTEX;
	btrcMetalBind(batch, target, pipeline->shaders[0], arguments->uniforms[0], arguments);
	if (pipeline->shaders[2] != NULL) {
		const BtrcGpuRenderStageArguments* extended = (const BtrcGpuRenderStageArguments*)(const void*)arguments;
		btrcMetalBind(batch, BTRC_METAL_OBJECT, pipeline->shaders[2], extended->uniforms, arguments);
	}
	if (pipeline->shaders[1] != NULL) {
		btrcMetalBind(batch, BTRC_METAL_PIXEL, pipeline->shaders[1], arguments->uniforms[1], arguments);
	}
	return encoder;
}

static MTLSize btrcMetalThreadgroupSize(const BtrcGpuShaderDescriptor* shader) {
	if (shader == NULL) { return MTLSizeMake(1, 1, 1); }
	return MTLSizeMake(shader->workgroupSize[0], shader->workgroupSize[1], shader->workgroupSize[2]);
}

static bool btrcMetalBatchDrawMesh(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments,
	uint32_t x, uint32_t y, uint32_t z, BtrcGpuError* error) {
	if (@available(macOS 13.0, iOS 16.0, *)) {
		@autoreleasepool {
			id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
			[encoder drawMeshThreadgroups:MTLSizeMake(x, y, z)
				threadsPerObjectThreadgroup:btrcMetalThreadgroupSize(pipeline->shaders[2])
				threadsPerMeshThreadgroup:btrcMetalThreadgroupSize(pipeline->shaders[0])];
			return true;
		}
	}
	btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: mesh draws require Metal 3");
	return false;
}

static bool btrcMetalBatchDrawMeshIndirect(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments,
	BtrcGpuBuffer* indirect, uint64_t offset, uint32_t drawCount, uint32_t stride, BtrcGpuError* error) {
	if (@available(macOS 13.0, iOS 16.0, *)) {
		@autoreleasepool {
			id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
			id<MTLBuffer> records = BTRC_METAL(id<MTLBuffer>, indirect->buffer);
			MTLSize objectSize = btrcMetalThreadgroupSize(pipeline->shaders[2]);
			MTLSize meshSize = btrcMetalThreadgroupSize(pipeline->shaders[0]);
			for (uint32_t i = 0u; i < drawCount; i++) {
				[encoder drawMeshThreadgroupsWithIndirectBuffer:records
					indirectBufferOffset:(NSUInteger)(offset + (uint64_t)i * stride)
					threadsPerObjectThreadgroup:objectSize
					threadsPerMeshThreadgroup:meshSize];
			}
			return true;
		}
	}
	btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: indirect mesh draws require Metal 3");
	return false;
}

static bool btrcMetalBatchDraw(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, uint32_t vertexCount,
	uint32_t instanceCount, uint32_t firstVertex, uint32_t firstInstance, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
		[encoder drawPrimitives:pipeline->primitive vertexStart:firstVertex vertexCount:vertexCount instanceCount:instanceCount
			baseInstance:firstInstance];
		return true;
	}
}

static NSUInteger btrcMetalIndexSize(MTLIndexType type) { return type == MTLIndexTypeUInt16 ? 2u : 4u; }

static bool btrcMetalBatchDrawIndexed(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, uint32_t indexCount,
	uint32_t instanceCount, uint32_t firstIndex, int32_t baseVertex, uint32_t firstInstance, BtrcGpuError* error) {
	@autoreleasepool {
		if (batch->indexBuffer == NULL) {
			btrcMetalFail(error, BTRC_GPU_INVALID_ARGUMENT, "Metal: an indexed draw needs an index buffer");
			return false;
		}
		id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
		[encoder drawIndexedPrimitives:pipeline->primitive indexCount:indexCount indexType:batch->indexType
			indexBuffer:BTRC_METAL(id<MTLBuffer>, batch->indexBuffer)
			indexBufferOffset:(NSUInteger)batch->indexOffset + firstIndex * btrcMetalIndexSize(batch->indexType)
			instanceCount:instanceCount baseVertex:baseVertex baseInstance:firstInstance];
		return true;
	}
}

/* The header's indirect records are Metal's own: MTLDrawPrimitivesIndirectArguments
 * and MTLDrawIndexedPrimitivesIndirectArguments have the same words in the
 * same order. */
static bool btrcMetalBatchDrawIndirect(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments,
	BtrcGpuBuffer* indirect, uint64_t offset, uint32_t drawCount, uint32_t stride, bool indexed, BtrcGpuError* error) {
	@autoreleasepool {
		if (indexed && batch->indexBuffer == NULL) {
			btrcMetalFail(error, BTRC_GPU_INVALID_ARGUMENT, "Metal: an indexed draw needs an index buffer");
			return false;
		}
		id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
		id<MTLBuffer> records = BTRC_METAL(id<MTLBuffer>, indirect->buffer);
		for (uint32_t index = 0; index < drawCount; index++) {
			NSUInteger at = (NSUInteger)(offset + (uint64_t)index * stride);
			if (indexed) {
				[encoder drawIndexedPrimitives:pipeline->primitive indexType:batch->indexType
					indexBuffer:BTRC_METAL(id<MTLBuffer>, batch->indexBuffer) indexBufferOffset:(NSUInteger)batch->indexOffset
					indirectBuffer:records indirectBufferOffset:at];
			} else {
				[encoder drawPrimitives:pipeline->primitive indirectBuffer:records indirectBufferOffset:at];
			}
		}
		return true;
	}
}

/* ------------------------------------------------------------------ */
/* Fences                                                              */
/* ------------------------------------------------------------------ */

static BtrcGpuFenceState btrcMetalFenceState(BtrcGpuFence* fence) {
	return (BtrcGpuFenceState)atomic_load_explicit(&fence->state, memory_order_acquire);
}

static BtrcGpuFenceState btrcMetalFenceWait(BtrcGpuFence* fence, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
	BtrcGpuFenceState state = (BtrcGpuFenceState)atomic_load_explicit(&fence->state, memory_order_acquire);
	if (state != BTRC_GPU_FENCE_PENDING) {
		if (state == BTRC_GPU_FENCE_FAILED && error != NULL) { *error = fence->error; }
		return state;
	}
	if (timeoutNanoseconds == 0u) { return BTRC_GPU_FENCE_PENDING; }
	uint64_t deadline = btrcMetalDeadline(timeoutNanoseconds);
	pthread_mutex_lock(&fence->lock);
	atomic_fetch_add_explicit(&fence->waiters, 1u, memory_order_seq_cst);
	while ((state = (BtrcGpuFenceState)atomic_load_explicit(&fence->state, memory_order_seq_cst)) == BTRC_GPU_FENCE_PENDING) {
		if (!btrcMetalWait(&fence->changed, &fence->lock, deadline)) { break; }
	}
	atomic_fetch_sub_explicit(&fence->waiters, 1u, memory_order_relaxed);
	state = (BtrcGpuFenceState)atomic_load_explicit(&fence->state, memory_order_acquire);
	if (state == BTRC_GPU_FENCE_FAILED && error != NULL) { *error = fence->error; }
	pthread_mutex_unlock(&fence->lock);
	return state;
}

static void btrcMetalFenceDestroy(BtrcGpuFence* fence) {
	if (fence != NULL) { btrcMetalFenceRelease(fence); }
}

/* GPUStartTime to GPUEndTime of the finished command buffer. */
static bool btrcMetalFenceGpuTime(BtrcGpuFence* fence, uint64_t* nanoseconds) {
	if ((BtrcGpuFenceState)atomic_load_explicit(&fence->state, memory_order_acquire) != BTRC_GPU_FENCE_SIGNALED) {
		return false;
	}
	uint64_t gpuNs = atomic_load_explicit(&fence->gpuNs, memory_order_relaxed);
	if (gpuNs == BTRC_GPU_EXECUTION_UNAVAILABLE) { return false; }
	*nanoseconds = gpuNs;
	return true;
}

/* ------------------------------------------------------------------ */
/* Surfaces: a CAMetalLayer the UI layer owns                          */
/* ------------------------------------------------------------------ */

static BtrcGpuSurface* btrcMetalSurfaceCreate(BtrcGpuDevice* device, const BtrcGpuSurfaceSource* source, BtrcGpuError* error) {
	@autoreleasepool {
		if (source->kind != BTRC_GPU_SURFACE_METAL_LAYER || source->first == NULL) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: a surface needs a CAMetalLayer");
			return NULL;
		}
		BtrcGpuSurface* surface = calloc(1, sizeof *surface);
		if (surface == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a surface record");
			return NULL;
		}
		CAMetalLayer* layer = BTRC_METAL(CAMetalLayer*, source->first);
		layer.device = BTRC_METAL(id<MTLDevice>, device->device);
		atomic_init(&surface->references, 1);
		atomic_init(&surface->inFlight, 0);
		atomic_init(&surface->unpresented, 0);
		atomic_init(&surface->lastPresentNs, 0);
		atomic_fetch_add(&device->references, 1);
		surface->device = device;
		surface->layer = btrcMetalHold(layer);
		/* Made once: every presented drawable of the surface runs it. */
		BtrcGpuSurface* record = surface;
		void (^presented)(id<MTLDrawable>) = [^(id<MTLDrawable> drawable) {
			(void)drawable;
			atomic_fetch_sub(&record->unpresented, 1);
			btrcMetalSurfaceRelease(record);
		} copy];
		surface->presentedHandler = btrcMetalHold(presented);
		BTRC_METAL_DROP(presented);
		return surface;
	}
}

/* The swapchain formats a CAMetalLayer takes, among them the 10-bit and
 * 16-bit ones an extended-range display needs. */
static bool btrcMetalIsLayerFormat(uint32_t format) {
	return format == BTRC_GPU_FORMAT_BGRA8_UNORM || format == BTRC_GPU_FORMAT_BGRA8_UNORM_SRGB ||
		format == BTRC_GPU_FORMAT_RGB10A2_UNORM || format == BTRC_GPU_FORMAT_RGBA16_FLOAT;
}

/* The Core Graphics name of a color space, and the format its frames take
 * when the caller names none. NULL for DEFAULT, which leaves the layer's
 * color space alone, and for a space this platform's layers cannot carry:
 * BT.2020 with the sRGB curve needs a 10-bit SDR layer format, which only
 * macOS has among the driver's formats. */
static CFStringRef btrcMetalColorSpaceName(uint32_t colorSpace, uint32_t* format) {
	switch (colorSpace) {
	case BTRC_GPU_COLOR_SPACE_SRGB: *format = BTRC_GPU_FORMAT_BGRA8_UNORM; return kCGColorSpaceSRGB;
	case BTRC_GPU_COLOR_SPACE_DISPLAY_P3: *format = BTRC_GPU_FORMAT_BGRA8_UNORM; return kCGColorSpaceDisplayP3;
#if TARGET_OS_OSX
	case BTRC_GPU_COLOR_SPACE_REC2020: *format = BTRC_GPU_FORMAT_RGB10A2_UNORM; return kCGColorSpaceITUR_2020_sRGBGamma;
#endif
	case BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16: *format = BTRC_GPU_FORMAT_RGBA16_FLOAT; return kCGColorSpaceExtendedLinearSRGB;
	default: return NULL;
	}
}

/* The driver links neither AppKit nor UIKit, so a compute program loads no
 * UI framework. A layer on a screen implies the process has one loaded; the
 * classes are therefore found by name, and a process without them has no
 * display to describe. */
#if TARGET_OS_OSX
/* The screen showing `layer`: the one its hosting view's window is on, else
 * the main screen. */
static NSScreen* btrcMetalLayerScreen(CAMetalLayer* layer) {
	Class views = NSClassFromString(@"NSView");
	Class screens = NSClassFromString(@"NSScreen");
	if (views == Nil || screens == Nil) { return nil; }
	for (CALayer* node = layer; node != nil; node = node.superlayer) {
		id owner = node.delegate;
		if ([owner isKindOfClass:views]) {
			NSScreen* screen = ((NSView*)owner).window.screen;
			if (screen != nil) { return screen; }
		}
	}
	return [screens mainScreen];
}
#else
static UIScreen* btrcMetalLayerScreen(CAMetalLayer* layer) {
	Class views = NSClassFromString(@"UIView");
	Class screens = NSClassFromString(@"UIScreen");
	if (views == Nil || screens == Nil) { return nil; }
	for (CALayer* node = layer; node != nil; node = node.superlayer) {
		id owner = node.delegate;
		if ([owner isKindOfClass:views]) {
			UIScreen* screen = ((UIView*)owner).window.windowScene.screen;
			if (screen != nil) { return screen; }
		}
	}
	return [screens mainScreen];
}
#endif

/* What the layer's display shows without loss. Core Animation matches a
 * layer's colors to any display, so surface_configure takes every space the
 * layer can carry; this answer is what lets a caller avoid wide or extended
 * frames on a display that would only clamp them. */
static bool btrcMetalSurfaceCapabilities(BtrcGpuSurface* surface, BtrcGpuSurfaceCapabilities* capabilities, BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		CAMetalLayer* layer = BTRC_METAL(CAMetalLayer*, surface->layer);
		uint32_t spaces = (1u << BTRC_GPU_COLOR_SPACE_DEFAULT) | (1u << BTRC_GPU_COLOR_SPACE_SRGB);
#if TARGET_OS_OSX
		NSScreen* screen = btrcMetalLayerScreen(layer);
		if (screen != nil) {
			if ([screen canRepresentDisplayGamut:NSDisplayGamutP3]) {
				spaces |= (1u << BTRC_GPU_COLOR_SPACE_DISPLAY_P3) | (1u << BTRC_GPU_COLOR_SPACE_REC2020);
			}
			if (screen.maximumPotentialExtendedDynamicRangeColorComponentValue > 1.0) {
				spaces |= 1u << BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16;
			}
		}
#else
		UIScreen* screen = btrcMetalLayerScreen(layer);
		if (screen != nil) {
			if (screen.traitCollection.displayGamut == UIDisplayGamutP3) { spaces |= 1u << BTRC_GPU_COLOR_SPACE_DISPLAY_P3; }
			if (@available(iOS 16.0, *)) {
				if (screen.potentialEDRHeadroom > 1.0) { spaces |= 1u << BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16; }
			}
		}
#endif
		capabilities->colorSpaces = spaces;
		capabilities->transparent = 1u;
		return true;
	}
}

static bool btrcMetalSurfaceConfigure(BtrcGpuSurface* surface, const BtrcGpuSurfaceConfiguration* configuration, BtrcGpuError* error) {
	@autoreleasepool {
		uint32_t format = configuration->format;
		uint32_t colorSpace = configuration->colorSpace;
		CGColorSpaceRef named = NULL;
		BOOL extendedSpace = colorSpace == BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16;
		if (colorSpace != BTRC_GPU_COLOR_SPACE_DEFAULT) {
			uint32_t spaceFormat = BTRC_GPU_FORMAT_UNDEFINED;
			CFStringRef name = btrcMetalColorSpaceName(colorSpace, &spaceFormat);
			if (name == NULL) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: a layer on this platform cannot present color space %u", colorSpace);
				return false;
			}
			if (format == BTRC_GPU_FORMAT_UNDEFINED) { format = spaceFormat; }
			if (extendedSpace && format != BTRC_GPU_FORMAT_RGBA16_FLOAT) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: extended linear frames are RGBA16_FLOAT, not format %u", format);
				return false;
			}
			BOOL extendedLayers = NO;
			if (@available(iOS 16.0, *)) { extendedLayers = YES; }
			if (extendedSpace && !extendedLayers) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: extended range layers need iOS 16");
				return false;
			}
			named = CGColorSpaceCreateWithName(name);
			if (named == NULL) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: the system has no color space for space %u", colorSpace);
				return false;
			}
		} else if (format == BTRC_GPU_FORMAT_UNDEFINED) {
			format = configuration->extendedRange ? BTRC_GPU_FORMAT_RGBA16_FLOAT : BTRC_GPU_FORMAT_BGRA8_UNORM;
		}
		if (!btrcMetalIsLayerFormat(format)) {
			if (named != NULL) { CGColorSpaceRelease(named); }
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: a layer cannot present format %u", format);
			return false;
		}
		CAMetalLayer* layer = BTRC_METAL(CAMetalLayer*, surface->layer);
		MTLPixelFormat pixelFormat = btrcMetalPixelFormat(format);
		CGSize nextSize = CGSizeMake(configuration->width, configuration->height);
		BOOL fbOnly = !configuration->readable;
#if TARGET_OS_OSX
		/* IMMEDIATE and MAILBOX both stop waiting for the display: Core
		 * Animation composites the newest drawable at each refresh, so a
		 * windowed layer never tears either way. */
		BOOL displaySync = configuration->presentMode == BTRC_GPU_PRESENT_VSYNC;
#endif
		BOOL wantEDR = configuration->extendedRange && format == BTRC_GPU_FORMAT_RGBA16_FLOAT;
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		if (!surface->configured || layer.pixelFormat != pixelFormat) {
			layer.pixelFormat = pixelFormat;
		}
		if (!surface->configured || layer.drawableSize.width != nextSize.width || layer.drawableSize.height != nextSize.height) {
			layer.drawableSize = nextSize;
		}
		if (!surface->configured || layer.framebufferOnly != fbOnly) {
			layer.framebufferOnly = fbOnly;
		}
		if (!surface->configured || !layer.allowsNextDrawableTimeout) {
			layer.allowsNextDrawableTimeout = YES;
		}
		/* Three drawables: one the display shows, one queued, one rendering.
		 * Acquire keeps one free, so the frame-latency limit is two frames. */
		if (layer.maximumDrawableCount != 3u) { layer.maximumDrawableCount = 3u; }
		/* Core Animation composites a layer that is not opaque with
		 * premultiplied alpha. An opaque configuration leaves the layer as
		 * its owner made it. */
		if (configuration->transparent && layer.opaque) { layer.opaque = NO; }
#if TARGET_OS_OSX
		if (!surface->configured || layer.displaySyncEnabled != displaySync) {
			layer.displaySyncEnabled = displaySync;
		}
#endif
		if (wantEDR && (!surface->configured || !surface->configuration.extendedRange || surface->configuration.format != format || layer.colorspace == NULL)) {
			/* The extended-range space the UI layer's own EDR switch selects;
			 * wantsExtendedDynamicRangeContent stays with the UI layer. */
			CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceExtendedSRGB);
			if (space != NULL) {
				layer.colorspace = space;
				CGColorSpaceRelease(space);
			}
		}
		if (named != NULL) {
			/* A named space owns the layer's color state: its color space, and
			 * whether values above 1.0 reach the display's extended range. */
			if (layer.colorspace == NULL || !CFEqual(layer.colorspace, named)) { layer.colorspace = named; }
			CGColorSpaceRelease(named);
			if (@available(iOS 16.0, *)) {
				if (layer.wantsExtendedDynamicRangeContent != extendedSpace) { layer.wantsExtendedDynamicRangeContent = extendedSpace; }
			}
		}
		[CATransaction commit];
		surface->configuration = *configuration;
		surface->configuration.format = format;
#if TARGET_OS_OSX
		if (layer.displaySyncEnabled) { surface->configuration.presentMode = BTRC_GPU_PRESENT_VSYNC; }
#else
		/* Mobile layers have no switch to disable display synchronization. */
		surface->configuration.presentMode = BTRC_GPU_PRESENT_VSYNC;
#endif
		surface->configured = true;
		return true;
	}
}

static void btrcMetalSurfaceDiscard(BtrcGpuSurface* surface) {
	btrcMetalUnhold(surface->drawable);
	surface->drawable = NULL;
	surface->frame.texture = NULL;
}

static bool btrcMetalSurfaceAcquire(BtrcGpuSurface* surface, BtrcGpuSurfaceFrame* frame, BtrcGpuError* error) {
	@autoreleasepool {
		const BtrcGpuTelemetryHooks* c11Tel = btrcGpuTelemetryGet();
		const BtrcMetalTelemetryHooks* legacyTel = c11Tel == NULL ? btrcMetalActiveTelemetry() : NULL;
		bool telActive = (c11Tel != NULL || legacyTel != NULL);
		if (!surface->configured) {
			if (c11Tel != NULL) {
				btrcGpuTelemetryEmitAcquire(0ull, true);
			} else if (legacyTel != NULL) {
				legacyTel->recordNextDrawable(0ull, 1);
			}
			btrcMetalFail(error, BTRC_GPU_SURFACE_OUTDATED, "Metal: the surface is not configured");
			return false;
		}
		btrcMetalSurfaceDiscard(surface);
		CAMetalLayer* layer = BTRC_METAL(CAMetalLayer*, surface->layer);
		NSUInteger maxDrawables = layer.maximumDrawableCount;
		int cap = maxDrawables > 1u ? (int)(maxDrawables - 1u) : 1;
		/* Keep at least one drawable free in CAMetalLayer's pool so [layer nextDrawable]
		 * does not stall the UI thread for up to 1 second while previous frames are still
		 * executing on the GPU or awaiting WindowServer composition. */
		int inFlight = atomic_load(&surface->inFlight);
		int unpresented = atomic_load(&surface->unpresented);
		uint64_t nowNs = btrcMetalNow();
		uint64_t lastNs = atomic_load(&surface->lastPresentNs);
		uint64_t devicePending = atomic_load_explicit(&surface->device->pending, memory_order_acquire);
		/* When compute work shares the device queue with an already in-flight present,
		 * avoid acquiring a second drawable that would block in [layer nextDrawable]
		 * until the compute backlog drains. */
		int unpresentedCap = maxDrawables > 0u ? (int)maxDrawables : 1;
		bool computeBackedUp = inFlight >= 1 && devicePending > (uint64_t)inFlight;
		bool windowServerBusy = unpresented >= unpresentedCap && nowNs >= lastNs && (nowNs - lastNs) < 500000000ULL;
		if (inFlight >= cap || computeBackedUp || windowServerBusy) {
			if (c11Tel != NULL) {
				btrcGpuTelemetryEmitAcquire(0ull, true);
			} else if (legacyTel != NULL) {
				legacyTel->recordNextDrawable(0ull, 1);
			}
			btrcMetalFail(error, BTRC_GPU_SURFACE_RETRY, "Metal: surface busy (%d in-flight, %d unpresented)", inFlight, unpresented);
			return false;
		}
		/* Blocks for at most one second: allowsNextDrawableTimeout. */
		uint64_t acquireStartNs = telActive ? btrcMetalNow() : 0ull;
		id<CAMetalDrawable> drawable = [layer nextDrawable];
		if (telActive) {
			uint64_t acquireEndNs = btrcMetalNow();
			uint64_t waitNs = acquireEndNs >= acquireStartNs ? (acquireEndNs - acquireStartNs) : 0ull;
			uint64_t allocBytes = (uint64_t)[BTRC_METAL(id<MTLDevice>, surface->device->device) currentAllocatedSize];
			if (c11Tel != NULL) {
				btrcGpuTelemetryEmitAcquire(waitNs, drawable == nil);
				btrcGpuTelemetryEmitMemory(allocBytes);
			} else if (legacyTel != NULL) {
				legacyTel->recordNextDrawable(waitNs, drawable == nil ? 1 : 0);
				legacyTel->recordAllocatedBytes(allocBytes);
			}
		}
		if (drawable == nil) {
			btrcMetalFail(error, BTRC_GPU_SURFACE_RETRY, "Metal: no drawable became available within one second");
			return false;
		}
		surface->drawable = btrcMetalHold(drawable);
		surface->frame.texture = (__bridge void*)drawable.texture;
		surface->frame.format = surface->configuration.format;
		frame->texture = &surface->frame;
		frame->width = (uint32_t)drawable.texture.width;
		frame->height = (uint32_t)drawable.texture.height;
		frame->format = surface->configuration.format;
		frame->colorSpace = surface->configuration.colorSpace;
		frame->presentMode = (uint8_t)surface->configuration.presentMode;
		frame->extendedRange = frame->format == BTRC_GPU_FORMAT_RGBA16_FLOAT &&
			(surface->configuration.extendedRange || frame->colorSpace == BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16);
		return true;
	}
}

static void btrcMetalSurfaceDestroy(BtrcGpuSurface* surface) {
	if (surface == NULL) { return; }
	@autoreleasepool {
		btrcMetalSurfaceDiscard(surface);
		btrcMetalSurfaceRelease(surface);
	}
}

static bool btrcMetalBatchPresent(BtrcGpuBatch* batch, BtrcGpuSurface* surface, BtrcGpuError* error) {
	@autoreleasepool {
		if (surface->drawable == NULL) {
			btrcMetalFail(error, BTRC_GPU_INVALID_ARGUMENT, "Metal: the surface has no acquired frame to present");
			return false;
		}
		/* The command buffer presents once its rendering is scheduled, and
		 * keeps the drawable until then. */
		btrcMetalEndEncoders(batch);
		id<CAMetalDrawable> drawable = BTRC_METAL(id<CAMetalDrawable>, surface->drawable);
		bool c11Active = btrcGpuTelemetryIsActive();
		const BtrcMetalTelemetryHooks* legacyTel = c11Active ? NULL : btrcMetalActiveTelemetry();
		if (!c11Active) {
			atomic_store_explicit(&gBtrcMetalLastPresentedNs, 0ull, memory_order_relaxed);
		}
		if (c11Active || legacyTel != NULL) {
			/* The display's own presentation time where the drawable reports
			 * it; the time of the request on the iOS simulator, whose
			 * MTLDrawable declares no presented handler, and on older systems. */
			bool timedByDisplay = false;
#if !TARGET_OS_SIMULATOR
			if (@available(macOS 10.15.4, iOS 10.3, *)) {
				timedByDisplay = true;
				[drawable addPresentedHandler:^(id<MTLDrawable> presented) {
					double sec = (double)presented.presentedTime;
					if (btrcGpuTelemetryIsActive()) {
						uint64_t presentNs = sec > 0.0 ? (uint64_t)(sec * 1e9) : btrcMetalNow();
						uint64_t prevNs = atomic_exchange_explicit(&gBtrcMetalLastPresentedNs, presentNs, memory_order_relaxed);
						uint64_t intervalNs = (prevNs != 0ull && presentNs >= prevNs) ? (presentNs - prevNs) : 0ull;
						btrcGpuTelemetryEmitPresent(presentNs, intervalNs);
					} else {
						const BtrcMetalTelemetryHooks* activeLegacy = btrcMetalActiveTelemetry();
						if (activeLegacy != NULL) {
							activeLegacy->recordPresent(sec);
						}
					}
				}];
			}
#endif
			if (!timedByDisplay && c11Active) {
				uint64_t presentNs = btrcMetalNow();
				uint64_t prevNs = atomic_exchange_explicit(&gBtrcMetalLastPresentedNs, presentNs, memory_order_relaxed);
				uint64_t intervalNs = (prevNs != 0ull && presentNs >= prevNs) ? (presentNs - prevNs) : 0ull;
				btrcGpuTelemetryEmitPresent(presentNs, intervalNs);
			} else if (!timedByDisplay && legacyTel != NULL) {
				legacyTel->recordPresent(0.0);
			}
		}
		[BTRC_METAL(id<MTLCommandBuffer>, batch->commands) presentDrawable:drawable];
		if (batch->presentedSurface == NULL) {
			atomic_fetch_add(&surface->references, 1);
			atomic_fetch_add(&surface->inFlight, 1);
			batch->presentedSurface = surface;
			batch->presentedDrawable = btrcMetalHold(drawable);
		} else {
			/* A second present in one batch: keep its drawable for the batch. */
			btrcMetalRetire(btrcMetalHold(drawable), batch->serial);
		}
		btrcMetalSurfaceDiscard(surface);
		return true;
	}
}

/* ------------------------------------------------------------------ */
/* Vendor GEMM over MetalPerformanceShaders                            */
/* ------------------------------------------------------------------ */

NS_RETURNS_RETAINED static MPSMatrix* btrcMetalBlasMatrix(const BtrcGpuBlasOperand* operand, MPSDataType type, NSUInteger elementSize, uint32_t batch) {
	NSUInteger stride = operand->rowStride == 0u ? operand->columns : operand->rowStride;
	MPSMatrixDescriptor* descriptor = [MPSMatrixDescriptor matrixDescriptorWithRows:operand->rows columns:operand->columns
		rowBytes:stride * elementSize dataType:type];
	return [[MPSMatrix alloc] initWithBuffer:BTRC_METAL(id<MTLBuffer>, operand->buffer->buffer)
		offset:(NSUInteger)(operand->offset + operand->batchStride * batch) descriptor:descriptor];
}

/* C = alpha * op(A) * op(B) + beta * C, encoded into the batch like any
 * other command. Only `float` matrices go to MPS. It has no BFloat16
 * product, and its Float16 product does its arithmetic in 16 bits (measured
 * on an M1 Max: errors near 1e-3 of the terms' magnitude at 24 terms), where
 * the language computes in `float` and rounds once on the store. Those, and
 * a transposed result, are refused, and Library.GPU.Blas runs its kernel. */
static bool btrcMetalBlasGemm(BtrcGpuBatch* batch, const BtrcGpuBlasGemm* gemm, BtrcGpuError* error) {
	@autoreleasepool {
		id<MTLDevice> device = BTRC_METAL(id<MTLDevice>, batch->device->device);
		if ((batch->device->info.features & BTRC_GPU_FEATURE_BLAS) == 0u) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: MetalPerformanceShaders does not support this device");
			return false;
		}
		if (gemm->type != BTRC_GPU_BLAS_FLOAT) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: MetalPerformanceShaders multiplies float matrices only");
			return false;
		}
		if (gemm->c.transpose) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: MetalPerformanceShaders cannot write a transposed result");
			return false;
		}
		MPSDataType type = MPSDataTypeFloat32;
		NSUInteger elementSize = sizeof(float);
		/* The shared dimension: the columns of op(A). */
		NSUInteger interior = gemm->a.transpose ? gemm->a.rows : gemm->a.columns;
		MPSMatrixMultiplication* kernel = [[MPSMatrixMultiplication alloc] initWithDevice:device transposeLeft:gemm->a.transpose
			transposeRight:gemm->b.transpose resultRows:gemm->c.rows resultColumns:gemm->c.columns interiorColumns:interior
			alpha:gemm->alpha beta:gemm->beta];
		if (kernel == nil) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: MetalPerformanceShaders rejected the matrix product");
			return false;
		}
		/* MPS opens encoders of its own. */
		btrcMetalEndEncoders(batch);
		bool encoded = true;
		for (uint32_t index = 0; index < gemm->batchCount && encoded; index++) {
			MPSMatrix* left = btrcMetalBlasMatrix(&gemm->a, type, elementSize, index);
			MPSMatrix* right = btrcMetalBlasMatrix(&gemm->b, type, elementSize, index);
			MPSMatrix* result = btrcMetalBlasMatrix(&gemm->c, type, elementSize, index);
			if (left == nil || right == nil || result == nil) {
				btrcMetalFail(error, BTRC_GPU_INVALID_ARGUMENT, "Metal: a GEMM operand does not fit its buffer");
				encoded = false;
			} else {
				[kernel encodeToCommandBuffer:BTRC_METAL(id<MTLCommandBuffer>, batch->commands) leftMatrix:left rightMatrix:right
					resultMatrix:result];
			}
			BTRC_METAL_DROP(result);
			BTRC_METAL_DROP(right);
			BTRC_METAL_DROP(left);
		}
		btrcMetalRetire(btrcMetalHold(kernel), batch->serial);
		BTRC_METAL_DROP(kernel);
		return encoded;
	}
}

/* ------------------------------------------------------------------ */
/* The table                                                           */
/* ------------------------------------------------------------------ */


static const BtrcGpuShaderPayload* btrcMetalFindMslPayload(const BtrcGpuShaderDescriptor* shader) {
	if (shader == NULL || shader->payloads == NULL) { return NULL; }
	for (uint32_t i = 0u; i < shader->payloadCount; i++) {
		if (shader->payloads[i].format == BTRC_GPU_PAYLOAD_MSL_SOURCE && shader->payloads[i].data != NULL && shader->payloads[i].size > 0u) {
			return &shader->payloads[i];
		}
	}
	return NULL;
}

static BtrcGpuPipeline* btrcMetalFusedPipelineCreate(BtrcGpuDevice* device, const BtrcGpuFusedDescriptor* desc, BtrcGpuError* error) {
	if (desc == NULL || desc->stageCount == 0u || desc->stageCount > BTRC_GPU_MAX_FUSED_STAGES) {
		btrcMetalFail(error, BTRC_GPU_INVALID_ARGUMENT, "Metal: invalid fused stage descriptor");
		return NULL;
	}
	@autoreleasepool {
		NSMutableString* src = [NSMutableString stringWithString:@"#include <metal_stdlib>\nusing namespace metal;\n\n"];
		BtrcGpuBindingDescriptor bindings[BTRC_GPU_MAX_BINDING_SLOTS];
		uint32_t bindingCount = 0u;
		memset(bindings, 0, sizeof bindings);
		bool isPixels = desc->dispatchShape == BTRC_GPU_DISPATCH_PIXELS;

		/* Slot 0: concatenated uniform block */
		bindings[bindingCount].name = "uniforms";
		bindings[bindingCount].slot = 0u;
		bindings[bindingCount].kind = BTRC_GPU_BINDING_UNIFORM_BLOCK;
		bindings[bindingCount].access = BTRC_GPU_ACCESS_READ;
		bindings[bindingCount].lengthOffset = BTRC_GPU_NO_LENGTH;
		bindings[bindingCount].elementSize = desc->totalUniformSize;
		bindingCount++;

		/* Slot 1: input texture or buffer */
		bindings[bindingCount].name = "_src";
		bindings[bindingCount].slot = 1u;
		bindings[bindingCount].kind = isPixels ? BTRC_GPU_BINDING_TEXTURE : BTRC_GPU_BINDING_BUFFER;
		bindings[bindingCount].access = BTRC_GPU_ACCESS_READ;
		bindings[bindingCount].dimension = isPixels ? BTRC_GPU_TEXTURE_2D : 0u;
		bindings[bindingCount].sampleType = isPixels ? BTRC_GPU_SAMPLE_FLOAT : 0u;
		bindings[bindingCount].lengthOffset = BTRC_GPU_NO_LENGTH;
		bindingCount++;

		/* Slot 2: output texture or buffer */
		bindings[bindingCount].name = "_dst";
		bindings[bindingCount].slot = 2u;
		bindings[bindingCount].kind = isPixels ? BTRC_GPU_BINDING_STORAGE_TEXTURE : BTRC_GPU_BINDING_BUFFER;
		bindings[bindingCount].access = isPixels ? BTRC_GPU_ACCESS_WRITE : BTRC_GPU_ACCESS_READ_WRITE;
		bindings[bindingCount].dimension = isPixels ? BTRC_GPU_TEXTURE_2D : 0u;
		bindings[bindingCount].lengthOffset = BTRC_GPU_NO_LENGTH;
		bindingCount++;

		NSMutableString* extraParams = [NSMutableString string];
		NSMutableArray<NSString*>* callArgs = [NSMutableArray arrayWithCapacity:desc->stageCount];
		const char* entryNames[BTRC_GPU_MAX_FUSED_STAGES];
		memset(entryNames, 0, sizeof entryNames);

		for (uint32_t i = 0u; i < desc->stageCount; i++) {
			const BtrcGpuShaderDescriptor* st = desc->stages[i];
			const BtrcGpuShaderPayload* pl = btrcMetalFindMslPayload(st);
			if (pl == NULL) {
				btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: stage %u has no MSL payload", (unsigned)i);
				return NULL;
			}
			entryNames[i] = (pl->entry != NULL && pl->entry[0] != '\0') ? pl->entry : st->name;
			NSString* body = [[NSString alloc] initWithBytes:pl->data length:pl->size encoding:NSUTF8StringEncoding];
			if (body != nil) {
				NSArray<NSString*>* lines = [body componentsSeparatedByString:@"\n"];
				for (NSString* ln in lines) {
					if ([ln hasPrefix:@"#include "] || [ln hasPrefix:@"using namespace metal;"]) { continue; }
					[src appendString:ln];
					[src appendString:@"\n"];
				}
				BTRC_METAL_DROP(body);
			}
			NSMutableString* stageCallArgs = [NSMutableString string];
			uint32_t auxIdx = 0u;
			for (uint32_t b = 0u; b < st->bindingCount; b++) {
				if (st->bindings[b].kind == BTRC_GPU_BINDING_UNIFORM_BLOCK) { continue; }
				if (bindingCount >= BTRC_GPU_MAX_BINDING_SLOTS) {
					btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: fused stage chain exceeds binding slots");
					return NULL;
				}
				uint32_t slot = desc->resourceBases[i] + auxIdx;
				auxIdx++;
				bindings[bindingCount] = st->bindings[b];
				bindings[bindingCount].slot = slot;
				bindingCount++;
				NSString* pname = [NSString stringWithFormat:@"_aux_%u_%u", (unsigned)i, (unsigned)b];
				if (st->bindings[b].kind == BTRC_GPU_BINDING_BUFFER) {
					[extraParams appendFormat:@", const device uint8_t* %@ [[buffer(%u)]]", pname, (unsigned)slot];
				} else if (st->bindings[b].kind == BTRC_GPU_BINDING_SAMPLER) {
					[extraParams appendFormat:@", sampler %@ [[sampler(%u)]]", pname, (unsigned)slot];
				} else if (st->bindings[b].kind == BTRC_GPU_BINDING_SAMPLED_TEXTURE) {
					NSString* texName = [NSString stringWithFormat:@"%@_t", pname];
					NSString* smpName = [NSString stringWithFormat:@"%@_s", pname];
					[extraParams appendFormat:@", texture2d<float, access::sample> %@ [[texture(%u)]], sampler %@ [[sampler(%u)]]", texName, (unsigned)slot, smpName, (unsigned)(slot + 1u)];
					[stageCallArgs appendFormat:@", %@, %@", texName, smpName];
					auxIdx++;
					continue;
				} else {
					NSString* dim = @"texture2d";
					if (st->bindings[b].dimension == BTRC_GPU_TEXTURE_1D) { dim = @"texture1d"; }
					else if (st->bindings[b].dimension == BTRC_GPU_TEXTURE_1D_ARRAY) { dim = @"texture1d_array"; }
					else if (st->bindings[b].dimension == BTRC_GPU_TEXTURE_3D) { dim = @"texture3d"; }
					else if (st->bindings[b].dimension == BTRC_GPU_TEXTURE_2D_ARRAY) { dim = @"texture2d_array"; }
					else if (st->bindings[b].dimension == BTRC_GPU_TEXTURE_CUBE) { dim = @"texturecube"; }
					else if (st->bindings[b].dimension == BTRC_GPU_TEXTURE_CUBE_ARRAY) { dim = @"texturecube_array"; }
					else if (st->bindings[b].dimension == BTRC_GPU_TEXTURE_2D_MS) { dim = @"texture2d_ms"; }
					NSString* acc = (st->bindings[b].kind == BTRC_GPU_BINDING_TEXTURE) ? @"access::read" : @"access::sample";
					[extraParams appendFormat:@", %@<float, %@> %@ [[texture(%u)]]", dim, acc, pname, (unsigned)slot];
				}
				[stageCallArgs appendFormat:@", %@", pname];
			}
			[callArgs addObject:stageCallArgs];
		}

		if (isPixels) {
			[src appendFormat:@"kernel void btrc_fused_main(constant uint4* _hdr [[buffer(0)]], texture2d<float, access::read> _src [[texture(1)]], texture2d<float, access::write> _dst [[texture(2)]]%@, uint2 _gid [[thread_position_in_grid]]) {\n", extraParams];
			[src appendString:@"  if (_gid.x >= _hdr->x || _gid.y >= _hdr->y) { return; }\n"];
			[src appendString:@"  float4 _val = _src.read(_gid);\n"];
			for (uint32_t i = 0u; i < desc->stageCount; i++) {
				[src appendFormat:@"  _val = %s(uint3(_gid.x, _gid.y, 0u), _val, ((constant uint8_t*)_hdr) + %uu%@);\n", entryNames[i], (unsigned)desc->uniformOffsets[i], callArgs[i]];
			}
			[src appendString:@"  _dst.write(_val, _gid);\n}\n"];
		} else {
			[src appendFormat:@"kernel void btrc_fused_main(constant uint4* _hdr [[buffer(0)]], device const float* _src [[buffer(1)]], device float* _dst [[buffer(2)]]%@, uint _gid [[thread_position_in_grid]]) {\n", extraParams];
			[src appendString:@"  if (_gid >= _hdr->x) { return; }\n"];
			[src appendString:@"  float _val = _src[_gid];\n"];
			for (uint32_t i = 0u; i < desc->stageCount; i++) {
				[src appendFormat:@"  _val = %s(uint3(_gid, 0u, 0u), _val, ((constant uint8_t*)_hdr) + %uu%@);\n", entryNames[i], (unsigned)desc->uniformOffsets[i], callArgs[i]];
			}
			[src appendString:@"  _dst[_gid] = _val;\n}\n"];
		}

		const char* utf8Str = [src UTF8String];
		if (utf8Str == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot encode fused shader source");
			return NULL;
		}
		BtrcGpuShaderPayload payload = {
			.format = BTRC_GPU_PAYLOAD_MSL_SOURCE,
			.data = (const uint8_t*)utf8Str,
			.size = (uint64_t)strlen(utf8Str) + 1u,
			.entry = "btrc_fused_main",
		};
		BtrcGpuShaderDescriptor synth;
		memset(&synth, 0, sizeof synth);
		synth.abi = BTRC_GPU_DRIVER_ABI;
		synth.stage = BTRC_GPU_STAGE_COMPUTE;
		synth.name = "btrc_fused_main";
		synth.payloads = &payload;
		synth.payloadCount = 1u;
		synth.bindings = bindings;
		synth.bindingCount = bindingCount;
		synth.uniformSize = desc->totalUniformSize;
		synth.dispatchShape = desc->dispatchShape;
		synth.workgroupSize[0] = isPixels ? 8u : 64u;
		synth.workgroupSize[1] = isPixels ? 8u : 1u;
		synth.workgroupSize[2] = 1u;
		BtrcMetalOwnedShader* ownedShader = btrcMetalOwnedShaderClone(&synth);
		if (ownedShader == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a fused shader descriptor");
			return NULL;
		}
		ownedShader->descriptor.payloads = &payload;
		ownedShader->descriptor.payloadCount = 1u;
		BtrcGpuPipeline* pipeline = btrcMetalComputePipelineCreate(device, &ownedShader->descriptor, error);
		ownedShader->descriptor.payloads = NULL;
		ownedShader->descriptor.payloadCount = 0u;
		if (pipeline == NULL) {
			btrcMetalOwnedShaderFree(ownedShader);
			return NULL;
		}
		pipeline->ownedShader = ownedShader;
		return pipeline;
	}
}

const BtrcGpuDriver* btrc_gpu_metal_driver(void) {
	static const BtrcGpuRenderStageDriver driver = {
		.version = BTRC_GPU_RENDER_STAGES_API,
		.size = sizeof(BtrcGpuRenderStageDriver),
		.create = btrcMetalRenderStagesCreate,
		.draw_mesh = btrcMetalBatchDrawMesh,
		.draw_mesh_indirect = btrcMetalBatchDrawMeshIndirect,
		.base = {
			.abi = BTRC_GPU_DRIVER_ABI,
			.backend = BTRC_GPU_BACKEND_METAL,
			.name = "metal",
			.available = btrcMetalAvailable,
			.device_open = btrcMetalDeviceOpen,
			.device_close = btrcMetalDeviceClose,
			.device_info = btrcMetalDeviceInfo,
			.device_wait_idle = btrcMetalDeviceWaitIdle,
			.buffer_create = btrcMetalBufferCreate,
			.buffer_wrap_host = btrcMetalBufferWrapHost,
			.buffer_destroy = btrcMetalBufferDestroy,
			.buffer_contents = btrcMetalBufferContents,
			.buffer_did_modify = btrcMetalBufferDidModify,
			.texture_create = btrcMetalTextureCreate,
			.texture_destroy = btrcMetalTextureDestroy,
			.sampler_create = btrcMetalSamplerCreate,
			.sampler_destroy = btrcMetalSamplerDestroy,
			.compute_pipeline_create = btrcMetalComputePipelineCreate,
			.render_pipeline_create = btrcMetalRenderPipelineCreate,
			.pipeline_destroy = btrcMetalPipelineDestroy,
			.batch_begin = btrcMetalBatchBegin,
			.batch_discard = btrcMetalBatchDiscard,
			.batch_submit = btrcMetalBatchSubmit,
			.batch_dispatch = btrcMetalBatchDispatch,
			.batch_dispatch_indirect = btrcMetalBatchDispatchIndirect,
			.batch_copy_buffer = btrcMetalBatchCopyBuffer,
			.batch_copy_texture = btrcMetalBatchCopyTexture,
			.batch_copy_buffer_to_texture = btrcMetalBatchCopyBufferToTexture,
			.batch_copy_texture_to_buffer = btrcMetalBatchCopyTextureToBuffer,
			.batch_generate_mipmaps = btrcMetalBatchGenerateMipmaps,
			.batch_render_begin = btrcMetalBatchRenderBegin,
			.batch_render_end = btrcMetalBatchRenderEnd,
			.batch_set_viewport = btrcMetalBatchSetViewport,
			.batch_set_scissor = btrcMetalBatchSetScissor,
			.batch_set_stencil_reference = btrcMetalBatchSetStencilReference,
			.batch_set_vertex_buffer = btrcMetalBatchSetVertexBuffer,
			.batch_set_index_buffer = btrcMetalBatchSetIndexBuffer,
			.batch_draw = btrcMetalBatchDraw,
			.batch_draw_indexed = btrcMetalBatchDrawIndexed,
			.batch_draw_indirect = btrcMetalBatchDrawIndirect,
			.batch_present = btrcMetalBatchPresent,
			.fence_state = btrcMetalFenceState,
			.fence_wait = btrcMetalFenceWait,
			.fence_destroy = btrcMetalFenceDestroy,
			.surface_create = btrcMetalSurfaceCreate,
			.surface_configure = btrcMetalSurfaceConfigure,
			.surface_acquire = btrcMetalSurfaceAcquire,
			.surface_discard = btrcMetalSurfaceDiscard,
			.surface_destroy = btrcMetalSurfaceDestroy,
			.blas_gemm = btrcMetalBlasGemm,
			.fused_pipeline_create = btrcMetalFusedPipelineCreate,
			.surface_capabilities = btrcMetalSurfaceCapabilities,
			.fence_gpu_time = btrcMetalFenceGpuTime,
			/* DMA-BUF import is Linux-only. */
			.texture_import_dmabuf = NULL,
			.batch_present_damaged = NULL,
			.texture_create_shared = btrcMetalTextureCreateShared,
			.batch_texture_share = btrcMetalBatchTextureShare,
			.batch_set_blend_constants = btrcMetalBatchSetBlendConstants,
			.batch_set_stencil_reference_separate = btrcMetalBatchSetStencilReferenceSeparate,
			.occlusion_pool_create = btrcMetalOcclusionPoolCreate,
			.occlusion_pool_destroy = btrcMetalOcclusionPoolDestroy,
			.occlusion_pool_reset = btrcMetalOcclusionPoolReset,
			.batch_occlusion_reset = btrcMetalBatchOcclusionReset,
			.batch_occlusion_begin = btrcMetalBatchOcclusionBegin,
			.batch_occlusion_end = btrcMetalBatchOcclusionEnd,
			.occlusion_pool_read = btrcMetalOcclusionPoolRead,
			/* Metal SHARED buffers are directly host-mapped without a mirror copy. */
			.buffer_set_readback_limit = NULL,
			.batch_note_readback_range = NULL,
		},
	};
	return &driver.base;
}
