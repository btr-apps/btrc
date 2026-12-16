/* The Win32 shim's canvas control; ../Shim/Canvas2D.h is the contract.
 *
 * The control keeps one checked drawing and replays it with Direct2D and
 * DirectWrite whenever Windows asks for its pixels: after a new drawing, a
 * resize, a change of DPI or the loss of the graphics device. On screen it
 * draws into a window render target; for a print into another device
 * context (a capture) it draws the same list into that context.
 *
 * Drawing units are points: the render target's DPI is 96 times the
 * window's scale. A child window cannot show what lies behind it, so the
 * control starts each paint from the window's background colour, as the
 * picture control does. */
#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include "../Shim/Canvas2D.h"
#include "../Canvas2DList.h"
#include "Direct2DInterfaces.h"

#include <float.h>

#include "Win32PixelsPolicy.generated.h"
#include "Win32Canvas2DPolicy.generated.h"

#ifndef WM_DPICHANGED_AFTERPARENT
#define WM_DPICHANGED_AFTERPARENT 0x02E3
#endif

/* The interface identifiers, held here so nothing depends on which import
 * library carries them. */
static const GUID btrcWinCanvasDrawingId = {0x06152247, 0x6f50, 0x465a, {0x92, 0x45, 0x11, 0x8b, 0xfd, 0x3b, 0x60, 0x07}};
static const GUID btrcWinCanvasWritingId = {0xb859ee5a, 0xd838, 0x4b5b, {0xa2, 0xe8, 0x1a, 0xdc, 0x7d, 0x93, 0xdb, 0x48}};

static BtrcD2DFactory* btrcWinCanvasDrawing;
static BtrcDWriteFactory* btrcWinCanvasWriting;
static BtrcD2DStrokeStyle* btrcWinCanvasRound;
static wchar_t btrcWinCanvasFace[LF_FACESIZE];
static wchar_t btrcWinCanvasLocale[LOCALE_NAME_MAX_LENGTH];

static const BtrcD2DMatrix btrcWinCanvasIdentity = {.m11 = 1.0f, .m12 = 0.0f, .m21 = 0.0f, .m22 = 1.0f, .dx = 0.0f, .dy = 0.0f};

static void winCanvasDrop(void* object) {
	if (object != NULL) { ((IUnknown*)object)->lpVtbl->Release((IUnknown*)object); }
}

static BtrcD2DPoint btrcWinCanvasPoint(double x, double y) {
	BtrcD2DPoint point = {(FLOAT)x, (FLOAT)y};
	return point;
}

static void winPathBegin(void* context, double x, double y) {
	BtrcD2DGeometrySink* sink = context;
	sink->lpVtbl->BeginFigure(sink, btrcWinCanvasPoint(x, y), BTRC_D2D_FIGURE_BEGIN_FILLED);
}

static void winPathEnd(void* context, bool closed) {
	BtrcD2DGeometrySink* sink = context;
	sink->lpVtbl->EndFigure(sink, closed ? BTRC_D2D_FIGURE_END_CLOSED : BTRC_D2D_FIGURE_END_OPEN);
}

static void winPathLine(void* context, double x, double y) {
	BtrcD2DGeometrySink* sink = context;
	sink->lpVtbl->AddLine(sink, btrcWinCanvasPoint(x, y));
}

static void winPathQuad(void* context, double cx, double cy, double x, double y) {
	BtrcD2DGeometrySink* sink = context;
	BtrcD2DQuadratic curve = {btrcWinCanvasPoint(cx, cy), btrcWinCanvasPoint(x, y)};
	sink->lpVtbl->AddQuadraticBezier(sink, &curve);
}

static void winPathCubic(void* context, double ax, double ay, double bx, double by, double x, double y) {
	BtrcD2DGeometrySink* sink = context;
	BtrcD2DBezier curve = {btrcWinCanvasPoint(ax, ay), btrcWinCanvasPoint(bx, by), btrcWinCanvasPoint(x, y)};
	sink->lpVtbl->AddBezier(sink, &curve);
}

static void* winPathOpen(void** output) {
	BtrcD2DPathGeometry* path = NULL;
	BtrcD2DGeometrySink* sink = NULL;
	if (FAILED(btrcWinCanvasDrawing->lpVtbl->CreatePathGeometry(btrcWinCanvasDrawing, &path))) { return NULL; }
	if (FAILED(path->lpVtbl->Open(path, &sink))) { winCanvasDrop(path); return NULL; }
	sink->lpVtbl->SetFillMode(sink, BTRC_D2D_FILL_WINDING);
	*output = sink;
	return path;
}

static bool winPathClose(void* context) {
	BtrcD2DGeometrySink* sink = context;
	return SUCCEEDED(sink->lpVtbl->Close(sink));
}

static void* winRectangle(const BtrcD2DRect* box, bool rounded, float radius) {
	BtrcD2DGeometry* outline = NULL;
	if (rounded) {
		BtrcD2DRoundedRect rect = {*box, radius, radius};
		if (FAILED(btrcWinCanvasDrawing->lpVtbl->CreateRoundedRectangleGeometry(btrcWinCanvasDrawing, &rect, &outline))) { return NULL; }
	} else if (FAILED(btrcWinCanvasDrawing->lpVtbl->CreateRectangleGeometry(btrcWinCanvasDrawing, box, &outline))) { return NULL; }
	return outline;
}

static void winApplyMatrix(void* context, const BtrcD2DMatrix* matrix) {
	BtrcD2DRenderTarget* target = context;
	target->lpVtbl->SetTransform(target, matrix);
}

static void winClipPop(void* context, void* layer) {
	BtrcD2DRenderTarget* target = context;
	if (layer == NULL) { target->lpVtbl->PopAxisAlignedClip(target); }
	else { target->lpVtbl->PopLayer(target); }
}

static void winClipAxisAligned(void* context, const BtrcD2DRect* box) {
	BtrcD2DRenderTarget* target = context;
	target->lpVtbl->PushAxisAlignedClip(target, box, BTRC_D2D_ANTIALIAS_PER_PRIMITIVE);
}

static void* winClipMask(void* context, void* outline, const BtrcD2DMatrix* matrix) {
	BtrcD2DRenderTarget* target = context;
	BtrcD2DGeometry* placed = NULL;
	BtrcD2DLayer* layer = NULL;
	/* Position the mask before pushing it under the identity transform. */
	if (SUCCEEDED(btrcWinCanvasDrawing->lpVtbl->CreateTransformedGeometry(btrcWinCanvasDrawing, outline, matrix, &placed))
		&& SUCCEEDED(target->lpVtbl->CreateLayer(target, NULL, &layer))) {
		BtrcD2DLayerParameters parameters = {
			.contentBounds = {-FLT_MAX, -FLT_MAX, FLT_MAX, FLT_MAX},
			.geometricMask = placed,
			.maskAntialiasMode = BTRC_D2D_ANTIALIAS_PER_PRIMITIVE,
			.maskTransform = btrcWinCanvasIdentity,
			.opacity = 1.0f,
			.layerOptions = BTRC_D2D_LAYER_NONE
		};
		target->lpVtbl->SetTransform(target, &btrcWinCanvasIdentity);
		target->lpVtbl->PushLayer(target, &parameters, layer);
		target->lpVtbl->SetTransform(target, matrix);
	} else {
		winCanvasDrop(layer);
		layer = NULL;
	}
	winCanvasDrop(placed);
	return layer;
}

static void* winSolidBrush(void* context, const BtrcD2DColor* color) {
	BtrcD2DRenderTarget* target = context;
	BtrcD2DBrush* brush = NULL;
	return SUCCEEDED(target->lpVtbl->CreateSolidColorBrush(target, color, NULL, &brush)) ? brush : NULL;
}

static void* winGradientStops(void* context, const BtrcD2DGradientStop* stops, size_t count) {
	BtrcD2DRenderTarget* target = context;
	BtrcD2DStops* collection = NULL;
	return SUCCEEDED(target->lpVtbl->CreateGradientStopCollection(target, stops, (UINT)count, BTRC_D2D_GAMMA_2_2, BTRC_D2D_EXTEND_CLAMP, &collection)) ? collection : NULL;
}

static void* winLinearBrush(void* context, void* stops, double x, double y, double endX, double endY) {
	BtrcD2DRenderTarget* target = context;
	BtrcD2DLinearProperties along = {btrcWinCanvasPoint(x, y), btrcWinCanvasPoint(endX, endY)};
	BtrcD2DBrush* brush = NULL;
	return SUCCEEDED(target->lpVtbl->CreateLinearGradientBrush(target, &along, NULL, stops, &brush)) ? brush : NULL;
}

static void* winRadialBrush(void* context, void* stops, double x, double y, float radius) {
	BtrcD2DRenderTarget* target = context;
	BtrcD2DRadialProperties around = {btrcWinCanvasPoint(x, y), {0.0f, 0.0f}, radius, radius};
	BtrcD2DBrush* brush = NULL;
	return SUCCEEDED(target->lpVtbl->CreateRadialGradientBrush(target, &around, NULL, stops, &brush)) ? brush : NULL;
}

static void winFillGeometry(void* context, void* outline, void* brush) {
	BtrcD2DRenderTarget* target = context;
	target->lpVtbl->FillGeometry(target, outline, brush, NULL);
}

static void winStrokeGeometry(void* context, void* outline, void* brush, float width) {
	BtrcD2DRenderTarget* target = context;
	target->lpVtbl->DrawGeometry(target, outline, brush, width, btrcWinCanvasRound);
}

/* One unwrapped line in the system's interface font. A layout's first line
 * starts at the layout's top, with its baseline one ascent below. */
static void winDrawText(void* context, void* brush, const char* utf8, double x, double y, float size, int weight) {
	BtrcD2DRenderTarget* target = context;
	wchar_t* wide = btrcWinWide(utf8);
	if (wide == NULL) { return; }
	BtrcDWriteTextFormat* format = NULL;
	BtrcDWriteTextLayout* layout = NULL;
	if (SUCCEEDED(btrcWinCanvasWriting->lpVtbl->CreateTextFormat(btrcWinCanvasWriting, btrcWinCanvasFace, NULL, weight, BTRC_DWRITE_STYLE_NORMAL, BTRC_DWRITE_STRETCH_NORMAL, (FLOAT)size, btrcWinCanvasLocale, &format))
		&& SUCCEEDED(format->lpVtbl->SetWordWrapping(format, BTRC_DWRITE_NO_WRAP))
		&& SUCCEEDED(btrcWinCanvasWriting->lpVtbl->CreateTextLayout(btrcWinCanvasWriting, wide, (UINT32)wcslen(wide), format, 1.0e6f, 1.0e6f, &layout))) {
		target->lpVtbl->DrawTextLayout(target, btrcWinCanvasPoint(x, y), layout, brush, BTRC_D2D_DRAW_TEXT_NONE);
	}
	winCanvasDrop(layout);
	winCanvasDrop(format);
	free(wide);
}

static void* winCanvasUpload(void* context, const unsigned char* rows, int width, int height) {
	BtrcD2DRenderTarget* target = context;
	BtrcD2DSize size = {(UINT32)width, (UINT32)height};
	BtrcD2DBitmapProperties properties = {{BTRC_DXGI_FORMAT_B8G8R8A8_UNORM, BTRC_D2D_ALPHA_PREMULTIPLIED}, 96.0f, 96.0f};
	BtrcD2DBitmap* bitmap = NULL;
	if (FAILED(target->lpVtbl->CreateBitmap(target, size, rows, (UINT32)width * 4u, &properties, &bitmap))) { bitmap = NULL; }
	return bitmap;
}

static void winDrawBitmap(void* context, void* bitmap, const BtrcD2DRect* box) {
	BtrcD2DRenderTarget* target = context;
	target->lpVtbl->DrawBitmap(target, bitmap, box, 1.0f, BTRC_D2D_BITMAP_LINEAR, NULL);
}

static void winBeginDrawing(void* context, const BtrcD2DColor* background) {
	BtrcD2DRenderTarget* target = context;
	target->lpVtbl->BeginDraw(target);
	target->lpVtbl->SetTransform(target, &btrcWinCanvasIdentity);
	target->lpVtbl->Clear(target, background);
}

static void winReplayList(const BtrcCanvasList* list, WinCanvasReplay* state) {
	BtrcCanvasPainter painter = {
		state, winCanvasSave, winCanvasRestore, winCanvasTransform, winCanvasClip,
		winCanvasFillColor, winCanvasFillLinear, winCanvasFillRadial, winCanvasStrokeColor, winCanvasStrokeWidth,
		winCanvasFill, winCanvasStroke, winCanvasText, winCanvasImage
	};
	btrcCanvasListReplay(list, &painter);
}

static bool winEndDrawing(void* context) {
	BtrcD2DRenderTarget* target = context;
	return SUCCEEDED(target->lpVtbl->EndDraw(target, NULL, NULL));
}

static WinCanvasSize winClientSize(void* handle) {
	RECT client = {0};
	GetClientRect(handle, &client);
	return (WinCanvasSize){(int)client.right, (int)client.bottom};
}

static BtrcD2DTargetProperties btrcWinCanvasProperties(float dpi) {
	return (BtrcD2DTargetProperties){
		.type = BTRC_D2D_TARGET_DEFAULT,
		.pixelFormat = {BTRC_DXGI_FORMAT_B8G8R8A8_UNORM, BTRC_D2D_ALPHA_IGNORE},
		.dpiX = dpi, .dpiY = dpi,
		.usage = BTRC_D2D_TARGET_USAGE_NONE,
		.minLevel = BTRC_D2D_FEATURE_LEVEL_DEFAULT
	};
}

static void* winCreateScreen(void* handle, WinCanvasSize size, float dpi) {
	BtrcD2DTargetProperties properties = btrcWinCanvasProperties(dpi);
	BtrcD2DWindowProperties window = {handle, {(UINT32)size.width, (UINT32)size.height}, BTRC_D2D_PRESENT_NONE};
	BtrcD2DWindowTarget* target = NULL;
	return SUCCEEDED(btrcWinCanvasDrawing->lpVtbl->CreateHwndRenderTarget(btrcWinCanvasDrawing, &properties, &window, &target)) ? target : NULL;
}

static bool winResizeScreen(void* context, WinCanvasSize size, float dpi) {
	BtrcD2DWindowTarget* target = context;
	BtrcD2DSize pixels = {(UINT32)size.width, (UINT32)size.height};
	if (FAILED(target->lpVtbl->Resize(target, &pixels))) { return false; }
	target->lpVtbl->SetDpi(target, dpi, dpi);
	return true;
}

static void* winCreateCapture(void* drawing, WinCanvasSize size, float dpi) {
	BtrcD2DTargetProperties properties = btrcWinCanvasProperties(dpi);
	BtrcD2DContextTarget* target = NULL;
	if (FAILED(btrcWinCanvasDrawing->lpVtbl->CreateDCRenderTarget(btrcWinCanvasDrawing, &properties, &target))) { return NULL; }
	RECT client = {0, 0, size.width, size.height};
	if (FAILED(target->lpVtbl->BindDC(target, drawing, &client))) { winCanvasDrop(target); return NULL; }
	return target;
}

/* The canvas takes no input: what falls on it falls on what is under it. */
static LRESULT CALLBACK btrcWinCanvasProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	WinCanvas* canvas = (WinCanvas*)GetWindowLongPtrW(handle, GWLP_USERDATA);
	switch (message) {
	case WM_NCHITTEST: return HTTRANSPARENT;
	case WM_ERASEBKGND: return 1;
	case WM_SIZE:
	case WM_DPICHANGED_AFTERPARENT:
	case WM_DISPLAYCHANGE:
		InvalidateRect(handle, NULL, FALSE);
		return DefWindowProcW(handle, message, wide, value);
	case WM_PAINT: {
		PAINTSTRUCT paint;
		HDC drawing = BeginPaint(handle, &paint);
		if (canvas != NULL && !winCanvasShow(canvas)) {
			FillRect(drawing, &paint.rcPaint, btrcWinBackgroundBrush());
			btrcWinFail("the canvas cannot draw with Direct2D");
		}
		EndPaint(handle, &paint);
		return 0;
	}
	case WM_PRINTCLIENT:
		if (canvas != NULL && !winCanvasPrint(canvas, (HDC)wide)) { btrcWinFail("the canvas cannot draw with Direct2D"); }
		return 0;
	default: return DefWindowProcW(handle, message, wide, value);
	}
}

/* The window class, the two factories and the round stroke style, made once. */
static bool winCanvasReady(void) {
	static bool registered;
	if (!registered) {
		WNDCLASSEXW class;
		memset(&class, 0, sizeof class);
		class.cbSize = sizeof class;
		class.style = CS_HREDRAW | CS_VREDRAW;
		class.lpfnWndProc = btrcWinCanvasProcedure;
		class.hInstance = btrcWinModule();
		class.lpszClassName = L"BtrcShimCanvas";
		if (!RegisterClassExW(&class)) { btrcWinFail("the canvas's window class cannot be registered"); return false; }
		registered = true;
	}
	if (btrcWinCanvasDrawing == NULL && FAILED(D2D1CreateFactory(BTRC_D2D_FACTORY_SINGLE_THREADED, &btrcWinCanvasDrawingId, NULL, (void**)&btrcWinCanvasDrawing))) {
		btrcWinCanvasDrawing = NULL;
		btrcWinFail("Direct2D is unavailable");
		return false;
	}
	if (btrcWinCanvasWriting == NULL && FAILED(DWriteCreateFactory(BTRC_DWRITE_FACTORY_SHARED, &btrcWinCanvasWritingId, (IUnknown**)&btrcWinCanvasWriting))) {
		btrcWinCanvasWriting = NULL;
		btrcWinFail("DirectWrite is unavailable");
		return false;
	}
	if (btrcWinCanvasRound == NULL) {
		BtrcD2DStrokeProperties round = {BTRC_D2D_CAP_ROUND, BTRC_D2D_CAP_ROUND, BTRC_D2D_CAP_ROUND, BTRC_D2D_JOIN_ROUND, 10.0f, BTRC_D2D_DASH_SOLID, 0.0f};
		if (FAILED(btrcWinCanvasDrawing->lpVtbl->CreateStrokeStyle(btrcWinCanvasDrawing, &round, NULL, 0u, &btrcWinCanvasRound))) {
			btrcWinCanvasRound = NULL;
			btrcWinFail("Direct2D cannot make a stroke style");
			return false;
		}
	}
	if (btrcWinCanvasFace[0] == L'\0') {
		NONCLIENTMETRICSW metrics;
		memset(&metrics, 0, sizeof metrics);
		metrics.cbSize = sizeof metrics;
		bool known = SystemParametersInfoW(SPI_GETNONCLIENTMETRICS, sizeof metrics, &metrics, 0u) && metrics.lfMessageFont.lfFaceName[0] != L'\0';
		lstrcpynW(btrcWinCanvasFace, known ? metrics.lfMessageFont.lfFaceName : L"Segoe UI", LF_FACESIZE);
		if (GetUserDefaultLocaleName(btrcWinCanvasLocale, LOCALE_NAME_MAX_LENGTH) == 0) { lstrcpynW(btrcWinCanvasLocale, L"en-us", LOCALE_NAME_MAX_LENGTH); }
	}
	return true;
}

static BtrcShimControl* winCanvasHost(unsigned int id, WinCanvas* canvas) {
	BtrcShimControl* control = btrcWinControlHost(id, L"BtrcShimCanvas", canvas, winCanvasFree);
	if (control != NULL) {
		HWND handle = btrcWinControlHandle(control);
		canvas->handle = handle;
		SetWindowLongPtrW(handle, GWLP_USERDATA, (LONG_PTR)canvas);
	}
	return control;
}

static void winCanvasDetach(void* handle) {
	SetWindowLongPtrW(handle, GWLP_USERDATA, 0);
}
