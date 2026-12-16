/* The standalone host provides process streams and macros from stdio and
 * zlib. Archive bounds and classpath policy live in JavaClassPolicy.btrc. */
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>

static _Noreturn void javaError(const char *format, const char *first,
        const char *second, const char *third) {
    fputs("JavaClassReader: ", stderr);
    fprintf(stderr, format, first, second, third);
    fputc('\n', stderr);
    exit(1);
}

#define javaSeekEnd(file) fseek((file), 0, SEEK_END)
#define javaSeekAbsolute(file, offset) fseek((file), (long)(offset), SEEK_SET)

static int javaInflate(unsigned char *source, unsigned int size, unsigned char *destination,
        unsigned int capacity) {
    z_stream stream = {0};
    if (inflateInit2(&stream, -MAX_WBITS) != Z_OK) javaError("cannot initialize zlib", NULL, NULL, NULL);
    stream.next_in = source;
    stream.avail_in = size;
    stream.next_out = destination;
    stream.avail_out = capacity;
    int status = inflate(&stream, Z_FINISH);
    uLong produced = stream.total_out;
    inflateEnd(&stream);
    return status == Z_STREAM_END && produced == capacity;
}

static unsigned int javaCrc(const unsigned char *bytes, unsigned int size) {
    return (unsigned int)crc32(crc32(0L, Z_NULL, 0), bytes, size);
}

#include "JavaClassPolicy.generated.h"

int main(int argc, char **argv) {
    struct Buffer document = javaDocument(argc, argv);
    if (fwrite(document.data, 1, document.length, stdout) != document.length || fflush(stdout) != 0)
        javaError("cannot write the document", NULL, NULL, NULL);
    free(document.data);
    return 0;
}
