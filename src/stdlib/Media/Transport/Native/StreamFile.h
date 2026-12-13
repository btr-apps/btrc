#ifndef BTRC_STREAM_FILE_H
#define BTRC_STREAM_FILE_H
#include <stdint.h>

intptr_t btrcStreamFileOpen(const char *path);
int btrcStreamFileRead(intptr_t file, long long offset, unsigned char *out, int bytes);
void btrcStreamFileClose(intptr_t file);
#endif
