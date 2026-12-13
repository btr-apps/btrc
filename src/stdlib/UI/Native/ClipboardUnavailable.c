/* No revision-checked worker transfer on these providers. Keep the existing
 * foreground text interface without probing content or prompting for access. */
#include "ClipboardRead.h"
#include <stddef.h>
long long btrcClipboardRevision(void) { return -1; }
int btrcClipboardFormats(void) { return 0; }
BtrcClipboardRead *btrcClipboardRequest(long long revision, int format, int maximumBytes) {
	(void)revision;
	(void)format;
	(void)maximumBytes;
	return NULL;
}
int btrcClipboardConsume(BtrcClipboardRead *request, char *bytes, int capacity) {
	(void)request;
	(void)bytes;
	(void)capacity;
	return -1;
}
void btrcClipboardRelease(BtrcClipboardRead *request) { (void)request; }
