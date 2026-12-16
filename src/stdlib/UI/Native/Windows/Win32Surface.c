/* The driver surface of a Win32 window's drawn content and per-view GPU child
 * surfaces; ../Shim/ShimSurface.h is the contract.
 *
 * The window surface is a DirectComposition visual on the content window, the
 * child below every native control. Each GPU view gets its own child
 * DirectComposition visual above the window visual (still below all native
 * Win32 child controls) plus a click-through child HWND for Vulkan fallback.
 * DWM composes every swap chain directly with zero offscreen copy. */
#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include "../Shim/ShimSurface.h"
#include "DirectCompositionInterfaces.h"
#include <math.h>
#include <stdlib.h>

static void releaseChildNative(void* context);
#include "Win32SurfacePolicy.generated.h"

typedef struct BtrcWinComposition {
	BtrcGpuCompositionTarget target;
	BtrcDCompDevice* device;
	BtrcDCompTarget* host;
	BtrcDCompVisual* root;
	BtrcDCompVisual* visual;
} BtrcWinComposition;

struct BtrcShimChildSurface {
	/* First so releaseChildNative can accept the list node itself. */
	WinSurface placement;
	BtrcGpuCompositionTarget target;
	HWND hwnd;
	BtrcDCompDevice* ownDevice;
	BtrcDCompTarget* ownHost;
	BtrcDCompDevice* device;
	BtrcDCompVisual* parentRoot;
	BtrcDCompVisual* visual;
};

static void attach(void* context, void* swapChain, uint32_t width, uint32_t height) {
	BtrcWinComposition* composition = context;
	(void)width;
	(void)height;
	/* A window's visuals are in its pixels, as the swap chain is. */
	(void)composition->visual->lpVtbl->SetContent(composition->visual, swapChain);
	(void)composition->device->lpVtbl->Commit(composition->device);
}

static void attachChild(void* context, void* swapChain, uint32_t width, uint32_t height) {
	BtrcShimChildSurface* child = context;
	(void)width;
	(void)height;
	if (child == NULL || child->visual == NULL || child->device == NULL) { return; }
	(void)child->visual->lpVtbl->SetContent(child->visual, swapChain);
	(void)child->device->lpVtbl->Commit(child->device);
}

static void release(void* context) {
	BtrcWinComposition* composition = context;
	if (composition == NULL) { return; }
	(void)composition->visual->lpVtbl->SetContent(composition->visual, NULL);
	(void)composition->root->lpVtbl->RemoveVisual(composition->root, composition->visual);
	(void)composition->device->lpVtbl->Commit(composition->device);
	composition->visual->lpVtbl->Release(composition->visual);
	composition->root->lpVtbl->Release(composition->root);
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
	if (SUCCEEDED(result)) { result = composition->device->lpVtbl->CreateVisual(composition->device, &composition->root); }
	if (SUCCEEDED(result)) { result = composition->device->lpVtbl->CreateVisual(composition->device, &composition->visual); }
	if (SUCCEEDED(result)) { result = composition->root->lpVtbl->AddVisual(composition->root, composition->visual, FALSE, NULL); }
	if (SUCCEEDED(result)) { result = composition->host->lpVtbl->SetRoot(composition->host, composition->root); }
	if (SUCCEEDED(result)) { result = composition->device->lpVtbl->Commit(composition->device); }
	if (FAILED(result)) {
		if (composition->visual != NULL) { composition->visual->lpVtbl->Release(composition->visual); }
		if (composition->root != NULL) { composition->root->lpVtbl->Release(composition->root); }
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

static void releaseChildNative(void* context) {
	BtrcShimChildSurface* child = context;
	if (child->visual != NULL) {
		(void)child->visual->lpVtbl->SetContent(child->visual, NULL);
		if (child->parentRoot != NULL) {
			(void)child->parentRoot->lpVtbl->RemoveVisual(child->parentRoot, child->visual);
			child->parentRoot = NULL;
		}
		if (child->device != NULL) { (void)child->device->lpVtbl->Commit(child->device); }
		child->visual->lpVtbl->Release(child->visual);
		child->visual = NULL;
	}
	if (child->ownHost != NULL) {
		child->ownHost->lpVtbl->Release(child->ownHost);
		child->ownHost = NULL;
	}
	if (child->ownDevice != NULL) {
		child->ownDevice->lpVtbl->Release(child->ownDevice);
		child->ownDevice = NULL;
	}
	child->device = NULL;
	if (child->hwnd != NULL) {
		DestroyWindow(child->hwnd);
		child->hwnd = NULL;
	}
}

static void detachChildSurfaces(BtrcShimWindow* window) {
	winSurfaceDetachAll(&window->childSurfaces);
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

BtrcShimChildSurface* btrcShimChildSurfaceCreate(BtrcShimWindow* window) {
	if (window == NULL || window->content == NULL) { return NULL; }
	HWND hwnd = CreateWindowExW(
		WS_EX_NOPARENTNOTIFY,
		L"STATIC",
		L"",
		WS_CHILD | WS_DISABLED | WS_CLIPSIBLINGS,
		0, 0, 1, 1,
		window->content,
		NULL,
		btrcWinModule(),
		NULL);
	if (hwnd == NULL) { return NULL; }
	BtrcShimChildSurface* child = calloc(1u, sizeof *child);
	if (child == NULL) { DestroyWindow(hwnd); return NULL; }
	child->hwnd = hwnd;

	/* Share the window's DirectComposition tree when Win32 owns it; under
	 * WinUI (which owns window->composition for its XAML SwapChainPanel),
	 * attach an independent DirectComposition target to child->hwnd. */
	BtrcWinComposition* composition = NULL;
	if (window->releaseComposition == release) {
		composition = window->composition;
	} else if (window->releaseComposition == NULL) {
		composition = make(window);
	}
	if (composition != NULL) {
		BtrcDCompVisual* visual = NULL;
		HRESULT result = composition->device->lpVtbl->CreateVisual(composition->device, &visual);
		if (SUCCEEDED(result)) {
			BtrcDCompRect emptyClip = {0.0f, 0.0f, 0.0f, 0.0f};
			(void)visual->lpVtbl->SetClip(visual, &emptyClip);
			result = composition->root->lpVtbl->AddVisual(composition->root, visual, TRUE, composition->visual);
		}
		if (SUCCEEDED(result)) { result = composition->device->lpVtbl->Commit(composition->device); }
		if (SUCCEEDED(result)) {
			child->device = composition->device;
			child->parentRoot = composition->root;
			child->visual = visual;
		} else if (visual != NULL) {
			visual->lpVtbl->Release(visual);
		}
	} else {
		BtrcDCompCreateDevice2Fn create = createDevice();
		if (create != NULL) {
			HRESULT result = create(NULL, &btrcDCompDesktopDeviceId, (void**)&child->ownDevice);
			if (SUCCEEDED(result)) { result = child->ownDevice->lpVtbl->CreateTargetForHwnd(child->ownDevice, hwnd, TRUE, &child->ownHost); }
			if (SUCCEEDED(result)) { result = child->ownDevice->lpVtbl->CreateVisual(child->ownDevice, &child->visual); }
			if (SUCCEEDED(result)) { result = child->ownHost->lpVtbl->SetRoot(child->ownHost, child->visual); }
			if (SUCCEEDED(result)) { result = child->ownDevice->lpVtbl->Commit(child->ownDevice); }
			if (SUCCEEDED(result)) {
				child->device = child->ownDevice;
			} else {
				if (child->visual != NULL) { child->visual->lpVtbl->Release(child->visual); child->visual = NULL; }
				if (child->ownHost != NULL) { child->ownHost->lpVtbl->Release(child->ownHost); child->ownHost = NULL; }
				if (child->ownDevice != NULL) { child->ownDevice->lpVtbl->Release(child->ownDevice); child->ownDevice = NULL; }
			}
		}
	}

	child->target = (BtrcGpuCompositionTarget){.context = child, .attach = attachChild};
	winSurfaceInsert(&window->childSurfaces, &child->placement, window);
	window->releaseChildSurfaces = detachChildSurfaces;
	return child;
}

bool btrcShimChildSurfaceSource(BtrcShimChildSurface* surface, BtrcGpuSurfaceSource* source) {
	if (surface == NULL || source == NULL || surface->hwnd == NULL) { return false; }
	if (surface->visual != NULL) {
		*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_COMPOSITION, .first = &surface->target, .second = surface->hwnd};
	} else {
		*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WIN32, .first = btrcWinModule(), .second = surface->hwnd};
	}
	return true;
}

void btrcShimChildSurfacePlace(BtrcShimChildSurface* surface, double x, double y, double width, double height, bool visible) {
	if (surface == NULL || surface->hwnd == NULL) { return; }
	BtrcShimWindow* window = surface->placement.window;
	if (!window || !winSurfacePlace(&surface->placement, x, y, width, height, visible, btrcWinScale(window->handle))) { return; }
	WinSurface frame = surface->placement;
	bool shown = frame.visible;
	UINT flags = SWP_NOACTIVATE | SWP_NOZORDER | (shown ? SWP_SHOWWINDOW : SWP_HIDEWINDOW);
	(void)SetWindowPos(surface->hwnd, NULL, frame.x, frame.y, shown ? frame.width : 1, shown ? frame.height : 1, flags);
	if (surface->visual != NULL && surface->device != NULL) {
		if (surface->ownHost == NULL) {
			(void)surface->visual->lpVtbl->SetOffsetX(surface->visual, (float)frame.x);
			(void)surface->visual->lpVtbl->SetOffsetY(surface->visual, (float)frame.y);
		}
		BtrcDCompRect clip = {0.0f, 0.0f, shown ? (float)frame.width : 0.0f, shown ? (float)frame.height : 0.0f};
		(void)surface->visual->lpVtbl->SetClip(surface->visual, &clip);
		(void)surface->device->lpVtbl->Commit(surface->device);
	}
}

void btrcShimChildSurfaceDestroy(BtrcShimChildSurface* surface) {
	if (surface == NULL) { return; }
	BtrcShimWindow* window = surface->placement.window;
	if (window) { winSurfaceRemove(&window->childSurfaces, &surface->placement); }
	releaseChildNative(surface);
	free(surface);
}
