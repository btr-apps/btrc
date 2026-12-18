/* btrc-native-justification: abi — C helpers the generated driver and telemetry policy headers include. */
#ifndef BTRC_SHIM_TELEMETRY_IO_H
#define BTRC_SHIM_TELEMETRY_IO_H

#include "JsonBuffer.h"
#include "ShimScreenshot.generated.h"

static inline bool btrcShimTelemetryWriteBytes(const char* path, const char* data, size_t length) {
	FILE* fp = fopen(path, "wb");
	if (fp == NULL) {
		return false;
	}
	size_t written = fwrite(data, 1u, length, fp);
	int rc = fclose(fp);
	return (written == length) && (rc == 0);
}

#include "ShimTelemetry.generated.h"

#endif
