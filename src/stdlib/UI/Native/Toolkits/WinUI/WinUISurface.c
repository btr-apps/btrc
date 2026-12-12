/* The WinUI toolkit's surface for drawn content (../../Shim/ShimSurface.h):
 * a SwapChainPanel in a XAML island in the window's content window, below
 * every control's island. The source is a composition target
 * (gpu-native.md, section 5.7): the Direct3D 12 backend hands its swap chain
 * to `attach` when it makes or resizes it, and the panel shows it from then
 * on, so the toolkit does nothing per frame. `second` is the content window,
 * for a backend that presents to a window. */
#include "../../Shim/ShimBuiltinNames.h"
#include "WinUIPrivate.h"
#include "../../Shim/ShimSurface.h"
#include <dxgi1_3.h>
#include <stdlib.h>

/* ISwapChainPanelNative (microsoft.ui.xaml.media.dxinterop.h). */
typedef struct BtrcXamlPanelNative BtrcXamlPanelNative;
typedef struct {
	HRESULT(STDMETHODCALLTYPE* QueryInterface)(BtrcXamlPanelNative* self, REFIID iid, void** object);
	ULONG(STDMETHODCALLTYPE* AddRef)(BtrcXamlPanelNative* self);
	ULONG(STDMETHODCALLTYPE* Release)(BtrcXamlPanelNative* self);
	HRESULT(STDMETHODCALLTYPE* SetSwapChain)(BtrcXamlPanelNative* self, IDXGISwapChain* swapChain);
} BtrcXamlPanelNativeVtbl;
struct BtrcXamlPanelNative { const BtrcXamlPanelNativeVtbl* lpVtbl; };
static const IID panelNativeId = {0x63aad0b8, 0x7c24, 0x40ff, {0x85, 0xa8, 0x64, 0x0d, 0x94, 0x4c, 0xc3, 0x25}};

typedef struct BtrcXamlSurface {
	BtrcGpuCompositionTarget target;
	HWND window;
	void* island;
	BtrcXamlPanelNative* panel;
} BtrcXamlSurface;

/* The panel shows a swap chain's pixels as device-independent pixels, so the
 * swap chain is scaled by the inverse of the window's scale. */
static void attach(void* context, void* swapChain, uint32_t width, uint32_t height) {
	BtrcXamlSurface* surface = context;
	(void)width;
	(void)height;
	IDXGISwapChain2* scaled = NULL;
	IDXGISwapChain* chain = swapChain;
	if (chain != NULL && SUCCEEDED(chain->lpVtbl->QueryInterface(chain, &IID_IDXGISwapChain2, (void**)&scaled))) {
		double scale = btrcWinScale(surface->window);
		float inverse = scale > 0.0 ? (float)(1.0 / scale) : 1.0f;
		DXGI_MATRIX_3X2_F matrix = {inverse, 0.0f, 0.0f, inverse, 0.0f, 0.0f};
		(void)scaled->lpVtbl->SetMatrixTransform(scaled, &matrix);
		scaled->lpVtbl->Release(scaled);
	}
	(void)surface->panel->lpVtbl->SetSwapChain(surface->panel, chain);
}

static void release(void* composition) {
	BtrcXamlSurface* surface = composition;
	if (surface == NULL) { return; }
	(void)surface->panel->lpVtbl->SetSwapChain(surface->panel, NULL);
	surface->panel->lpVtbl->Release(surface->panel);
	btrcXamlIslandClose(surface->island);
	free(surface);
}

/* The panel's island in the content window. Its own window is disabled, so
 * the pointer falls through it to the content window and on to the window,
 * as it does without a panel. */
static BtrcXamlSurface* make(BtrcShimWindow* window) {
	HWND content = btrcWinContentWindow(window);
	BtrcXamlSurface* surface = content == NULL ? NULL : calloc(1u, sizeof *surface);
	if (surface == NULL) { return NULL; }
	void* panel = btrcRtCompose(L"Microsoft.UI.Xaml.Controls.SwapChainPanel", BTRC_RT_SwapChainPanelFactory, BTRC_RT_M_SwapChainPanelFactory_CreateInstance);
	void* root = btrcRtAs(panel, BTRC_RT_UIElement);
	if (root != NULL) { (void)btrcRtSetBool(root, BTRC_RT_M_UIElement_put_IsHitTestVisible, false); }
	IUnknown* unknown = panel;
	if (unknown != NULL && FAILED(unknown->lpVtbl->QueryInterface(unknown, &panelNativeId, (void**)&surface->panel))) { surface->panel = NULL; }
	surface->island = surface->panel == NULL || root == NULL ? NULL : btrcXamlIsland(content, root);
	btrcRtRelease(root);
	btrcRtRelease(panel);
	if (surface->island == NULL) {
		if (surface->panel != NULL) { surface->panel->lpVtbl->Release(surface->panel); }
		free(surface);
		return NULL;
	}
	for (HWND child = GetWindow(content, GW_CHILD); child != NULL; child = GetWindow(child, GW_HWNDNEXT)) { EnableWindow(child, FALSE); }
	surface->window = window->handle;
	surface->target = (BtrcGpuCompositionTarget){.context = surface, .attach = attach};
	window->composition = surface;
	window->releaseComposition = release;
	return surface;
}

bool btrcXamlWindowSurfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source) {
	if (window == NULL || source == NULL) { return false; }
	BtrcXamlSurface* surface = window->releaseComposition == release ? window->composition : make(window);
	if (surface == NULL) { return false; }
	*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_COMPOSITION, .first = &surface->target, .second = btrcWinContentWindow(window)};
	return true;
}
