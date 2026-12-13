#ifndef BTRC_EMBEDDED_WEB_HOST_H
#define BTRC_EMBEDDED_WEB_HOST_H
/* The GUI owns control layout, lifetimes and event delivery. An optional
 * embedded engine creates one such control and serves the IWebView operations.
 * Install a process-lifetime table before creating a web view. The engine's
 * control is an external control (Shim/ShimExternal.h) of the chosen toolkit. */
#include "../Shim/ShimWeb.h"
#include "../Shim/ShimExternal.h"
#include <stddef.h>

typedef BtrcShimExternalMethods BtrcExternalControlMethods;

typedef struct BtrcEmbeddedWebBackend {
	BtrcShimControl* (*create)(unsigned int id);
	void (*serveDirectory)(BtrcShimControl*, const char*);
	void (*serveFiles)(BtrcShimControl*);
	void (*serveFile)(BtrcShimControl*, const char*, const unsigned char*, unsigned long long);
	void (*allowOrigin)(BtrcShimControl*, const char*);
	void (*load)(BtrcShimControl*, const char*);
	void (*post)(BtrcShimControl*, const char*);
} BtrcEmbeddedWebBackend;

void btrcShimRegisterWebBackend(const BtrcEmbeddedWebBackend* backend);

/* An engine with immutable snapshots may register this process-lifetime
 * table on the UI thread. Only controls using exactly these methods can
 * lend pixels. Rows are tightly packed straight RGBA. The host finishes
 * reading before calling the engine again and never retains the pointer.
 * NULL means there is no snapshot yet. Other controls still use paint. */
typedef struct BtrcEmbeddedWebSnapshots {
	const BtrcExternalControlMethods* methods;
	const unsigned char* (*borrow)(void* state, int* width, int* height);
} BtrcEmbeddedWebSnapshots;

void btrcEmbeddedWebRegisterSnapshots(const BtrcEmbeddedWebSnapshots* snapshots);

BtrcShimControl* btrcExternalControlCreate(unsigned int id, void* state, const BtrcExternalControlMethods* methods);
void* btrcExternalControlState(BtrcShimControl* control);
void btrcExternalControlMarkDirty(BtrcShimControl* control);
void btrcExternalControlPushText(BtrcShimControl* control, unsigned int type, int data, const char* text);
void btrcExternalControlRegisterPoller(int (*poll)(void* context), void* context);
#endif
