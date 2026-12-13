#import <AppKit/AppKit.h>
#include "../ClipboardRead.h"
#include <stdlib.h>
#include <string.h>

struct BtrcClipboardRead {
	long long revision;
	int format;
	int limit;
};

long long btrcClipboardRevision(void) {
	@autoreleasepool {
		return (long long)[NSPasteboard generalPasteboard].changeCount;
	}
}

int btrcClipboardFormats(void) {
	@autoreleasepool {
		NSArray *types = [NSPasteboard generalPasteboard].types;
		return ([types containsObject:NSPasteboardTypeString] ? 1 : 0) | ([types containsObject:NSPasteboardTypePNG] ? 2 : 0);
	}
}

BtrcClipboardRead *btrcClipboardRequest(long long revision, int format, int maximumBytes) {
	if ((format != 1 && format != 2) || maximumBytes < 0 || maximumBytes > 16777216 || revision < 0 || revision != btrcClipboardRevision()) { return NULL; }
	BtrcClipboardRead *request = malloc(sizeof *request);
	if (request) { *request = (BtrcClipboardRead){revision, format, maximumBytes}; }
	return request;
}

int btrcClipboardConsume(BtrcClipboardRead *request, char *bytes, int capacity) {
	if (!request || capacity < request->limit || (capacity && !bytes)) { return -1; }
	@autoreleasepool {
		@try {
			NSPasteboard *board = [NSPasteboard generalPasteboard];
			if (request->revision != (long long)board.changeCount) { return -1; }
			NSData *data = [board dataForType:request->format == 1 ? NSPasteboardTypeString : NSPasteboardTypePNG];
			if (!data || data.length > (NSUInteger)request->limit || request->revision != (long long)board.changeCount) { return -1; }
			if (data.length) { memcpy(bytes, data.bytes, data.length); }
			return (int)data.length;
		} @catch (NSException *exception) {
			(void)exception;
			return -1;
		}
	}
}

void btrcClipboardRelease(BtrcClipboardRead *request) { free(request); }
