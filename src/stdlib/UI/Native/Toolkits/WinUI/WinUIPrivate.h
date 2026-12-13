#ifndef BTRC_WINUI_PRIVATE_H
#define BTRC_WINUI_PRIVATE_H
/* What the WinUI toolkit's sources share. The toolkit is the Win32 window
 * system (../../Windows) with every control a WinUI 3 element in a XAML
 * island of its own: a DesktopWindowXamlSource in the child window Win32
 * places, clips and orders for the control, so controls stack with GPU
 * views exactly as Win32's do. */
#include "../../Shim/ShimToolkit.h"
#include "../../Windows/Win32ShimPrivate.h"
#include "WinRT.h"

/* Puts the Windows App Runtime in the process's package graph through its
 * bootstrapper's MddBootstrapInitialize2 (WinUIBootstrap.c). False with the
 * reason, naming what was looked for, when no usable runtime is installed. */
bool btrcXamlBootstrap(char* reason, size_t size);
/* Takes the runtime out of the package graph again after a failed start. */
void btrcXamlBootstrapShutdown(void);

/* Keeps the program's host services for the store helpers and answers the
 * module's accessibility family over the program's store, or NULL when the
 * program has none (WinUIAccessibility.c). */
const BtrcShimAccessibilityFamily* btrcWinUIConnect(const BtrcShimHostServices* services);
/* Starts XAML on this thread (WinUIXaml.c): a dispatcher queue, the XAML
 * manager, and an application whose resources are the WinUI control styles.
 * False with the reason. */
bool btrcXamlStart(char* reason, size_t size);
/* Each island fills one host until the host leaves its top-level window.
 * Its owner keeps the element so it can be mounted again. */
typedef struct BtrcXamlIsland {
	HWND host;
	void* source;
	void* bridge;
} BtrcXamlIsland;
bool btrcXamlIslandOpen(BtrcXamlIsland* island, HWND host, void* content);
void btrcXamlIslandClose(BtrcXamlIsland* island);
/* The window's surface for drawn content: a composition target whose swap
 * chain a SwapChainPanel shows, in an island in the content window
 * (WinUISurface.c). False when the panel cannot be made. */
bool btrcXamlWindowSurfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source);
/* Finish pending layout in the window's visible control islands for a
 * synchronous capture, including a capture made directly after show. */
HRESULT btrcXamlLayoutForCapture(HWND window);
/* The window's controls over a capture of its drawn content, taken from
 * the window as the system composes it (WinUICapture.c): XAML islands do
 * not answer WM_PRINT. False with the reason (btrcShimError) when the
 * window is not on the screen or the system gives no frame of it. */
bool btrcXamlWindowDrawControls(BtrcShimWindow* window, unsigned char* pixels, int pixelWidth, int pixelHeight);
/* Sets the WinUI control style named `key` as an element's Style. XAML
 * applies those styles by type only once an element is in a live tree, and
 * a program measures a control it has just made, so each control is given
 * its style when it is made. Nothing when the style is not there. */
void btrcXamlSetStyle(void* element, const char* key);
/* Sets an element's theme to the appearance now (Light or Dark). */
void btrcXamlApplyTheme(void* element);
/* A solid brush of a colour, each part 0 to 255, retained. */
void* btrcXamlBrush(int red, int green, int blue, int alpha);
/* Uniform thickness and corner radius on the elements that have them. */
BtrcRtThickness btrcXamlThickness(double width);
#endif
