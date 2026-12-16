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

/* dcomp.dll's device constructor, loaded once. */
static void* winCreateDevice(void) {
	static BtrcDCompCreateDevice2Fn create;
	static bool loaded;
	if (!loaded) {
		loaded = true;
		HMODULE library = LoadLibraryW(L"dcomp.dll");
		create = library == NULL ? NULL : (BtrcDCompCreateDevice2Fn)(void*)GetProcAddress(library, "DCompositionCreateDevice2");
	}
	BtrcDCompDevice* device = NULL;
	return create && SUCCEEDED(create(NULL, &btrcDCompDesktopDeviceId, (void**)&device)) ? device : NULL;
}

static void* winCreateTarget(void* context, void* handle) {
	BtrcDCompDevice* device = context;
	BtrcDCompTarget* target = NULL;
	return SUCCEEDED(device->lpVtbl->CreateTargetForHwnd(device, handle, TRUE, &target)) ? target : NULL;
}

static void* winCreateVisual(void* context) {
	BtrcDCompDevice* device = context;
	BtrcDCompVisual* visual = NULL;
	return SUCCEEDED(device->lpVtbl->CreateVisual(device, &visual)) ? visual : NULL;
}

static bool winSetRoot(void* context, void* root) {
	BtrcDCompTarget* target = context;
	return SUCCEEDED(target->lpVtbl->SetRoot(target, root));
}

static bool winAddVisual(void* context, void* visual, void* above) {
	BtrcDCompVisual* root = context;
	return SUCCEEDED(root->lpVtbl->AddVisual(root, visual, above != NULL, above));
}

static void winRemoveVisual(void* context, void* visual) {
	BtrcDCompVisual* root = context;
	(void)root->lpVtbl->RemoveVisual(root, visual);
}

static void winVisualContent(void* context, void* content) {
	BtrcDCompVisual* visual = context;
	(void)visual->lpVtbl->SetContent(visual, content);
}

static void winVisualClip(void* context, float width, float height) {
	BtrcDCompVisual* visual = context;
	BtrcDCompRect clip = {0.0f, 0.0f, width, height};
	(void)visual->lpVtbl->SetClip(visual, &clip);
}

static void winVisualOffset(void* context, float x, float y) {
	BtrcDCompVisual* visual = context;
	(void)visual->lpVtbl->SetOffsetX(visual, x);
	(void)visual->lpVtbl->SetOffsetY(visual, y);
}

static bool winCommitVisuals(void* context) {
	BtrcDCompDevice* device = context;
	return SUCCEEDED(device->lpVtbl->Commit(device));
}

static void winDropVisualObject(void* object) {
	if (object) { ((IUnknown*)object)->lpVtbl->Release((IUnknown*)object); }
}

static void winPositionChild(void* handle, int x, int y, int width, int height, bool shown) {
	UINT flags = SWP_NOACTIVATE | SWP_NOZORDER | (shown ? SWP_SHOWWINDOW : SWP_HIDEWINDOW);
	(void)SetWindowPos(handle, NULL, x, y, width, height, flags);
}

#include "Win32SurfacePolicy.generated.h"

typedef struct BtrcWinComposition {
	BtrcGpuCompositionTarget target;
	WinVisual tree;
} BtrcWinComposition;

struct BtrcShimChildSurface {
	WinSurface placement;
	BtrcGpuCompositionTarget target;
};

static void attach(void* context, void* swapChain, uint32_t width, uint32_t height) {
	(void)width;
	(void)height;
	winVisualAttach(context, swapChain);
}

static void release(void* context) {
	BtrcWinComposition* composition = context;
	if (composition == NULL) { return; }
	winVisualDetach(&composition->tree);
	free(composition);
}

static BtrcWinComposition* make(BtrcShimWindow* window) {
	BtrcWinComposition* composition = calloc(1u, sizeof *composition);
	if (composition == NULL) { return NULL; }
	if (!winVisualCreate(&composition->tree, window->content, true)) {
		free(composition);
		return NULL;
	}
	composition->target = (BtrcGpuCompositionTarget){.context = &composition->tree, .attach = attach};
	window->composition = composition;
	window->releaseComposition = release;
	return composition;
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
	child->placement.handle = hwnd;

	/* Share the window's DirectComposition tree when Win32 owns it; under
	 * WinUI (which owns window->composition for its XAML SwapChainPanel),
	 * attach an independent DirectComposition target to the child HWND. */
	BtrcWinComposition* composition = NULL;
	if (window->releaseComposition == release) {
		composition = window->composition;
	} else if (window->releaseComposition == NULL) {
		composition = make(window);
	}
	winVisualChild(&child->placement.tree, composition ? &composition->tree : NULL, hwnd);
	child->target = (BtrcGpuCompositionTarget){.context = &child->placement.tree, .attach = attach};
	winSurfaceInsert(&window->childSurfaces, &child->placement, window);
	window->releaseChildSurfaces = detachChildSurfaces;
	return child;
}

bool btrcShimChildSurfaceSource(BtrcShimChildSurface* surface, BtrcGpuSurfaceSource* source) {
	if (surface == NULL || source == NULL || surface->placement.handle == NULL) { return false; }
	if (surface->placement.tree.visual != NULL) {
		*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_COMPOSITION, .first = &surface->target, .second = surface->placement.handle};
	} else {
		*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WIN32, .first = btrcWinModule(), .second = surface->placement.handle};
	}
	return true;
}

void btrcShimChildSurfacePlace(BtrcShimChildSurface* surface, double x, double y, double width, double height, bool visible) {
	if (surface == NULL || surface->placement.handle == NULL) { return; }
	BtrcShimWindow* window = surface->placement.window;
	if (window) { winSurfacePlace(&surface->placement, x, y, width, height, visible, btrcWinScale(window->handle)); }
}

void btrcShimChildSurfaceDestroy(BtrcShimChildSurface* surface) {
	if (surface == NULL) { return; }
	BtrcShimWindow* window = surface->placement.window;
	if (window) { winSurfaceRemove(&window->childSurfaces, &surface->placement); }
	winSurfaceRelease(&surface->placement);
	free(surface);
}
