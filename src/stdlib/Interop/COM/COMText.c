/* btrc-native-justification: abi — compiler-generated copied-outputs adapters
 * pass raw BSTR and CoTaskMemAlloc pointers, and a BSTR's length prefix lives
 * in the four bytes before its first unit.
 *
 * The UTF-16 text of COM copied-outputs (docs/design/native-interop-ownership.md
 * section 2.4). The apartment, claim and sink state is in COMApartment.btrc. */
#include "COM.h"
#include <stdint.h>
#include <string.h>

/* UTF-16 text of copied-outputs. A BSTR's length prefix counts bytes, in the
 * four bytes before its first unit; a CoTaskMemAlloc string ends at U+0000. */
long long btrcCOMTextUnits(const void* units, int prefixed) {
	const uint16_t* text = units;
	if (prefixed) {
		uint32_t bytes;
		memcpy(&bytes, (const unsigned char*)units - sizeof bytes, sizeof bytes);
		return (long long)(bytes / 2u);
	}
	long long count = 0;
	while (text[count] != 0) { count++; }
	return count;
}

static unsigned int comScalar(const uint16_t* units, long long count, long long index, long long* width) {
	unsigned int unit = units[index];
	*width = 1;
	if (unit >= 0xD800 && unit <= 0xDBFF && index + 1 < count && units[index + 1] >= 0xDC00 && units[index + 1] <= 0xDFFF) {
		*width = 2;
		return 0x10000 + ((unit - 0xD800) << 10) + (units[index + 1] - 0xDC00u);
	}
	return unit >= 0xD800 && unit <= 0xDFFF ? 0xFFFD : unit;
}

long long btrcCOMTextLength(const void* units, long long count) {
	long long length = 0;
	for (long long index = 0, width = 1; index < count; index += width) {
		unsigned int point = comScalar(units, count, index, &width);
		if (point == 0) { return -1; }
		length += point < 0x80 ? 1 : point < 0x800 ? 2 : point < 0x10000 ? 3 : 4;
	}
	return length;
}

void btrcCOMEncodeText(const void* units, long long count, char* text) {
	unsigned char* out = (unsigned char*)text;
	for (long long index = 0, width = 1; index < count; index += width) {
		unsigned int point = comScalar(units, count, index, &width);
		if (point < 0x80) { *out++ = (unsigned char)point; }
		else if (point < 0x800) {
			*out++ = (unsigned char)(0xC0 | (point >> 6));
			*out++ = (unsigned char)(0x80 | (point & 0x3F));
		} else if (point < 0x10000) {
			*out++ = (unsigned char)(0xE0 | (point >> 12));
			*out++ = (unsigned char)(0x80 | ((point >> 6) & 0x3F));
			*out++ = (unsigned char)(0x80 | (point & 0x3F));
		} else {
			*out++ = (unsigned char)(0xF0 | (point >> 18));
			*out++ = (unsigned char)(0x80 | ((point >> 12) & 0x3F));
			*out++ = (unsigned char)(0x80 | ((point >> 6) & 0x3F));
			*out++ = (unsigned char)(0x80 | (point & 0x3F));
		}
	}
}
