#ifndef BTRC_UI_CLIPBOARD_READ_H
#define BTRC_UI_CLIPBOARD_READ_H

/* Metadata and preparation on the application owner, consumption on a
 * worker. No callback, live UI pointer or mapping crosses that boundary. */
typedef struct BtrcClipboardRead BtrcClipboardRead;
long long btrcClipboardRevision(void);
int btrcClipboardFormats(void);
BtrcClipboardRead *btrcClipboardRequest(long long revision, int format, int maximumBytes);
int btrcClipboardConsume(BtrcClipboardRead *request, char *bytes, int capacity);
void btrcClipboardRelease(BtrcClipboardRead *request);

#endif
