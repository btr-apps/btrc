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

struct MetalCopy;
struct MetalTransfer;
static void btrcMetalCopyPlane(void* encoder, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination,
	const struct MetalCopy* copy);
static void btrcMetalTransferPlane(void* encoder, void* buffer, const BtrcGpuTextureRegion* region,
	const struct MetalTransfer* transfer, bool upload);
static void btrcMetalUnhold(void* object);
static void btrcMetalRetire(void* object, uint64_t serial);
static void btrcMetalDeviceRelease(BtrcGpuDevice* device);
static bool btrcMetalRecycleBatch(BtrcGpuBatch* batch);
static void btrcMetalFinishEncoder(void* encoder);
static void* btrcMetalStartEncoder(void* commands, bool compute);
static void btrcMetalClearColor(void* pass, uint32_t index);
static void btrcMetalApplyColor(void* pass, uint32_t index, const BtrcGpuColorAttachment* color, bool preserve);
static void btrcMetalApplyDepth(void* pass, const BtrcGpuDepthStencilAttachment* depth, bool stencil);
static bool btrcMetalConstant(void* constants, uint32_t index, uint32_t type, uint64_t bits);
static uint64_t btrcMetalNow(void);
static void btrcMetalFail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) __attribute__((format(printf, 3, 4)));
static bool btrcMetalHasIOSurface(void);
static void* btrcMetalOpenShared(const BtrcGpuTextureDescriptor* descriptor, uint32_t fourcc, uint32_t bytes, uint64_t stride, uint64_t size);
static size_t btrcMetalSharedPitch(void* surface, size_t fallback);
static void* btrcMetalWrapShared(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor, void* surface);
static void btrcMetalSetAttachment(void* attachments, uint32_t index, uint32_t format, const BtrcGpuBlendState* blend);
static void btrcMetalSetAttribute(void* layout, const BtrcGpuVertexAttribute* attribute, uint32_t slot);
static void btrcMetalSetStream(void* layout, uint32_t slot, uint32_t stride, bool instance);
static uint64_t btrcMetalGpuEndLoad(BtrcGpuDevice* device);
static bool btrcMetalGpuEndAdvance(BtrcGpuDevice* device, uint64_t* expected, uint64_t end);
static void btrcMetalReportExecution(BtrcGpuDevice* device, uint64_t gpuNs, bool failed);
static void btrcMetalPublishFence(BtrcGpuFence* fence, int state, uint64_t gpuNs);
static void btrcMetalFenceRelease(BtrcGpuFence* fence);
static void btrcMetalCompletePresent(BtrcGpuSurface* surface);
static void btrcMetalCloseBatch(uint64_t serial);
static void btrcMetalCompleteDevice(BtrcGpuDevice* device);
static void btrcMetalSetBuffer(BtrcGpuBatch* batch, int target, void* handle, uint64_t offset, uint32_t index);
static void btrcMetalSetBytes(BtrcGpuBatch* batch, int target, const void* bytes, uint32_t size, uint32_t index);
static void btrcMetalSetTexture(BtrcGpuBatch* batch, int target, void* handle, uint32_t index);
static void btrcMetalSetSampler(BtrcGpuBatch* batch, int target, void* handle, uint32_t index);
static void* btrcMetalDefaultSampler(BtrcGpuBatch* batch);
static BtrcGpuPipeline* btrcMetalComputePipelineCreate(BtrcGpuDevice* device, const BtrcGpuShaderDescriptor* shader, BtrcGpuError* error);

/* Keep the policy's typed diagnostics visible to Clang's format checker. */
#define btrcMetalFailPlain(error, status, message) btrcMetalFail(error, status, "%s", message)
#define btrcMetalFailIndex btrcMetalFail
#define btrcMetalFailConstant btrcMetalFail
#define btrcMetalFailSize btrcMetalFail
#define btrcMetalFailTexture btrcMetalFail
#define btrcMetalFailGroup(error, status, message, name, count, limit) \
	btrcMetalFail(error, status, message, name, (unsigned long long)(count), (unsigned long)(limit))
#include "MetalPolicy.generated.h"
#undef btrcMetalFailPlain
#undef btrcMetalFailIndex
#undef btrcMetalFailConstant
#undef btrcMetalFailSize
#undef btrcMetalFailTexture
#undef btrcMetalFailGroup

struct BtrcGpuDevice {
	atomic_int references;
	void* device;         /* id<MTLDevice> */
	void* queue;          /* id<MTLCommandQueue> */
	void* defaultSampler; /* id<MTLSamplerState> */
	void* depthDisabled;  /* id<MTLDepthStencilState> */
	void* binaryArchive;  /* id<MTLBinaryArchive>, or NULL */
	char archivePath[1024];
	pthread_mutex_t archiveLock;
	MetalArchive archive;
	BtrcGpuDeviceInfo info;
	pthread_mutex_t lock;
	pthread_cond_t idle;
	atomic_uint_least64_t pending;       /* batches submitted and not yet completed */
	atomic_uint_least32_t idleWaiters;   /* threads waiting inside device_wait_idle */
	atomic_uint_least64_t lastGpuEndBits; /* IEEE-754 bits of latest GPUEndTime */
};

struct BtrcGpuOcclusionPool {
	void* buffer; /* id<MTLBuffer>, MTLResourceStorageModeShared, 8 bytes/slot */
	uint32_t count;
};

struct BtrcGpuPipeline {
	void* state;        /* id<MTLComputePipelineState> or id<MTLRenderPipelineState> */
	void* depthStencil; /* id<MTLDepthStencilState>, render only */
	MetalBindings bindings;
	MTLSize threadsPerGroup;
	MTLSize objectThreadsPerGroup;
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
	MetalSubmission submission;       /* held while the command buffer runs */
	atomic_uint_least64_t gpuNs;      /* GPU time or BTRC_GPU_EXECUTION_UNAVAILABLE */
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

static pthread_mutex_t gBtrcMetalPoolLock = PTHREAD_MUTEX_INITIALIZER;
static MetalPool gBtrcMetalPool;

/* ------------------------------------------------------------------ */
/* Object lifetime, errors and time                                    */
/* ------------------------------------------------------------------ */

static void* btrcMetalHold(id object) {
	return object == nil ? NULL : (void*)CFBridgingRetain(object);
}

static void btrcMetalUnhold(void* object) {
	if (object != NULL) { CFRelease((CFTypeRef)object); }
}

static pthread_mutex_t gBtrcMetalRetireLock = PTHREAD_MUTEX_INITIALIZER;
static MetalLifetime gBtrcMetalLifetime;

static uint64_t btrcMetalOpenBatch(void) {
	pthread_mutex_lock(&gBtrcMetalRetireLock);
	uint64_t serial = metalBegin(&gBtrcMetalLifetime);
	pthread_mutex_unlock(&gBtrcMetalRetireLock);
	return serial;
}

static void btrcMetalCloseBatch(uint64_t serial) {
	if (serial == 0u) { return; }
	pthread_mutex_lock(&gBtrcMetalRetireLock);
	metalFinish(&gBtrcMetalLifetime, serial);
	pthread_mutex_unlock(&gBtrcMetalRetireLock);
}

static void btrcMetalRetire(void* object, uint64_t serial) {
	if (object == NULL) { return; }
	pthread_mutex_lock(&gBtrcMetalRetireLock);
	bool release = metalReleaseNow(&gBtrcMetalLifetime, object, serial);
	pthread_mutex_unlock(&gBtrcMetalRetireLock);
	if (release) { btrcMetalUnhold(object); }
}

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
			if (!metalArchiveFits(existingSize, maxBytes)) {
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
			if (device->binaryArchive != NULL && device->archive.dirty && device->archivePath[0] != '\0') {
				char tmpPath[1280];
				if (btrc_gpu_cache_temp_path(device->archivePath, tmpPath, sizeof tmpPath)) {
					NSURL* tmpUrl = [NSURL fileURLWithPath:[NSString stringWithUTF8String:tmpPath]];
					NSError* saveError = nil;
					id<MTLBinaryArchive> archive = BTRC_METAL(id<MTLBinaryArchive>, device->binaryArchive);
					if ([archive serializeToURL:tmpUrl error:&saveError]) {
						size_t serializedSize = 0u;
						if (btrc_gpu_cache_file_size(tmpPath, &serializedSize) && metalArchiveFits(serializedSize, maxBytes)) {
							if (rename(tmpPath, device->archivePath) == 0) {
								device->archive.dirty = false;
							} else {
								unlink(tmpPath);
							}
						} else {
							/* Refusing to persist an oversized archive keeps startup RSS bounded. */
							unlink(tmpPath);
							btrc_gpu_cache_remove(device->archivePath);
							device->archive.dirty = false;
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
	bool kept = metalKeepFence(&gBtrcMetalPool, fence);
	pthread_mutex_unlock(&gBtrcMetalPoolLock);
	if (kept) { return; }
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
	bool msl31 = false, atomicTextures = false, mesh = false;
	if (@available(macOS 14.0, iOS 17.0, *)) {
		msl31 = true;
		atomicTextures = [device supportsFamily:MTLGPUFamilyApple6];
	}
	if (@available(macOS 13.0, iOS 16.0, *)) {
		mesh = [device supportsFamily:MTLGPUFamilyMetal3] || [device supportsFamily:MTLGPUFamilyApple7];
	}
	snprintf(info->name, sizeof info->name, "%s", device.name.UTF8String);
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
	/* The Mac2 family is how an Intel Mac's GPU answers. */
	bool large = [device supportsFamily:MTLGPUFamilyApple3] || [device supportsFamily:MTLGPUFamilyMac2];
#pragma clang diagnostic pop
	metalDescribeDevice(info, msl31, atomicTextures, mesh, device.hasUnifiedMemory, MPSSupportsMTLDevice(device),
		btrcMetalHasIOSurface(), large, device.maxBufferLength, device.recommendedMaxWorkingSetSize,
		(uint32_t)device.maxThreadsPerThreadgroup.width);
	info->maxSampleCount = 1u;
	for (uint32_t count = 8u; count > 1u; count /= 2u) {
		if ([device supportsTextureSampleCount:count]) {
			info->maxSampleCount = count;
			break;
		}
	}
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
		uint64_t size = descriptor->size;
		uint64_t length = metalWrapLength((uintptr_t)bytes, size, (uint64_t)getpagesize(), error);
		if (length == 0u) { return NULL; }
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

static MTLTextureType btrcMetalTextureType(uint32_t dimension) {
	switch (dimension) {
	case BTRC_GPU_TEXTURE_1D: return MTLTextureType1D;
	case BTRC_GPU_TEXTURE_1D_ARRAY: return MTLTextureType1DArray;
	case BTRC_GPU_TEXTURE_2D_ARRAY: return MTLTextureType2DArray;
	case BTRC_GPU_TEXTURE_3D: return MTLTextureType3D;
	case BTRC_GPU_TEXTURE_CUBE: return MTLTextureTypeCube;
	case BTRC_GPU_TEXTURE_CUBE_ARRAY: return MTLTextureTypeCubeArray;
	case BTRC_GPU_TEXTURE_2D_MS: return MTLTextureType2DMultisample;
	default: return MTLTextureType2D;
	}
}

static MTLTextureUsage btrcMetalTextureUsage(uint32_t flags) {
	MTLTextureUsage usage = MTLTextureUsageShaderRead;
	if ((flags & BTRC_GPU_TEXTURE_STORAGE) != 0u) { usage |= MTLTextureUsageShaderWrite; }
	if ((flags & BTRC_GPU_TEXTURE_RENDER_TARGET) != 0u) { usage |= MTLTextureUsageRenderTarget; }
	return usage;
}

static BtrcGpuTexture* btrcMetalTextureCreate(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		MetalTextureLayout layout;
		if (!metalTextureLayout(descriptor, device->info.features, &layout, error)) { return NULL; }
		MTLTextureDescriptor* texture = [[MTLTextureDescriptor alloc] init];
		texture.pixelFormat = btrcMetalPixelFormat(descriptor->format);
		texture.textureType = btrcMetalTextureType(layout.dimension);
		texture.width = descriptor->width;
		texture.height = layout.height;
		texture.mipmapLevelCount = descriptor->mipLevels;
		texture.depth = layout.depth;
		texture.arrayLength = layout.layers;
		texture.sampleCount = layout.samples;
		MTLTextureUsage usage = btrcMetalTextureUsage(descriptor->usage);
		if (layout.atomicAccess) {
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

static void* btrcMetalOpenShared(const BtrcGpuTextureDescriptor* descriptor, uint32_t fourcc,
	uint32_t bytes, uint64_t stride, uint64_t size) {
	NSDictionary* properties = @{
		@"IOSurfaceWidth": @(descriptor->width),
		@"IOSurfaceHeight": @(descriptor->height),
		@"IOSurfaceBytesPerElement": @(bytes),
		@"IOSurfaceBytesPerRow": @(stride),
		@"IOSurfaceAllocSize": @(size),
		@"IOSurfacePixelFormat": @(fourcc),
	};
	return gBtrcMetalIOSurfaceCreate((__bridge CFDictionaryRef)properties);
}

static size_t btrcMetalSharedPitch(void* surface, size_t fallback) {
	return gBtrcMetalIOSurfaceGetBytesPerRow != NULL ? gBtrcMetalIOSurfaceGetBytesPerRow(surface) : fallback;
}

static void* btrcMetalWrapShared(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor, void* surface) {
	MTLTextureDescriptor* texture = [[MTLTextureDescriptor alloc] init];
	texture.textureType = MTLTextureType2D;
	texture.pixelFormat = btrcMetalPixelFormat(descriptor->format);
	texture.width = descriptor->width;
	texture.height = descriptor->height;
	texture.mipmapLevelCount = 1u;
	texture.usage = btrcMetalTextureUsage(descriptor->usage);
	texture.storageMode = MTLStorageModeShared;
	id<MTLTexture> created = [BTRC_METAL(id<MTLDevice>, device->device) newTextureWithDescriptor:texture
		iosurface:(IOSurfaceRef)surface plane:0];
	if (created != nil && descriptor->label != NULL) { created.label = [NSString stringWithUTF8String:descriptor->label]; }
	void* held = btrcMetalHold(created);
	BTRC_METAL_DROP(created);
	BTRC_METAL_DROP(texture);
	return held;
}

static BtrcGpuTexture* btrcMetalTextureCreateShared(BtrcGpuDevice* device, const BtrcGpuTextureDescriptor* descriptor,
	BtrcGpuSharedTexture* shared, BtrcGpuError* error) {
	@autoreleasepool {
		BtrcGpuTexture* record = metalCreateShared(device, descriptor, shared, error);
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

static bool btrcMetalConstant(void* handle, uint32_t index, uint32_t type, uint64_t bits) {
	MTLDataType dataType = btrcMetalSpecializationType(type);
	if (dataType == MTLDataTypeNone) { return false; }
	[BTRC_METAL(MTLFunctionConstantValues*, handle) setConstantValue:&bits type:dataType atIndex:index];
	return true;
}

/* The shader's Metal function, +1, from its metallib payload when it has
 * one and from its MSL source otherwise. */
NS_RETURNS_RETAINED static id<MTLFunction> btrcMetalFunction(BtrcGpuDevice* device, const BtrcGpuShaderDescriptor* shader, BtrcGpuError* error) {
	if ((shader->requiredFeatures & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) != 0u &&
		(device->info.features & BTRC_GPU_FEATURE_TEXTURE_ATOMIC) == 0u) {
		btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: shader '%s' needs texture atomics", shader->name);
		return nil;
	}
	const BtrcGpuShaderPayload* payload = metalPayload(shader, false);
	if (payload == NULL) {
		btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: shader '%s' has no MSL or metallib payload", shader->name);
		return nil;
	}
	id<MTLDevice> metal = BTRC_METAL(id<MTLDevice>, device->device);
	NSError* failure = nil;
	id<MTLLibrary> library = nil;
	if (payload->format == BTRC_GPU_PAYLOAD_METALLIB) {
		dispatch_data_t data = dispatch_data_create(payload->data, (size_t)payload->size, NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
		library = [metal newLibraryWithData:data error:&failure];
		BTRC_METAL_DROP(data);
	} else {
		NSString* text = [NSString stringWithUTF8String:(const char*)payload->data];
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
		if (!metalSpecialize((__bridge void*)constants, shader, error)) {
			BTRC_METAL_DROP(constants);
			BTRC_METAL_DROP(library);
			return nil;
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

static MTLSize btrcMetalThreadgroupSize(const BtrcGpuShaderDescriptor* shader) {
	if (shader == NULL) { return MTLSizeMake(1, 1, 1); }
	return MTLSizeMake(shader->workgroupSize[0], shader->workgroupSize[1], shader->workgroupSize[2]);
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
						if (metalArchiveAccepts(&device->archive) && [archive addComputePipelineFunctionsWithDescriptor:desc error:&addError]) {
							metalArchiveAdded(&device->archive);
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
		if (!metalGroupFits(shader, state.maxTotalThreadsPerThreadgroup, error)) {
			BTRC_METAL_DROP(state);
			return NULL;
		}
		BtrcGpuPipeline* pipeline = calloc(1, sizeof *pipeline);
		if (pipeline == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a pipeline record");
		} else {
			pipeline->state = btrcMetalHold(state);
			pipeline->bindings = metalPipelineBindings(shader, NULL, NULL);
			pipeline->threadsPerGroup = btrcMetalThreadgroupSize(shader);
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

static void btrcMetalSetAttachment(void* attachments, uint32_t index, uint32_t format, const BtrcGpuBlendState* blend) {
	MTLRenderPipelineColorAttachmentDescriptorArray* colors = BTRC_METAL(MTLRenderPipelineColorAttachmentDescriptorArray*, attachments);
	MTLRenderPipelineColorAttachmentDescriptor* attachment = colors[index];
	attachment.pixelFormat = btrcMetalPixelFormat(format);
	attachment.writeMask = btrcMetalColorWriteMask(blend->colorWriteMask);
	attachment.blendingEnabled = blend->blendEnable;
	if (blend->blendEnable) {
		attachment.sourceRGBBlendFactor = btrcMetalBlendFactor(blend->srcColor);
		attachment.destinationRGBBlendFactor = btrcMetalBlendFactor(blend->dstColor);
		attachment.rgbBlendOperation = btrcMetalBlendOperation(blend->colorOp);
		attachment.sourceAlphaBlendFactor = btrcMetalBlendFactor(blend->srcAlpha);
		attachment.destinationAlphaBlendFactor = btrcMetalBlendFactor(blend->dstAlpha);
		attachment.alphaBlendOperation = btrcMetalBlendOperation(blend->alphaOp);
	}
}

static void btrcMetalSetAttribute(void* layout, const BtrcGpuVertexAttribute* attribute, uint32_t slot) {
	MTLVertexAttributeDescriptor* target = BTRC_METAL(MTLVertexDescriptor*, layout).attributes[attribute->location];
	target.format = btrcMetalVertexFormat(attribute->format);
	target.offset = attribute->offset;
	target.bufferIndex = slot;
}

static void btrcMetalSetStream(void* layout, uint32_t slot, uint32_t stride, bool instance) {
	MTLVertexBufferLayoutDescriptor* buffer = BTRC_METAL(MTLVertexDescriptor*, layout).layouts[slot];
	buffer.stride = stride;
	buffer.stepFunction = instance ? MTLVertexStepFunctionPerInstance : MTLVertexStepFunctionPerVertex;
	buffer.stepRate = 1;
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
	const BtrcGpuShaderDescriptor* object, const MetalRenderLayout* layout, BtrcGpuError* error) {
	if (state == nil) {
		btrcMetalFail(error, BTRC_GPU_SHADER_REJECTED, "Metal: no render pipeline for '%s' and '%s': %s",
			input->name, descriptor->pixel != NULL ? descriptor->pixel->name : "<none>", btrcMetalReason(failure));
		return NULL;
	}
	MTLDepthStencilDescriptor* depth = [[MTLDepthStencilDescriptor alloc] init];
	if (layout->depth != BTRC_GPU_FORMAT_UNDEFINED) {
		depth.depthCompareFunction = btrcMetalCompare(descriptor->depthCompare);
		depth.depthWriteEnabled = descriptor->depthWrite;
	}
	if (layout->stencilTest) {
		MTLStencilDescriptor* front = [[MTLStencilDescriptor alloc] init];
		MTLStencilDescriptor* back = [[MTLStencilDescriptor alloc] init];
		btrcMetalStencilFace(front, &descriptor->stencilFront, descriptor->stencilReadMask, descriptor->stencilWriteMask);
		btrcMetalStencilFace(back, &descriptor->stencilBack, layout->backRead, layout->backWrite);
		depth.frontFaceStencil = front;
		depth.backFaceStencil = back;
		BTRC_METAL_DROP(front);
		BTRC_METAL_DROP(back);
	}
	id<MTLDepthStencilState> depthState = [metal newDepthStencilStateWithDescriptor:depth];

	BtrcGpuPipeline* record = depthState == nil ? NULL : calloc(1, sizeof *record);
	if (record == NULL) {
		btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a pipeline record");
	} else {
		record->state = btrcMetalHold(state);
		record->depthStencil = btrcMetalHold(depthState);
		record->bindings = metalPipelineBindings(input, descriptor->pixel, object);
		if (input->stage == BTRC_GPU_STAGE_MESH) {
			record->threadsPerGroup = btrcMetalThreadgroupSize(input);
			record->objectThreadsPerGroup = btrcMetalThreadgroupSize(object);
		}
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

static BtrcGpuPipeline* btrcMetalRenderStagesCreate(BtrcGpuDevice* device, const BtrcGpuRenderPipelineDescriptor* descriptor,
	const BtrcGpuRenderStages* stages, BtrcGpuError* error) {
	if (@available(macOS 13.0, iOS 16.0, *)) {
		@autoreleasepool {
			if (!metalMeshSupported(device->info.features, descriptor, stages, error)) { return NULL; }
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
			MetalRenderLayout targets = metalRenderLayout(descriptor, (__bridge void*)pipeline.colorAttachments);
			pipeline.rasterSampleCount = targets.samples;
			pipeline.depthAttachmentPixelFormat = btrcMetalPixelFormat(targets.depth);
			pipeline.stencilAttachmentPixelFormat = btrcMetalPixelFormat(targets.stencil);
			NSError* failure = nil;
			id<MTLRenderPipelineState> state = [metal newRenderPipelineStateWithMeshDescriptor:pipeline
				options:MTLPipelineOptionNone reflection:nil error:&failure];
			BtrcGpuPipeline* record = NULL;
			if (state != nil && (!metalGroupFits(stages->mesh, state.maxTotalThreadsPerMeshThreadgroup, error)
				|| (object != nil && !metalGroupFits(stages->object, state.maxTotalThreadsPerObjectThreadgroup, error)))) {
				BTRC_METAL_DROP(state);
			} else {
				record = btrcMetalRenderRecord(metal, state, failure, descriptor, stages->mesh, stages->object, &targets, error);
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
		MetalRenderLayout targets = metalRenderLayout(descriptor, (__bridge void*)pipeline.colorAttachments);
		pipeline.rasterSampleCount = targets.samples;
		pipeline.depthAttachmentPixelFormat = btrcMetalPixelFormat(targets.depth);
		pipeline.stencilAttachmentPixelFormat = btrcMetalPixelFormat(targets.stencil);
		const BtrcGpuShaderDescriptor* shader = descriptor->vertex;
		if (shader->attributeCount > 0u) {
			MTLVertexDescriptor* layout = [MTLVertexDescriptor vertexDescriptor];
			metalVertexLayout(shader, (__bridge void*)layout);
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
						if (metalArchiveAccepts(&device->archive) && [archive addRenderPipelineFunctionsWithDescriptor:pipeline error:&addError]) {
							metalArchiveAdded(&device->archive);
						}
						pthread_mutex_unlock(&device->archiveLock);
					}
				}
			}
		}
		if (state == nil && failure == nil) {
			state = [metal newRenderPipelineStateWithDescriptor:pipeline error:&failure];
		}

		BtrcGpuPipeline* record = btrcMetalRenderRecord(metal, state, failure, descriptor, descriptor->vertex, NULL, &targets, error);
		BTRC_METAL_DROP(pipeline);
		BTRC_METAL_DROP(pixel);
		BTRC_METAL_DROP(vertex);
		return record;
	}
}

static void btrcMetalPipelineDestroy(BtrcGpuPipeline* pipeline) {
	if (pipeline == NULL) { return; }
	btrcMetalRetire(pipeline->depthStencil, 0u);
	btrcMetalRetire(pipeline->state, 0u);
	free(pipeline);
}

/* ------------------------------------------------------------------ */
/* Batches: encoders                                                   */
/* ------------------------------------------------------------------ */

static void btrcMetalFinishEncoder(void* encoder) {
	[BTRC_METAL(id<MTLCommandEncoder>, encoder) endEncoding];
	btrcMetalUnhold(encoder);
}

static void* btrcMetalStartEncoder(void* handle, bool compute) {
	id<MTLCommandBuffer> commands = BTRC_METAL(id<MTLCommandBuffer>, handle);
	if (compute) { return btrcMetalHold([commands computeCommandEncoder]); }
	return btrcMetalHold([commands blitCommandEncoder]);
}

static id<MTLComputeCommandEncoder> btrcMetalComputeEncoder(BtrcGpuBatch* batch) {
	return BTRC_METAL(id<MTLComputeCommandEncoder>, metalEncoder(batch, METAL_ENCODER_COMPUTE));
}

static id<MTLBlitCommandEncoder> btrcMetalBlitEncoder(BtrcGpuBatch* batch) {
	return BTRC_METAL(id<MTLBlitCommandEncoder>, metalEncoder(batch, METAL_ENCODER_BLIT));
}

static BtrcGpuBatch* btrcMetalBatchTake(void) {
	pthread_mutex_lock(&gBtrcMetalPoolLock);
	BtrcGpuBatch* batch = metalTakeBatch(&gBtrcMetalPool);
	pthread_mutex_unlock(&gBtrcMetalPoolLock);
	return batch == NULL ? calloc(1, sizeof *batch) : batch;
}

static bool btrcMetalRecycleBatch(BtrcGpuBatch* batch) {
	pthread_mutex_lock(&gBtrcMetalPoolLock);
	bool kept = metalKeepBatch(&gBtrcMetalPool, batch);
	pthread_mutex_unlock(&gBtrcMetalPoolLock);
	return kept;
}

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

static void btrcMetalBatchDiscard(BtrcGpuBatch* batch) {
	if (batch == NULL) { return; }
	@autoreleasepool { metalCancel(batch); }
}

static uint64_t btrcMetalGpuEndLoad(BtrcGpuDevice* device) {
	return atomic_load_explicit(&device->lastGpuEndBits, memory_order_relaxed);
}

static bool btrcMetalGpuEndAdvance(BtrcGpuDevice* device, uint64_t* expected, uint64_t end) {
	return atomic_compare_exchange_weak_explicit(&device->lastGpuEndBits, expected, end, memory_order_relaxed, memory_order_relaxed);
}

static void btrcMetalReportExecution(BtrcGpuDevice* device, uint64_t gpuNs, bool hadError) {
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
			legacyTel->recordGpuExec(metalGpuMilliseconds(gpuNs), hadError ? 1 : 0);
			legacyTel->recordAllocatedBytes(allocBytes);
		}
	}
}

/* Runs once per finished command buffer, on a Metal thread. */
static void btrcMetalFenceComplete(BtrcGpuFence* fence, id<MTLCommandBuffer> completed) {
	bool hadError = completed.status != MTLCommandBufferStatusCompleted;
	uint64_t gpuNs = BTRC_GPU_EXECUTION_UNAVAILABLE;
	if (@available(macOS 10.15, iOS 10.3, *)) {
		gpuNs = metalGpuTime(fence->submission.device, completed.GPUStartTime, completed.GPUEndTime, hadError);
	}
	if (hadError) {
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
	}
	metalComplete(fence, &fence->submission, hadError, gpuNs);
}

static void btrcMetalPublishFence(BtrcGpuFence* fence, int state, uint64_t gpuNs) {
	atomic_store_explicit(&fence->gpuNs, gpuNs, memory_order_relaxed);
	atomic_store_explicit(&fence->state, state, memory_order_seq_cst);
	if (atomic_load_explicit(&fence->waiters, memory_order_seq_cst) > 0u) {
		pthread_mutex_lock(&fence->lock);
		pthread_cond_broadcast(&fence->changed);
		pthread_mutex_unlock(&fence->lock);
	}
}

static void btrcMetalCompletePresent(BtrcGpuSurface* surface) {
	atomic_fetch_sub(&surface->inFlight, 1);
	btrcMetalSurfaceRelease(surface);
}

static void btrcMetalCompleteDevice(BtrcGpuDevice* device) {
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
	BtrcGpuFence* fence = metalTakeFence(&gBtrcMetalPool);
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
	return fence;
}

static BtrcGpuFence* btrcMetalBatchSubmit(BtrcGpuBatch* batch, BtrcGpuError* error) {
	@autoreleasepool {
		btrcMetalEndEncoders(batch);
		BtrcGpuFence* fence = btrcMetalFenceTake();
		if (fence == NULL) {
			btrcMetalFail(error, BTRC_GPU_OUT_OF_MEMORY, "Metal: cannot allocate a fence");
			metalCancel(batch);
			return NULL;
		}
		atomic_fetch_add_explicit(&batch->device->pending, 1u, memory_order_acq_rel);
		id<MTLCommandBuffer> commands = BTRC_METAL(id<MTLCommandBuffer>, batch->commands);
#if !TARGET_OS_SIMULATOR
		/* Simulator drawables do not offer presentation callbacks. */
		if (@available(macOS 10.15.4, iOS 10.3, *)) {
			BtrcGpuSurface* surface = batch->presentedSurface;
			if (surface != NULL && batch->presentedDrawable != NULL && surface->presentedHandler != NULL) {
				CAMetalLayer* layer = BTRC_METAL(CAMetalLayer*, surface->layer);
				if (layer.superlayer != nil) {
					atomic_fetch_add(&surface->references, 1);
					atomic_fetch_add(&surface->unpresented, 1);
					atomic_store(&surface->lastPresentNs, btrcMetalNow());
					id<CAMetalDrawable> drawable = BTRC_METAL(id<CAMetalDrawable>, batch->presentedDrawable);
					[drawable addPresentedHandler:BTRC_METAL(MTLDrawablePresentedHandler, surface->presentedHandler)];
				}
			}
		}
#endif
		fence->submission = metalSubmit(batch);
		[commands addCompletedHandler:BTRC_METAL(MTLCommandBufferHandler, fence->completion)];
		[commands commit];
		btrcMetalBatchFree(batch);
		return fence;
	}
}

/* ------------------------------------------------------------------ */
/* Batches: binding a typed call's arguments                           */
/* ------------------------------------------------------------------ */

static void btrcMetalSetBuffer(BtrcGpuBatch* batch, int target, void* handle, uint64_t offset, uint32_t index) {
	id<MTLBuffer> buffer = BTRC_METAL(id<MTLBuffer>, handle);
	if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->encoder) setBuffer:buffer offset:(NSUInteger)offset atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setVertexBuffer:buffer offset:(NSUInteger)offset atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder);
			if (target == BTRC_METAL_MESH) { [encoder setMeshBuffer:buffer offset:(NSUInteger)offset atIndex:index]; }
			else { [encoder setObjectBuffer:buffer offset:(NSUInteger)offset atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setFragmentBuffer:buffer offset:(NSUInteger)offset atIndex:index];
	}
}

static void btrcMetalSetBytes(BtrcGpuBatch* batch, int target, const void* bytes, uint32_t size, uint32_t index) {
	if (size > METAL_INLINE_UNIFORM_LIMIT) {
		id<MTLBuffer> block = [BTRC_METAL(id<MTLDevice>, batch->device->device) newBufferWithBytes:bytes length:size
			options:MTLResourceStorageModeShared];
		btrcMetalSetBuffer(batch, target, (__bridge void*)block, 0u, index);
		btrcMetalRetire(btrcMetalHold(block), batch->serial);
		BTRC_METAL_DROP(block);
	} else if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->encoder) setBytes:bytes length:size atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setVertexBytes:bytes length:size atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder);
			if (target == BTRC_METAL_MESH) { [encoder setMeshBytes:bytes length:size atIndex:index]; }
			else { [encoder setObjectBytes:bytes length:size atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setFragmentBytes:bytes length:size atIndex:index];
	}
}

static void btrcMetalSetTexture(BtrcGpuBatch* batch, int target, void* handle, uint32_t index) {
	id<MTLTexture> texture = BTRC_METAL(id<MTLTexture>, handle);
	if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->encoder) setTexture:texture atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setVertexTexture:texture atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder);
			if (target == BTRC_METAL_MESH) { [encoder setMeshTexture:texture atIndex:index]; }
			else { [encoder setObjectTexture:texture atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setFragmentTexture:texture atIndex:index];
	}
}

static void btrcMetalSetSampler(BtrcGpuBatch* batch, int target, void* handle, uint32_t index) {
	id<MTLSamplerState> sampler = BTRC_METAL(id<MTLSamplerState>, handle);
	if (target == BTRC_METAL_COMPUTE) {
		[BTRC_METAL(id<MTLComputeCommandEncoder>, batch->encoder) setSamplerState:sampler atIndex:index];
	} else if (target == BTRC_METAL_VERTEX) {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setVertexSamplerState:sampler atIndex:index];
	} else if (target == BTRC_METAL_MESH || target == BTRC_METAL_OBJECT) {
		if (@available(macOS 13.0, iOS 16.0, *)) {
			id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder);
			if (target == BTRC_METAL_MESH) { [encoder setMeshSamplerState:sampler atIndex:index]; }
			else { [encoder setObjectSamplerState:sampler atIndex:index]; }
		}
	} else {
		[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setFragmentSamplerState:sampler atIndex:index];
	}
}

static void* btrcMetalDefaultSampler(BtrcGpuBatch* batch) {
	return batch->device->defaultSampler;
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
		btrcMetalBind(batch, &pipeline->bindings, arguments);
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
		btrcMetalBind(batch, &pipeline->bindings, arguments);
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

static bool btrcMetalIs3D(id<MTLTexture> texture) { return texture.textureType == MTLTextureType3D; }

static void btrcMetalCopyPlane(void* encoder, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination,
	const MetalCopy* copy) {
	[BTRC_METAL(id<MTLBlitCommandEncoder>, encoder)
		copyFromTexture:BTRC_METAL(id<MTLTexture>, source->texture->texture)
		sourceSlice:copy->fromSlice sourceLevel:source->mipLevel sourceOrigin:MTLOriginMake(source->x, source->y, copy->fromZ)
		sourceSize:MTLSizeMake(source->width, source->height, copy->depth)
		toTexture:BTRC_METAL(id<MTLTexture>, destination->texture->texture)
		destinationSlice:copy->toSlice destinationLevel:destination->mipLevel
		destinationOrigin:MTLOriginMake(destination->x, destination->y, copy->toZ)];
}

static bool btrcMetalBatchCopyTexture(BtrcGpuBatch* batch, const BtrcGpuTextureRegion* source, const BtrcGpuTextureRegion* destination,
	BtrcGpuError* error) {
	(void)error;
	@autoreleasepool {
		id<MTLTexture> from = BTRC_METAL(id<MTLTexture>, source->texture->texture);
		id<MTLTexture> to = BTRC_METAL(id<MTLTexture>, destination->texture->texture);
		metalTextureCopy(metalEncoder(batch, METAL_ENCODER_BLIT), source, destination, btrcMetalIs3D(from), btrcMetalIs3D(to));
		return true;
	}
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

static void btrcMetalTransferPlane(void* handle, void* bufferHandle, const BtrcGpuTextureRegion* region,
	const MetalTransfer* transfer, bool upload) {
	id<MTLBlitCommandEncoder> encoder = BTRC_METAL(id<MTLBlitCommandEncoder>, handle);
	id<MTLBuffer> buffer = BTRC_METAL(id<MTLBuffer>, bufferHandle);
	id<MTLTexture> texture = BTRC_METAL(id<MTLTexture>, region->texture->texture);
	MTLSize size = MTLSizeMake(region->width, region->height, transfer->depth);
	MTLOrigin origin = MTLOriginMake(region->x, region->y, transfer->originZ);
	if (upload) {
		[encoder copyFromBuffer:buffer sourceOffset:(NSUInteger)transfer->offset
			sourceBytesPerRow:transfer->rowBytes sourceBytesPerImage:transfer->imageBytes
			sourceSize:size toTexture:texture destinationSlice:transfer->slice destinationLevel:region->mipLevel
			destinationOrigin:origin options:btrcMetalBlitOptions(region)];
	} else {
		[encoder copyFromTexture:texture sourceSlice:transfer->slice sourceLevel:region->mipLevel
			sourceOrigin:origin sourceSize:size toBuffer:buffer destinationOffset:(NSUInteger)transfer->offset
			destinationBytesPerRow:transfer->rowBytes destinationBytesPerImage:transfer->imageBytes
			options:btrcMetalBlitOptions(region)];
	}
}

static bool btrcMetalTransfer(BtrcGpuBatch* batch, BtrcGpuBuffer* buffer, const BtrcGpuTexelLayout* layout,
	const BtrcGpuTextureRegion* region, bool upload) {
	@autoreleasepool {
		id<MTLTexture> texture = BTRC_METAL(id<MTLTexture>, region->texture->texture);
		metalTransfer(metalEncoder(batch, METAL_ENCODER_BLIT), buffer->buffer, layout, region,
			btrcMetalIs3D(texture), btrcMetalIs1D(texture), upload);
		return true;
	}
}

static bool btrcMetalBatchCopyBufferToTexture(BtrcGpuBatch* batch, BtrcGpuBuffer* source, const BtrcGpuTexelLayout* layout,
	const BtrcGpuTextureRegion* destination, BtrcGpuError* error) {
	(void)error;
	return btrcMetalTransfer(batch, source, layout, destination, true);
}

static bool btrcMetalBatchCopyTextureToBuffer(BtrcGpuBatch* batch, const BtrcGpuTextureRegion* source, BtrcGpuBuffer* destination,
	const BtrcGpuTexelLayout* layout, BtrcGpuError* error) {
	(void)error;
	return btrcMetalTransfer(batch, destination, layout, source, false);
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

static void btrcMetalClearColor(void* handle, uint32_t index) {
	MTLRenderPassColorAttachmentDescriptor* attachment = BTRC_METAL(MTLRenderPassDescriptor*, handle).colorAttachments[index];
	attachment.texture = nil;
	attachment.resolveTexture = nil;
}

static void btrcMetalApplyColor(void* handle, uint32_t index, const BtrcGpuColorAttachment* color, bool preserve) {
	MTLRenderPassColorAttachmentDescriptor* attachment = BTRC_METAL(MTLRenderPassDescriptor*, handle).colorAttachments[index];
	btrcMetalAttach(attachment, color->texture, color->layer, color->mipLevel);
	attachment.loadAction = btrcMetalLoad(color->load);
	attachment.clearColor = MTLClearColorMake(color->clear[0], color->clear[1], color->clear[2], color->clear[3]);
	if (color->resolve != NULL) {
		attachment.resolveTexture = BTRC_METAL(id<MTLTexture>, color->resolve->texture);
		attachment.storeAction = preserve ? MTLStoreActionStoreAndMultisampleResolve : MTLStoreActionMultisampleResolve;
	} else {
		attachment.resolveTexture = nil;
		attachment.storeAction = preserve ? MTLStoreActionStore : MTLStoreActionDontCare;
	}
}

static void btrcMetalApplyDepth(void* handle, const BtrcGpuDepthStencilAttachment* depth, bool stencil) {
	MTLRenderPassDescriptor* pass = BTRC_METAL(MTLRenderPassDescriptor*, handle);
	if (depth->texture != NULL) {
		btrcMetalAttach(pass.depthAttachment, depth->texture, 0u, 0u);
		pass.depthAttachment.loadAction = btrcMetalLoad(depth->depthLoad);
		pass.depthAttachment.storeAction = depth->depthStore == BTRC_GPU_STORE_KEEP ? MTLStoreActionStore : MTLStoreActionDontCare;
		pass.depthAttachment.clearDepth = depth->clearDepth;
	} else {
		pass.depthAttachment.texture = nil;
	}
	if (stencil) {
		btrcMetalAttach(pass.stencilAttachment, depth->texture, 0u, 0u);
		pass.stencilAttachment.loadAction = btrcMetalLoad(depth->stencilLoad);
		pass.stencilAttachment.storeAction = depth->stencilStore == BTRC_GPU_STORE_KEEP ? MTLStoreActionStore : MTLStoreActionDontCare;
		pass.stencilAttachment.clearStencil = depth->clearStencil;
	} else {
		pass.stencilAttachment.texture = nil;
	}
}

static bool btrcMetalBatchRenderBegin(BtrcGpuBatch* batch, const BtrcGpuRenderPassDescriptor* descriptor, BtrcGpuError* error) {
	@autoreleasepool {
		btrcMetalEndEncoders(batch);
		if (batch->passDescriptor == NULL) { batch->passDescriptor = btrcMetalHold([MTLRenderPassDescriptor renderPassDescriptor]); }
		MTLRenderPassDescriptor* pass = BTRC_METAL(MTLRenderPassDescriptor*, batch->passDescriptor);
		pass.visibilityResultBuffer = descriptor->occlusionPool != NULL
			? BTRC_METAL(id<MTLBuffer>, descriptor->occlusionPool->buffer)
			: nil;
		MetalTarget target = metalConfigurePass(batch, descriptor);
		id<MTLRenderCommandEncoder> encoder = [BTRC_METAL(id<MTLCommandBuffer>, batch->commands) renderCommandEncoderWithDescriptor:pass];
		id<MTLTexture> texture = BTRC_METAL(id<MTLTexture>, target.texture);
		return metalRenderEncoder(batch, btrcMetalHold(encoder), (uint32_t)texture.width, (uint32_t)texture.height, target.level, error);
	}
}

static void btrcMetalBatchRenderEnd(BtrcGpuBatch* batch) {
	@autoreleasepool {
		btrcMetalEndEncoders(batch);
		BTRC_METAL(MTLRenderPassDescriptor*, batch->passDescriptor).visibilityResultBuffer = nil;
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
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder)
		setVisibilityResultMode:(precise ? MTLVisibilityResultModeCounting : MTLVisibilityResultModeBoolean)
		offset:(NSUInteger)slot * sizeof(uint64_t)];
	return true;
}

static bool btrcMetalBatchOcclusionEnd(BtrcGpuBatch* batch, BtrcGpuOcclusionPool* pool, uint32_t slot, BtrcGpuError* error) {
	(void)pool;
	(void)slot;
	(void)error;
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder)
		setVisibilityResultMode:MTLVisibilityResultModeDisabled
		offset:0u];
	return true;
}

static void btrcMetalBatchSetViewport(BtrcGpuBatch* batch, float x, float y, float width, float height, float minDepth, float maxDepth) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setViewport:(MTLViewport){x, y, width, height, minDepth, maxDepth}];
}

static void btrcMetalBatchSetScissor(BtrcGpuBatch* batch, uint32_t x, uint32_t y, uint32_t width, uint32_t height) {
	MetalRect rect = metalScissor(batch, (MetalRect){x, y, width, height});
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setScissorRect:(MTLScissorRect){rect.x, rect.y, rect.width, rect.height}];
}

static void btrcMetalBatchSetStencilReference(BtrcGpuBatch* batch, uint32_t reference) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setStencilReferenceValue:reference];
}

static void btrcMetalBatchSetStencilReferenceSeparate(BtrcGpuBatch* batch, uint32_t frontReference, uint32_t backReference) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setStencilFrontReferenceValue:frontReference backReferenceValue:backReference];
}

static void btrcMetalBatchSetBlendConstants(BtrcGpuBatch* batch, float r, float g, float b, float a) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setBlendColorRed:r green:g blue:b alpha:a];
}

static void btrcMetalBatchSetVertexBuffer(BtrcGpuBatch* batch, uint32_t index, BtrcGpuBuffer* buffer, uint64_t offset) {
	[BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder) setVertexBuffer:BTRC_METAL(id<MTLBuffer>, buffer->buffer)
		offset:(NSUInteger)offset atIndex:metalVertexSlot(index)];
}

/* Apply fixed-function state and bind each active stage. */
static id<MTLRenderCommandEncoder> btrcMetalPrepareDraw(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments) {
	id<MTLRenderCommandEncoder> encoder = BTRC_METAL(id<MTLRenderCommandEncoder>, batch->encoder);
	[encoder setRenderPipelineState:BTRC_METAL(id<MTLRenderPipelineState>, pipeline->state)];
	[encoder setDepthStencilState:BTRC_METAL(id<MTLDepthStencilState>, pipeline->depthStencil)];
	[encoder setCullMode:pipeline->cull];
	[encoder setFrontFacingWinding:pipeline->winding];
	btrcMetalBind(batch, &pipeline->bindings, arguments);
	return encoder;
}

static bool btrcMetalBatchDrawMesh(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments,
	uint32_t x, uint32_t y, uint32_t z, BtrcGpuError* error) {
	if (@available(macOS 13.0, iOS 16.0, *)) {
		@autoreleasepool {
			id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
			[encoder drawMeshThreadgroups:MTLSizeMake(x, y, z)
				threadsPerObjectThreadgroup:pipeline->objectThreadsPerGroup
				threadsPerMeshThreadgroup:pipeline->threadsPerGroup];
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
			MTLSize objectSize = pipeline->objectThreadsPerGroup;
			MTLSize meshSize = pipeline->threadsPerGroup;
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

static MTLIndexType btrcMetalIndexType(const BtrcGpuBatch* batch) {
	return batch->indexStride == 2u ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32;
}

static bool btrcMetalBatchDrawIndexed(BtrcGpuBatch* batch, BtrcGpuPipeline* pipeline, const BtrcGpuArguments* arguments, uint32_t indexCount,
	uint32_t instanceCount, uint32_t firstIndex, int32_t baseVertex, uint32_t firstInstance, BtrcGpuError* error) {
	@autoreleasepool {
		if (!metalHasIndices(batch, error)) { return false; }
		id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
		[encoder drawIndexedPrimitives:pipeline->primitive indexCount:indexCount indexType:btrcMetalIndexType(batch)
			indexBuffer:BTRC_METAL(id<MTLBuffer>, batch->indexBuffer)
			indexBufferOffset:(NSUInteger)metalIndexOffset(batch, firstIndex)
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
		if (indexed && !metalHasIndices(batch, error)) { return false; }
		id<MTLRenderCommandEncoder> encoder = btrcMetalPrepareDraw(batch, pipeline, arguments);
		id<MTLBuffer> records = BTRC_METAL(id<MTLBuffer>, indirect->buffer);
		for (uint32_t index = 0; index < drawCount; index++) {
			NSUInteger at = (NSUInteger)(offset + (uint64_t)index * stride);
			if (indexed) {
				[encoder drawIndexedPrimitives:pipeline->primitive indexType:btrcMetalIndexType(batch)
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

/* Only macOS can present Rec. 2020 with the sRGB curve on a 10-bit SDR layer. */
static CFStringRef btrcMetalColorSpaceName(uint32_t colorSpace) {
	switch (colorSpace) {
	case BTRC_GPU_COLOR_SPACE_SRGB: return kCGColorSpaceSRGB;
	case BTRC_GPU_COLOR_SPACE_DISPLAY_P3: return kCGColorSpaceDisplayP3;
#if TARGET_OS_OSX
	case BTRC_GPU_COLOR_SPACE_REC2020: return kCGColorSpaceITUR_2020_sRGBGamma;
#endif
	case BTRC_GPU_COLOR_SPACE_EXTENDED_LINEAR_FLOAT16: return kCGColorSpaceExtendedLinearSRGB;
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
#if TARGET_OS_OSX
		NSScreen* screen = btrcMetalLayerScreen(layer);
		bool p3 = [screen canRepresentDisplayGamut:NSDisplayGamutP3];
		bool extended = screen.maximumPotentialExtendedDynamicRangeColorComponentValue > 1.0;
#else
		UIScreen* screen = btrcMetalLayerScreen(layer);
		bool p3 = screen.traitCollection.displayGamut == UIDisplayGamutP3;
		bool extended = false;
		if (@available(iOS 16.0, *)) { extended = screen.potentialEDRHeadroom > 1.0; }
#endif
		capabilities->colorSpaces = metalColorSpaces(p3, extended, TARGET_OS_OSX);
		capabilities->transparent = 1u;
		return true;
	}
}

static bool btrcMetalSurfaceConfigure(BtrcGpuSurface* surface, const BtrcGpuSurfaceConfiguration* configuration, BtrcGpuError* error) {
	@autoreleasepool {
		CFStringRef name = btrcMetalColorSpaceName(configuration->colorSpace);
		bool extendedLayers = false;
		if (@available(iOS 16.0, *)) { extendedLayers = true; }
		MetalLayerPlan plan;
		if (!metalLayerPlan(configuration, surface->configured ? &surface->configuration : NULL,
			name != NULL, extendedLayers, &plan, error)) { return false; }

		CGColorSpaceRef named = name == NULL ? NULL : CGColorSpaceCreateWithName(name);
		if (name != NULL && named == NULL) {
			btrcMetalFail(error, BTRC_GPU_UNSUPPORTED, "Metal: the system has no color space for space %u", configuration->colorSpace);
			return false;
		}
		CAMetalLayer* layer = BTRC_METAL(CAMetalLayer*, surface->layer);
		MTLPixelFormat pixelFormat = btrcMetalPixelFormat(plan.config.format);
		CGSize nextSize = CGSizeMake(plan.config.width, plan.config.height);
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		if (!surface->configured || layer.pixelFormat != pixelFormat) {
			layer.pixelFormat = pixelFormat;
		}
		if (!surface->configured || !CGSizeEqualToSize(layer.drawableSize, nextSize)) {
			layer.drawableSize = nextSize;
		}
		if (!surface->configured || layer.framebufferOnly != plan.framebufferOnly) {
			layer.framebufferOnly = plan.framebufferOnly;
		}
		if (!surface->configured || !layer.allowsNextDrawableTimeout) {
			layer.allowsNextDrawableTimeout = YES;
		}
		if (layer.maximumDrawableCount != METAL_DRAWABLE_COUNT) { layer.maximumDrawableCount = METAL_DRAWABLE_COUNT; }
		if (plan.config.transparent && layer.opaque) { layer.opaque = NO; }
#if TARGET_OS_OSX
		if (!surface->configured || layer.displaySyncEnabled != plan.displaySync) {
			layer.displaySyncEnabled = plan.displaySync;
		}
#endif
		if (plan.useExtendedSRGB && (plan.refreshExtendedSRGB || layer.colorspace == NULL)) {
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
				if (layer.wantsExtendedDynamicRangeContent != plan.extendedSpace) { layer.wantsExtendedDynamicRangeContent = plan.extendedSpace; }
			}
		}
		[CATransaction commit];
#if TARGET_OS_OSX
		metalLayerCommit(&surface->configuration, &plan, layer.displaySyncEnabled);
#else
		/* Mobile layers always synchronize to the display. */
		metalLayerCommit(&surface->configuration, &plan, true);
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
		int inFlight = atomic_load(&surface->inFlight);
		int unpresented = atomic_load(&surface->unpresented);
		uint64_t nowNs = btrcMetalNow();
		uint64_t lastNs = atomic_load(&surface->lastPresentNs);
		uint64_t devicePending = atomic_load_explicit(&surface->device->pending, memory_order_acquire);
		if (metalSurfaceBusy((int)maxDrawables, inFlight, unpresented, devicePending, nowNs, lastNs)) {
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
		metalFrame(frame, &surface->frame, &surface->configuration, (uint32_t)drawable.texture.width, (uint32_t)drawable.texture.height);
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

NS_RETURNS_RETAINED static MPSMatrix* btrcMetalBlasMatrix(const BtrcGpuBlasOperand* operand, uint32_t batch) {
	MPSMatrixDescriptor* descriptor = [MPSMatrixDescriptor matrixDescriptorWithRows:operand->rows columns:operand->columns
		rowBytes:(NSUInteger)metalRowBytes(operand) dataType:MPSDataTypeFloat32];
	return [[MPSMatrix alloc] initWithBuffer:BTRC_METAL(id<MTLBuffer>, operand->buffer->buffer)
		offset:(NSUInteger)metalMatrixOffset(operand, batch) descriptor:descriptor];
}

static bool btrcMetalBlasGemm(BtrcGpuBatch* batch, const BtrcGpuBlasGemm* gemm, BtrcGpuError* error) {
	@autoreleasepool {
		id<MTLDevice> device = BTRC_METAL(id<MTLDevice>, batch->device->device);
		if (!metalGemm(batch->device->info.features, gemm, error)) { return false; }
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
			MPSMatrix* left = btrcMetalBlasMatrix(&gemm->a, index);
			MPSMatrix* right = btrcMetalBlasMatrix(&gemm->b, index);
			MPSMatrix* result = btrcMetalBlasMatrix(&gemm->c, index);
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
