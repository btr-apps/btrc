/* The DirectComposition COM ABI of a window's composition surface
 * (Win32Surface.c). dcomp.h declares these interfaces for C++ only, so the
 * subset the surface calls is declared here once for every Windows
 * toolchain. Methods outside the subset occupy function-pointer slots, in the
 * order of the binary interface: an overloaded method's IDCompositionAnimation
 * form comes before its value form. test_native_ui_shell_windows.py checks
 * every slot against the cross-toolchain's dcomp.h. */
#ifndef BTRC_DIRECT_COMPOSITION_INTERFACES_H
#define BTRC_DIRECT_COMPOSITION_INTERFACES_H

#include <windows.h>
#include <objidl.h>

typedef void (STDMETHODCALLTYPE* BtrcDCompUnusedMethod)(void);

typedef struct BtrcDCompVisual BtrcDCompVisual;
typedef struct BtrcDCompTarget BtrcDCompTarget;
typedef struct BtrcDCompDevice BtrcDCompDevice;

typedef struct {
	float left;
	float top;
	float right;
	float bottom;
} BtrcDCompRect;

/* IDCompositionVisual2 (IDCompositionVisual's methods, then two more). */
typedef struct {
	HRESULT(STDMETHODCALLTYPE* QueryInterface)(BtrcDCompVisual* self, REFIID iid, void** object);
	ULONG(STDMETHODCALLTYPE* AddRef)(BtrcDCompVisual* self);
	ULONG(STDMETHODCALLTYPE* Release)(BtrcDCompVisual* self);
	BtrcDCompUnusedMethod slot3[1];
	HRESULT(STDMETHODCALLTYPE* SetOffsetX)(BtrcDCompVisual* self, float offsetX);
	BtrcDCompUnusedMethod slot5[1];
	HRESULT(STDMETHODCALLTYPE* SetOffsetY)(BtrcDCompVisual* self, float offsetY);
	BtrcDCompUnusedMethod slot7[7];
	HRESULT(STDMETHODCALLTYPE* SetClip)(BtrcDCompVisual* self, const BtrcDCompRect* rect);
	HRESULT(STDMETHODCALLTYPE* SetContent)(BtrcDCompVisual* self, IUnknown* content);
	HRESULT(STDMETHODCALLTYPE* AddVisual)(BtrcDCompVisual* self, BtrcDCompVisual* visual, BOOL insertAbove, BtrcDCompVisual* referenceVisual);
	HRESULT(STDMETHODCALLTYPE* RemoveVisual)(BtrcDCompVisual* self, BtrcDCompVisual* visual);
	BtrcDCompUnusedMethod slot18[4];
} BtrcDCompVisualVtbl;
struct BtrcDCompVisual { const BtrcDCompVisualVtbl* lpVtbl; };

/* IDCompositionTarget. */
typedef struct {
	HRESULT(STDMETHODCALLTYPE* QueryInterface)(BtrcDCompTarget* self, REFIID iid, void** object);
	ULONG(STDMETHODCALLTYPE* AddRef)(BtrcDCompTarget* self);
	ULONG(STDMETHODCALLTYPE* Release)(BtrcDCompTarget* self);
	HRESULT(STDMETHODCALLTYPE* SetRoot)(BtrcDCompTarget* self, BtrcDCompVisual* visual);
} BtrcDCompTargetVtbl;
struct BtrcDCompTarget { const BtrcDCompTargetVtbl* lpVtbl; };

/* IDCompositionDesktopDevice (IDCompositionDevice2's methods, then its own). */
typedef struct {
	HRESULT(STDMETHODCALLTYPE* QueryInterface)(BtrcDCompDevice* self, REFIID iid, void** object);
	ULONG(STDMETHODCALLTYPE* AddRef)(BtrcDCompDevice* self);
	ULONG(STDMETHODCALLTYPE* Release)(BtrcDCompDevice* self);
	HRESULT(STDMETHODCALLTYPE* Commit)(BtrcDCompDevice* self);
	BtrcDCompUnusedMethod slot4[2];
	HRESULT(STDMETHODCALLTYPE* CreateVisual)(BtrcDCompDevice* self, BtrcDCompVisual** visual);
	BtrcDCompUnusedMethod slot7[17];
	HRESULT(STDMETHODCALLTYPE* CreateTargetForHwnd)(BtrcDCompDevice* self, HWND window, BOOL topmost, BtrcDCompTarget** target);
	BtrcDCompUnusedMethod slot25[2];
} BtrcDCompDeviceVtbl;
struct BtrcDCompDevice { const BtrcDCompDeviceVtbl* lpVtbl; };

/* dcomp.dll's DCompositionCreateDevice2, with no rendering device: the
 * surface's only content is a swap chain. */
typedef HRESULT(WINAPI* BtrcDCompCreateDevice2Fn)(IUnknown* renderingDevice, REFIID iid, void** device);

/* IID_IDCompositionDesktopDevice. */
static const IID btrcDCompDesktopDeviceId = {0x5f4633fe, 0x1e08, 0x4cb8, {0x8c, 0x75, 0xce, 0x24, 0x33, 0x3f, 0x56, 0x02}};

#endif
