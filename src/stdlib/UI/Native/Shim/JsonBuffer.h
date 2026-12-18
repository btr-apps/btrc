/* btrc-native-justification: abi — C helpers the generated driver and telemetry policy headers include. */
#ifndef BTRC_NATIVE_JSON_BUFFER_H
#define BTRC_NATIVE_JSON_BUFFER_H

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "JsonBuffer.generated.h"

/* Keep the platform va_list and vsnprintf calling convention here. */
static inline void btrcJsonAppendFmt(BtrcJsonBuf* buf, const char* fmt, ...) {
	if (buf->failed) { return; }
	va_list args;
	va_start(args, fmt);
	va_list copy;
	va_copy(copy, args);
	int needed = vsnprintf(NULL, 0, fmt, args);
	va_end(args);
	if (needed < 0) {
		va_end(copy);
		buf->failed = true;
		return;
	}
	if (!btrcJsonReserve(buf, (size_t)needed)) {
		va_end(copy);
		return;
	}
	int written = vsnprintf(buf->data + buf->len, (size_t)needed + 1u, fmt, copy);
	va_end(copy);
	if (written != needed) {
		buf->failed = true;
		buf->data[buf->len] = '\0';
		return;
	}
	buf->len += (size_t)written;
}

#endif
