/*
 * JavaClassReader reads public Java declarations from class files and prints
 * them as one btrc native ABI document: the JNI counterpart of
 * NativeHeaderReader.cpp (docs/design/native-interop-ownership.md,
 * sections 2.3 and 3). It is strict C11 plus zlib, which inflates jar
 * entries; it needs no JVM and no LLVM.
 *
 *   JavaClassReader --target=<triple> --classpath=<entry>[:<entry>...]
 *                   [--symbol=<symbol>...] [--native=<method>...]
 *
 * A classpath entry ending in .jar or .zip is a zip archive; any other entry
 * is a directory of package subdirectories. --classpath may repeat, and its
 * entries keep their order; each class resolves from the first entry that
 * holds it. A symbol names a class (java.io.File), a method
 * or constructor by its JVM descriptor (java.io.File.getPath()Ljava/lang/String;,
 * java.io.File.<init>(Ljava/lang/String;)V), or a field by its descriptor
 * (java.lang.Integer.MAX_VALUE:I). Packages are separated by dots and nested
 * classes by `$`, as in Class.getName(). At least one --symbol or --native is
 * required.
 *
 * Only public classes, and their public members that are neither synthetic
 * nor bridges, are visible. A member class is visible only when its own
 * InnerClasses entry is public and every class enclosing it is visible; a
 * local or anonymous class never is. --native selects a RegisterNatives
 * target: a method of a visible class that is ACC_NATIVE whatever its access
 * (a private native is the usual Java shim), or otherwise public. Every
 * failure (a usage error, an unknown or hidden symbol, a malformed class file
 * or jar) prints one line on stderr and exits with status 1 before anything
 * reaches stdout. Every read of a file is bounds-checked, so hostile input
 * fails the same way.
 *
 * Reference types are nullable unless a NonNull annotation marks them
 * (androidx, android, the support library, JSR-305 javax, JSpecify or
 * JetBrains): a declaration annotation on a field, method or parameter, or a
 * type annotation, whose type path selects array levels and, for a nested
 * type, the InnerClasses-derived steps into it. Unmodelled locations (type
 * arguments, wildcards, an enclosing type) and conflicting annotations leave
 * the type nullable. Only the members the document prints have their
 * annotations decoded.
 */


#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>

/* The standalone host owns fatal diagnostics, allocation, stdio and zlib.
 * All formats supplied by JavaClassPolicy are static reader diagnostics. */
static _Noreturn void javaError(const char *format, const char *first,
        const char *second, const char *third) {
    fputs("JavaClassReader: ", stderr);
    fprintf(stderr, format, first, second, third);
    fputc('\n', stderr);
    exit(1);
}

static void *reallocate(void *memory, size_t size) {
    void *grown = realloc(memory, size == 0 ? 1 : size);
    if (grown == NULL) javaError("out of memory", NULL, NULL, NULL);
    return grown;
}

static void *allocate(size_t size) {
    return reallocate(NULL, size);
}

static void *javaOpenArchive(const char *path, unsigned long long *size) {
    FILE *stream = fopen(path, "rb");
    if (stream == NULL) javaError("cannot open classpath entry %s", path, NULL, NULL);
    if (fseek(stream, 0, SEEK_END) != 0) javaError("cannot read %s", path, NULL, NULL);
    long end = ftell(stream);
    if (end < 0) javaError("cannot read %s", path, NULL, NULL);
    *size = (unsigned long long)end;
    return stream;
}

static int javaReadAt(void *stream, unsigned long long offset, void *destination, size_t count) {
    return fseek(stream, (long)offset, SEEK_SET) != 0 || fread(destination, 1, count, stream) != count;
}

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

/* Missing files allow the next classpath entry to supply the class. */
static unsigned char *javaReadFile(const char *path, size_t *size, size_t limit) {
    FILE *stream = fopen(path, "rb");
    if (stream == NULL) return NULL;
    size_t capacity = 4096;
    unsigned char *bytes = allocate(capacity);
    size_t length = 0;
    for (;;) {
        if (length == capacity) {
            capacity = capacity > limit / 2 ? limit + 1 : capacity * 2;
            bytes = reallocate(bytes, capacity);
        }
        size_t count = fread(bytes + length, 1, capacity - length, stream);
        length += count;
        if (length > limit) javaError("%s is too large to be a class file", path, NULL, NULL);
        if (count == 0) break;
    }
    int failed = ferror(stream);
    fclose(stream);
    if (failed) javaError("cannot read %s", path, NULL, NULL);
    *size = length;
    return bytes;
}

#include "JavaClassPolicy.generated.h"

int main(int argc, char **argv) {
    struct Buffer document = javaDocument(argc, argv);
    if (fwrite(document.data, 1, document.length, stdout) != document.length || fflush(stdout) != 0)
        javaError("cannot write the document", NULL, NULL, NULL);
    free(document.data);
    return 0;
}
