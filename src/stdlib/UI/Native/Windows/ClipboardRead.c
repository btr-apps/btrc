#include "../Shim/ShimBuiltinNames.h"
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "../ClipboardRead.h"
#include <stdlib.h>

#define winTextFormat() CF_UNICODETEXT
#define winPngFormat() RegisterClipboardFormatW(L"PNG")
#define winClipboardUtf8(text, units, bytes, capacity) \
	WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, units, bytes, capacity, NULL, NULL)
#include "Win32ClipboardPolicy.generated.h"
