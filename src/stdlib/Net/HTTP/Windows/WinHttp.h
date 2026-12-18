/* btrc-native-justification: abi - selects the WinHTTP declarations Windows.HTTPTransportProvider binds. */
#ifndef BTRC_STDLIB_HTTP_WINHTTP_H
#define BTRC_STDLIB_HTTP_WINHTTP_H

#include <windows.h>
#include <winhttp.h>

/* WinHttpQueryHeaders passes its buffer size through an in/out DWORD pointer,
 * which no projection expresses yet. 0 means the status could not be read. */
static inline DWORD btrcWinHttpStatusCode(HINTERNET request) {
	DWORD status = 0;
	DWORD size = (DWORD)sizeof(status);
	if (!WinHttpQueryHeaders(request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
			WINHTTP_HEADER_NAME_BY_INDEX, &status, &size, WINHTTP_NO_HEADER_INDEX)) {
		return 0;
	}
	return status;
}

#endif
