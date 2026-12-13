/* The driver surface of a Win32 window's drawn content; ../Shim/ShimSurface.h is the contract.
 *
 * The source is a composition target (docs/design/gpu-native.md, section
 * 5.7): a DirectComposition visual on the content window, the child below
 * every control. Its target is topmost on that window, so the visual covers
 * the window's own background and the controls above the window cover the
 * visual. The visual is empty until the Direct3D 12 backend's `attach` sets
 * its swap chain, once when the backend makes the swap chain and once per
 * resize; DWM composes every frame from then on, and the toolkit does
 * nothing per frame. `second` is the content window, which Vulkan presents
 * to, and the empty visual lets those frames through. */
#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include "../Shim/ShimSurface.h"
#include "DirectCompositionInterfaces.h"
#include <stdlib.h>

typedef struct BtrcWinComposition {
	BtrcGpuCompositionTarget target;
	BtrcDCompDevice* device;
	BtrcDCompTarget* host;
	BtrcDCompVisual* visual;
} BtrcWinComposition;

static void attach(void* context, void* swapChain, uint32_t width, uint32_t height) {
	BtrcWinComposition* composition = context;
	(void)width;
	(void)height;
	/* A window's visuals are in its pixels, as the swap chain is. */
	(void)composition->visual->lpVtbl->SetContent(composition->visual, swapChain);
	(void)composition->device->lpVtbl->Commit(composition->device);
}

static void release(void* context) {
	BtrcWinComposition* composition = context;
	if (composition == NULL) { return; }
	(void)composition->visual->lpVtbl->SetContent(composition->visual, NULL);
	(void)composition->device->lpVtbl->Commit(composition->device);
	composition->visual->lpVtbl->Release(composition->visual);
	composition->host->lpVtbl->Release(composition->host);
	composition->device->lpVtbl->Release(composition->device);
	free(composition);
}

/* dcomp.dll's device constructor, loaded once. */
static BtrcDCompCreateDevice2Fn createDevice(void) {
	static BtrcDCompCreateDevice2Fn create;
	static bool loaded;
	if (!loaded) {
		loaded = true;
		HMODULE library = LoadLibraryW(L"dcomp.dll");
		create = library == NULL ? NULL : (BtrcDCompCreateDevice2Fn)(void*)GetProcAddress(library, "DCompositionCreateDevice2");
	}
	return create;
}

static BtrcWinComposition* make(BtrcShimWindow* window) {
	BtrcDCompCreateDevice2Fn create = createDevice();
	BtrcWinComposition* composition = create == NULL || window->content == NULL ? NULL : calloc(1u, sizeof *composition);
	if (composition == NULL) { return NULL; }
	HRESULT result = create(NULL, &btrcDCompDesktopDeviceId, (void**)&composition->device);
	if (SUCCEEDED(result)) { result = composition->device->lpVtbl->CreateTargetForHwnd(composition->device, window->content, TRUE, &composition->host); }
	if (SUCCEEDED(result)) { result = composition->device->lpVtbl->CreateVisual(composition->device, &composition->visual); }
	if (SUCCEEDED(result)) { result = composition->host->lpVtbl->SetRoot(composition->host, composition->visual); }
	if (SUCCEEDED(result)) { result = composition->device->lpVtbl->Commit(composition->device); }
	if (FAILED(result)) {
		if (composition->visual != NULL) { composition->visual->lpVtbl->Release(composition->visual); }
		if (composition->host != NULL) { composition->host->lpVtbl->Release(composition->host); }
		if (composition->device != NULL) { composition->device->lpVtbl->Release(composition->device); }
		free(composition);
		return NULL;
	}
	composition->target = (BtrcGpuCompositionTarget){.context = composition, .attach = attach};
	window->composition = composition;
	window->releaseComposition = release;
	return composition;
}

/* Without DirectComposition the content window itself is the surface. */
bool btrcShimWindowSurfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source) {
	if (window == NULL || source == NULL || window->content == NULL) { return false; }
	BtrcWinComposition* composition = window->releaseComposition == release ? window->composition : make(window);
	if (composition == NULL) {
		*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WIN32, .first = btrcWinModule(), .second = window->content};
	} else {
		*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_COMPOSITION, .first = &composition->target, .second = window->content};
	}
	return true;
}
