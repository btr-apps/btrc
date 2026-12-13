#include "../Shim/ShimBuiltinNames.h"
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "../ClipboardRead.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

struct BtrcClipboardRead {
	DWORD revision;
	UINT format;
	int limit;
};

long long btrcClipboardRevision(void) {
	DWORD revision = GetClipboardSequenceNumber();
	return revision ? (long long)revision : -1;
}

int btrcClipboardFormats(void) {
	UINT png = RegisterClipboardFormatW(L"PNG");
	return (IsClipboardFormatAvailable(CF_UNICODETEXT) ? 1 : 0) | (png && IsClipboardFormatAvailable(png) ? 2 : 0);
}

BtrcClipboardRead *btrcClipboardRequest(long long revision, int format, int maximumBytes) {
	if ((format != 1 && format != 2) || maximumBytes < 0 || maximumBytes > 16777216 || revision < 0 || revision != btrcClipboardRevision()) { return NULL; }
	UINT kind = format == 1 ? CF_UNICODETEXT : RegisterClipboardFormatW(L"PNG");
	if (!kind) { return NULL; }
	BtrcClipboardRead *request = malloc(sizeof *request);
	if (request) { *request = (BtrcClipboardRead){(DWORD)revision, kind, maximumBytes}; }
	return request;
}

/* GlobalSize can include allocation padding. Never copy bytes beyond IEND. */
static int copyPng(char *bytes, int capacity, const unsigned char *data, size_t length) {
	static const unsigned char signature[] = {137, 80, 78, 71, 13, 10, 26, 10};
	if (length < 8 || memcmp(data, signature, 8)) { return -1; }
	size_t limit = length < (size_t)capacity ? length : (size_t)capacity;
	for (size_t offset = 8; offset + 12 <= limit;) {
		const unsigned char *chunk = data + offset;
		uint32_t count = ((uint32_t)chunk[0] << 24) | ((uint32_t)chunk[1] << 16) | ((uint32_t)chunk[2] << 8) | chunk[3];
		if (count > limit - offset - 12) { return -1; }
		offset += 12 + count;
		if (!memcmp(chunk + 4, "IEND", 4)) {
			if (count) { return -1; }
			memcpy(bytes, data, offset);
			return (int)offset;
		}
	}
	return -1;
}

static int copyText(char *bytes, int capacity, const WCHAR *text, size_t length) {
	size_t units = length / sizeof *text;
	size_t end = 0;
	while (end < units && end <= (size_t)capacity && text[end]) { end++; }
	if (end == units || end > (size_t)capacity) { return -1; }
	if (end == 0) { return 0; }
	int copied = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, (int)end, bytes, capacity, NULL, NULL);
	return copied > 0 ? copied : -1;
}

int btrcClipboardConsume(BtrcClipboardRead *request, char *bytes, int capacity) {
	if (!request || capacity < request->limit || (capacity && !bytes) || !OpenClipboard(NULL)) { return -1; }
	int copied = -1;
	if (GetClipboardSequenceNumber() == request->revision) {
		HANDLE memory = GetClipboardData(request->format);
		const void *content = memory ? GlobalLock(memory) : NULL;
		if (content) {
			size_t size = GlobalSize(memory);
			copied = request->format == CF_UNICODETEXT ? copyText(bytes, request->limit, content, size) : copyPng(bytes, request->limit, content, size);
			GlobalUnlock(memory);
		}
	}
	if (GetClipboardSequenceNumber() != request->revision) { copied = -1; }
	CloseClipboard();
	return copied;
}

void btrcClipboardRelease(BtrcClipboardRead *request) { free(request); }
